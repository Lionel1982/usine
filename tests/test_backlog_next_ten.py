"""AGENT-002, SKILL-002, MEM-003, ORCH-007/008, UI-001 data and ART-005 duplicate."""

from __future__ import annotations

from usine import agent_profiles, explain, memory, patterns, skill_docs, skills
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Request, Task, TaskStatus, TicketStatus
from usine.web import Api


def test_agent_specialization_adds_a_revision_without_claiming_mastery(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_web", profession_id="web", title="Développeur web",
                                 mandate="Produire une page", specialties=["web"], required_capabilities=["software.generate"])
    old = agent_profiles.load_profile(tmp_path, "agent_web")
    new = agent_profiles.specialize(tmp_path, "agent_web", title="Développeur web spécialisé",
                                    specialties=["web", "accessibilité"], required_capabilities=["software.generate", "software.test"])
    assert new["revision"] == 2 and new["previous_revision"] == 1
    assert new["profession"]["title"] == "Développeur web spécialisé"
    assert new["specialties"] == ["web", "accessibilité"] and new["status"] == old["status"]
    assert new["methods"] == [] and agent_profiles.progression(tmp_path, "agent_web")["to_revision"] == 2


def test_skill_gap_analysis_reports_only_uncovered_required_capabilities(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_web", profession_id="web", title="Développeur web",
                                 mandate="Produire une page", required_capabilities=["software.generate", "software.test"])
    skill_docs.approve(tmp_path, skill_docs.propose(tmp_path, {
        "name": "web-page", "description": "Page HTML", "triggers": ["page web"], "tools": ["software.generate"],
        "instructions": "Créer une page.", "examples": "",
    }).name, "owner")
    gaps = skill_docs.agent_gaps(tmp_path, "agent_web")
    assert gaps["missing"] == ["software.test"] and gaps["covered_by"] == {"software.generate": ["web-page"]}


def test_memory_metrics_are_observed_associations_not_causal_claims(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Une petite page")
        t.status = TicketStatus.DONE
        app.store.put(t)
        memory.record_reuse(app.store, app.settings.home, t.id, {
            "matched_runs": 1, "reused_skills": ["software.generate"], "reused_artifacts": [], "matches": [{"ticket_id": t.id}],
        })
        report = PM.collect(app.store, home=app.settings.home)
        assert report["memory"]["reused_tickets"] == 1
        assert report["memory"]["groups"]["with_reuse"]["tickets"] == 1
        md = PM.render_markdown(report)
        assert "Memory usage (observed)" in md and "not a causal" in md
    finally:
        app.close()


def test_patterns_comparison_exposes_shapes_and_marks_limits():
    out = patterns.comparison()
    assert {p["pattern"] for p in out["patterns"]} == set(patterns.PATTERNS)
    assert "not implied" in out["note"]
    assert all(p["nodes"] > 0 and p["edges"] > 0 for p in out["patterns"])


def test_duplicate_ticket_creates_an_independent_copy_without_history(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        req = app.engine.create_request("Une page simple")
        t = app.engine.create_ticket("Une page simple", request_id=req.id, goal="Objectif à reprendre", acceptance=["La page s'ouvre"])
        app.store.put(Task(ticket_id=t.id, title="Écrire", capability="software.generate", status=TaskStatus.SUCCEEDED))
        api = Api(app)
        copy = api.ticket_action(t.id, {"action": "duplicate"})
        copies = [x for x in app.store.find(type(t)) if x.id != t.id]
        assert copy["id"] != t.id and len(copies) == 1
        assert copies[0].goal == "Objectif à reprendre" and copies[0].acceptance == ["La page s'ouvre"]
        assert copies[0].status == TicketStatus.DRAFT
        assert copies[0].request_id and copies[0].request_id != t.request_id
        assert len(app.store.find(Request)) == 2
        assert app.store.find(Task, ticket_id=t.id) != [] and app.store.find(Task, ticket_id=copies[0].id) == []
    finally:
        app.close()


def test_explanation_includes_improvements_history(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Un jeu")
        out = explain.ticket_explanation(app.store, t.id, str(app.settings.home))
        assert "improvements" in out and "proposals" in out["improvements"] and "versions" in out["improvements"]
    finally:
        app.close()


def test_capability_metadata_audit_counts_missing_description_inputs_outputs_and_constraints(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        audit = skills.capability_metadata_audit(app.registry)
        assert audit["total"] > 0 and audit["complete"] + len(audit["incomplete"]) == audit["total"]
        allowed = {"description", "inputs", "outputs", "dependencies", "constraints"}
        assert all(set(row["missing"]) <= allowed for row in audit["incomplete"])
        assert any("constraints" in row["missing"] for row in audit["incomplete"])
        assert Api(app).capability_metadata_audit()["total"] == audit["total"]
    finally:
        app.close()
