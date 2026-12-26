"""PLAN-002/005, ORCH-009, ART-004 and observed interleaving evidence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from usine import agent_profiles, explain, meta
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus


def test_recommended_agent_ranks_profession_and_specialty_words(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_web", profession_id="web", title="Développeur web",
                                 mandate="Produire une page web", specialties=["html", "formulaires"])
    agent_profiles.create_initial(tmp_path, "agent_video", profession_id="video", title="Réalisateur vidéo",
                                 mandate="Produire une vidéo", specialties=["montage"])
    rows = agent_profiles.recommend_agent(tmp_path, "Développe une page web avec un formulaire")
    assert rows[0]["agent_id"] == "agent_web" and rows[0]["score"] >= 2


def test_metrics_expose_requirement_domains_and_observed_ticket_overlap(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        a = app.engine.create_ticket("Une page web")
        b = app.engine.create_ticket("Une vidéo")
        app.store.put(a)
        app.store.put(b)
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=a.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": a.id,
            "criteria": [{"id": "crit_01", "text": "La page s'ouvre", "required": True, "status": "satisfied", "type": "functional"}],
        })
        report = PM.collect(app.store, at=datetime.now(UTC) + timedelta(days=1))
        assert report["requirements_by_domain"][0]["domain"] == "functional"
        assert report["requirements_by_domain"][0]["satisfied"] == 1
        assert report["concurrency"]["max_overlapping_tickets"] >= 2
        assert "Requirements by domain" in PM.render_markdown(report)
    finally:
        app.close()


def test_explanation_traces_requirements_and_attempts(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Une page à faire")
        art = app.artifacts.put_json("result/controle.json", {"ok": True}, ticket_id=t.id)
        task = Task(ticket_id=t.id, title="Écrire la page", capability="software.generate", status=TaskStatus.SUCCEEDED,
                    criterion_ids=["crit_01"], artifact_ids=[art.id], justification="Produire le livrable")
        app.store.put(task)
        app.store.put(Run(ticket_id=t.id, task_id=task.id, component_id="builtin.software-generator", status=RunStatus.SUCCEEDED,
                          started_at=datetime(2026, 12, 22, 9, tzinfo=UTC), ended_at=datetime(2026, 12, 22, 9, 1, tzinfo=UTC)))
        app.store.meta_set(meta.GOAL_KEY.format(tid=t.id), {
            "schema": meta.SCHEMA_GOAL, "ticket_id": t.id, "success_criteria": [{
                "id": "crit_01", "text": "La page s'ouvre", "required": True, "status": "satisfied",
                "evidence_ids": [art.id], "blueprint_criterion_id": "bp_crit_01",
            }],
        })
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=t.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": t.id,
            "criteria": [{"id": "crit_01", "text": "La page s'ouvre", "required": True, "status": "satisfied"}],
            "counts": {"criteria_total": 1, "criteria_satisfied": 1},
        })
        out = explain.ticket_explanation(app.store, t.id, str(app.settings.home))
        assert out["criteria"][0]["task_ids"] == [task.id]
        assert "result/controle.json" in out["criteria"][0]["artifacts"]
        assert len(out["steps"][0]["attempts"]) == 1
        assert out["steps"][0]["attempts"][0]["status"] == "succeeded"
    finally:
        app.close()
