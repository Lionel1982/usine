"""Directive 5 brick: three explicit orchestration patterns with distinct graphs and traceable selection."""

from __future__ import annotations

from usine import patterns
from usine.app import build
from usine.config import load


def test_three_patterns_are_defined_and_distinct():
    assert set(patterns.PATTERNS) == {"plan_execute", "supervisor", "parallel_fan_out"}
    shapes = {name: patterns.graph_summary(name) for name in patterns.PATTERNS}
    assert len({(s["nodes"], s["edges"]) for s in shapes.values()}) == 3
    assert shapes["parallel_fan_out"]["nodes"] > shapes["plan_execute"]["nodes"] > 2
    assert "falsifier" in shapes["parallel_fan_out"]["roles"]
    assert "supervisor_decision" in shapes["supervisor"]["roles"]
    fan = patterns.blueprint("parallel_fan_out")
    assert sum(1 for n in fan["nodes"] if n["role"] == "falsifier") == 3
    assert sum(1 for n in fan["nodes"] if n["role"] == "candidate") == 3


def test_selection_is_explicit_and_deterministic():
    assert patterns.choose("un petit rapport") == "plan_execute"
    assert patterns.choose("fais une exploration parallèle du problème") == "parallel_fan_out"
    assert patterns.choose("passe par un supervisor et des spécialistes") == "supervisor"
    assert patterns.choose("n'importe quoi", explicit="parallel_fan_out") == "parallel_fan_out"
    assert patterns.choose("n'importe quoi", explicit="inconnu") == "plan_execute"


def test_pattern_choice_is_recorded_on_the_ticket_and_emitted_as_event(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        t = u.engine.create_ticket("Même problème, deux patterns")
        patterns.record(u.store, t.id, "parallel_fan_out", why="exploration parallèle demandée")
        assert patterns.pattern_of(u.store, t.id) == "parallel_fan_out"
        events = [e for e in u.store.events(ticket_id=t.id) if e.type == "pattern.selected"]
        assert len(events) == 1
        assert events[0].data["pattern"] == "parallel_fan_out" and "falsifier" in events[0].data["graph"]["roles"]
        assert "Parallel Fan-Out" in events[0].summary
        # another ticket keeps the default: selection is per ticket, not global
        other = u.engine.create_ticket("autre")
        assert patterns.pattern_of(u.store, other.id) == "plan_execute"
    finally:
        u.close()
