"""AGENT-003, SKILL-005/006/007 and ORCH-005: evidence-based lessons, skills and explanations."""

from __future__ import annotations

from usine import agent_profiles, explain, patterns, skill_docs
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


def _doc(name: str, description: str, triggers: list[str], tools: list[str], instructions: str = "Faire le travail.") -> dict:
    return {"name": name, "description": description, "triggers": triggers, "tools": tools,
            "instructions": instructions, "examples": "Exemple court."}


def test_failed_observation_proposes_a_linked_precaution_hypothesis(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_game", profession_id="game", title="Concepteur de jeux",
                                 mandate="Produire un jeu vérifié", required_capabilities=["software.generate"])
    observation = {
        "ticket_id": "tkt_failed", "title": "Jeu incomplet", "ticket_status": "failed",
        "criteria": [{"id": "crit_01", "text": "La clé ouvre la porte", "status": "unsatisfied", "required": True}],
        "review_blocks": [{"text": "La clé n'est jamais utilisée"}], "tasks": [], "gaps": [],
    }
    profile = agent_profiles.propose_from_failure(tmp_path, "agent_game", observation)
    assert profile is not None
    lesson = profile["methods"][-1]
    assert lesson["method_id"].startswith("lesson-") and lesson["status"] == "hypothesis"
    assert "La clé n'est jamais utilisée" in lesson["summary"]
    assert lesson["source_ticket_id"] == "tkt_failed"
    assert lesson["proposed_by"] == "factory_rule:observed_failure"


def test_skill_ranking_uses_triggers_request_and_agent_capability(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_web", profession_id="web", title="Développeur web",
                                 mandate="Produire une page", required_capabilities=["software.generate"])
    for doc in (_doc("web-page", "Page HTML simple", ["page web", "html"], ["software.generate"]),
                _doc("video-edit", "Montage d'une vidéo", ["montage vidéo"], ["media.video"])):
        skill_docs.approve(tmp_path, skill_docs.propose(tmp_path, doc).name, "owner")
    ranked = skill_docs.rank(tmp_path, "Construire une page web", agent_id="agent_web")
    assert ranked[0]["name"] == "web-page" and ranked[0]["score"] > ranked[1]["score"]
    assert "déclencheur" in ranked[0]["why"]


def test_skill_versions_compare_and_rollback_keep_the_archive(tmp_path):
    first = skill_docs.propose(tmp_path, _doc("hello-skill", "Dire bonjour", ["bonjour"], ["software.generate"], "Dire bonjour."))
    skill_docs.approve(tmp_path, first.name, "owner")
    second = skill_docs.propose(tmp_path, _doc("hello-skill", "Dire bonjour poliment", ["bonjour"], ["software.generate"], "Dire bonsoir."))
    approved = skill_docs.approve(tmp_path, second.name, "owner")
    assert approved.version == 2 and not (skill_docs.history_dir(tmp_path, "hello-skill") / "v0001.md").read_text(encoding="utf-8").startswith("---\nname: hello-skill\ndescription: Dire bonjour poliment")
    diff = skill_docs.compare_versions(tmp_path, "hello-skill", 1, 2)
    assert diff["changes"]["description"]["after"] == "Dire bonjour poliment"
    restored = skill_docs.rollback(tmp_path, "hello-skill", 1, "owner")
    assert restored.version == 3 and restored.description == "Dire bonjour"
    assert [d.version for d in skill_docs.versions(tmp_path, "hello-skill")] == [1, 2, 3]


def test_ticket_explanation_shows_pattern_why_agent_tool_and_order(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Superviser un jeu")
        agent_profiles.create_initial(tmp_path / "home", "agent_game", profession_id="game", title="Concepteur",
                                     mandate="Produire un jeu")
        task = Task(ticket_id=ticket.id, title="Écrire le jeu", capability="software.generate",
                    params={"agent_id": "agent_game", "agent_methods": ["observed-abc"]},
                    justification="La scène est le cœur du résultat", depends_on=["plan_1"], status=TaskStatus.SUCCEEDED)
        app.store.put(task)
        patterns.record(app.store, ticket.id, "supervisor", "explicit choice")
        out = explain.ticket_explanation(app.store, ticket.id, str(app.settings.home))
        assert out["pattern"]["id"] == "supervisor" and out["pattern"]["why"] == "explicit choice"
        assert out["steps"][0]["why"] == "La scène est le cœur du résultat"
        assert out["steps"][0]["agent_id"] == "agent_game" and out["steps"][0]["depends_on"] == ["plan_1"]
        assert out["agents"][0]["agent_id"] == "agent_game"
    finally:
        app.close()


def test_production_metrics_measures_declared_skill_usage_as_an_observation(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une petite page")
        ticket.status = TicketStatus.DONE
        app.store.put(ticket)
        app.store.put(Task(ticket_id=ticket.id, title="Écrire la page", capability="software.generate",
                           status=TaskStatus.SUCCEEDED, params={"skills": ["web-page"]}))
        report = PM.collect(app.store)
        assert report["skills"]["tasks_with_skills"] == 1
        assert report["skills"]["by_skill"][0]["skill"] == "web-page"
        assert "Skill usage (observed)" in PM.render_markdown(report)
    finally:
        app.close()
