"""PLAN-001/004, ORCH-002: read-only planning and retry signals in the production report."""

from __future__ import annotations

from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def test_process_metrics_expose_unknowns_replans_and_retries(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Demande avec inconnues", unknowns=["source manquante", "budget non précisé"])
        app.store.put(Task(ticket_id=ticket.id, title="Plan 1", capability="plan.request", status=TaskStatus.FAILED))
        app.store.put(Task(ticket_id=ticket.id, title="Plan 2", capability="plan.request", status=TaskStatus.SUCCEEDED))
        app.store.put(Task(ticket_id=ticket.id, title="Étape retentée", capability="software.generate",
                           status=TaskStatus.FAILED, attempts=2))
        report = PM.collect(app.store)
        assert report["process"]["unknowns_total"] == 2
        assert report["process"]["tickets_with_unknowns"] == 1
        assert report["process"]["plan_requests"] == 2
        assert report["process"]["tickets_replanned"] == 1
        assert report["process"]["tasks_retried"] == 1
        assert "## Process signals" in PM.render_markdown(report)
    finally:
        app.close()
