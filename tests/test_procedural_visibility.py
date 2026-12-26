"""MEM-004 / ORCH-007 / PLAN-001 visibility of lessons, observed pattern use and uncertainties."""

from __future__ import annotations

from usine import agent_profiles, explain, patterns
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def test_failure_lessons_are_offered_as_cautions(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_test", profession_id="test", title="Orchestrateur",
                                 mandate="Orchestrer", required_capabilities=["plan.request"])
    agent_profiles.propose_methods(tmp_path, "agent_test", [{
        "method_id": "lesson-clé", "title": "Vérifier la clé avant la porte", "summary": "La clé n'était pas utilisée.",
        "conditions": ["jeu interactif"],
    }], source_ticket_id="tkt_failed", proposed_by="factory_rule:observed_failure")
    text = agent_profiles.planner_lessons(tmp_path, "agent_test")
    assert "Vérifier la clé avant la porte" in text and "hypothesis" in text


def test_observed_pattern_performance_ignores_unrecorded_tickets(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        a = app.engine.create_ticket("Avec pattern")
        patterns.record(app.store, a.id, "supervisor", "test")
        app.engine.create_ticket("Sans pattern")
        rows = patterns.observed_performance(app.store)
        assert [(r["pattern"], r["tickets"]) for r in rows] == [("supervisor", 1)]
    finally:
        app.close()


def test_explanation_exposes_unknowns_acceptance_and_planning_history(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        t2 = app.engine.create_ticket("Demande ambiguë", unknowns=["source manquante"], acceptance=["La page s'ouvre"])
        app.store.put(Task(ticket_id=t2.id, title="Plan 1", capability="plan.request", status=TaskStatus.FAILED))
        app.store.put(Task(ticket_id=t2.id, title="Plan 2", capability="plan.request", status=TaskStatus.SUCCEEDED))
        out = explain.ticket_explanation(app.store, t2.id, str(app.settings.home))
        assert out["unknowns"] == ["source manquante"] and out["acceptance"] == ["La page s'ouvre"]
        assert out["planning"] == {"plan_requests": 2, "replanned": True}
    finally:
        app.close()
