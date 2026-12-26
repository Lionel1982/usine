"""ORCH-007: published metrics carry declared pattern shapes and real recorded usage."""

from __future__ import annotations

from usine import patterns
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import TicketStatus


def test_metrics_include_pattern_comparison_and_observed_usage(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Essai pattern metrics")
        patterns.record(app.store, ticket.id, "parallel_fan_out", why="test")
        ticket.status = TicketStatus.DONE
        app.store.put(ticket)
        report = PM.collect(app.store)
        declared = report["patterns"]["declared"]["patterns"]
        assert {p["pattern"] for p in declared} == {"plan_execute", "supervisor", "parallel_fan_out"}
        assert all("nodes" in p and "edges" in p for p in declared)
        observed = {o["pattern"]: o for o in report["patterns"]["observed"]}
        assert observed["parallel_fan_out"]["tickets"] == 1
        assert observed["parallel_fan_out"]["done"] == 1
        text = PM.render_markdown(report)
        assert "## Patterns" in text and "parallel_fan_out" in text
    finally:
        app.close()
