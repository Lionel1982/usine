"""MEM-001/002, ORCH-006, AGENT-001 and SKILL-004: small observable completions."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from usine import agent_profiles, memory, patterns, skill_docs
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


def _finished_ticket(app, title="Livrer un petit site"):
    ticket = app.engine.create_ticket(title)
    ticket.status = TicketStatus.DONE
    app.store.put(ticket)
    app.store.put(Task(ticket_id=ticket.id, title="Écrire le site", capability="software.generate", status=TaskStatus.SUCCEEDED))
    # 23/12: a delivered production has a deliverable; a done ticket without any teaches nothing (outcome.teaches)
    app.artifacts.put_bytes("app/index.html", b"<html><body>site</body></html>", ticket_id=ticket.id)
    return ticket


def _host(app):
    return SimpleNamespace(engine=app.engine, home=app.settings.home)


def test_memory_collects_finished_tickets_once_and_records_a_reuse_trace(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = _finished_ticket(app)
        assert len(memory.collect_finished(_host(app))) == 1
        assert [e["ticket_id"] for e in memory.load(app.settings.home)] == [ticket.id]
        assert memory.collect_finished(_host(app)) == []
        reuse = {"matched_runs": 1, "reused_skills": ["software.generate"], "reused_artifacts": ["app/index.html"],
                 "matches": [{"ticket_id": ticket.id, "score": 0.5}]}
        assert memory.record_reuse(app.store, app.settings.home, "tkt_next", reuse) is not None
        assert memory.record_reuse(app.store, app.settings.home, "tkt_next", reuse) is None
        stats = memory.stats(app.settings.home)
        assert stats["experiences"] == 1 and stats["reuse_events"] == 1
        assert stats["distinct_skills"] == ["software.generate"]
    finally:
        app.close()


def test_planner_records_its_orchestration_pattern(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Superviser une production de jeu")
        task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
        answer = {
            "title": "Le jeu supervisé", "spec": "Un jeu jouable", "acceptance": ["le jeu est jouable"], "unknowns": [],
            "recipe": "", "subgoals": [{"subgoal_id": "sg_game", "title": "Produire le jeu", "objective": "Le rendre jouable",
                                        "justification": "C'est le résultat demandé", "criterion_ids": ["crit_jeu"],
                                        "success_criteria": ["le jeu se lance"], "expected_outputs": ["jeu"], "evidence": ["test"]}],
            "blueprint": {"intent": "Un jeu", "success_criteria": ["Le jeu se lance"],
                          "criteria": [{"criterion_id": "crit_jeu", "text": "Le jeu se lance", "kind": "functional", "verification": "test"}]},
            "tasks": [{"key": "game", "title": "Écrire le jeu jouable", "capability": "software.generate",
                       "subgoal_id": "sg_game", "justification": "Produire la scène demandée", "criterion_ids": ["crit_jeu"],
                       "success_criteria": ["le jeu se lance"], "expected_outputs": ["jeu"], "evidence": ["test"]}],
        }
        monkeypatch.setattr(planner, "ask_json", lambda *a, **kw: deepcopy(answer))
        monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
        ctx = SimpleNamespace(
            inputs={"request": "Superviser une production de jeu", "project_id": None, "attachments": []},
            params={"pattern": "supervisor"}, settings=app.settings, task=task,
            catalogue={"software.generate": {}}, artifacts=SimpleNamespace(store=app.store),
            save_json=lambda name, obj, **kw: app.artifacts.put_json(name, obj, ticket_id=ticket.id, **kw),
        )
        result = planner.plan(ctx)
        assert result.outputs["pattern"] == "supervisor"
        assert patterns.pattern_of(app.store, ticket.id) == "supervisor"
        assert any(e.type == "pattern.selected" for e in app.store.events(after=0))
    finally:
        app.close()


def test_agent_progression_compares_the_initial_sheet_with_the_current_revision(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game",
                                 title="Concepteur interactive", mandate="Produire un jeu vérifiable")
    agent_profiles.propose_methods(tmp_path, "agent_example", [{
        "method_id": "method-core", "title": "Parcours vérifié", "summary": "Décrire les scènes et la résolution avant de coder.",
        "conditions": ["jeu interactif"], "status": "validated", "evidence": [{"ticket_id": "tkt_1"}],
    }], source_ticket_id="tkt_1", proposed_by="local model")
    out = agent_profiles.progression(tmp_path, "agent_example")
    assert out["from_revision"] == 1 and out["to_revision"] == 2
    assert out["initial_method_count"] == 0 and out["current_method_count"] == 1
    assert out["added_methods"][0]["claim_id"] == "method:method-core"


def test_successful_ticket_drafts_a_skill_proposal_for_human_review(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = _finished_ticket(app, "Production d'une petite page")
        drafts = skill_docs.collect_finished(_host(app))
        assert len(drafts) == 1 and drafts[0].status == "proposed" and drafts[0].source_run == ticket.id
        assert len(skill_docs.pending(app.settings.home)) == 1
        assert skill_docs.collect_finished(_host(app)) == []
        name = drafts[0].name
        approved = skill_docs.approve(app.settings.home, name, "owner")
        assert approved.status == "approved" and approved.approved_by == "owner"
        assert name in [d.name for d in skill_docs.list_all(app.settings.home)]
        assert skill_docs.pending(app.settings.home) == []
    finally:
        app.close()
