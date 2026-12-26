"""SKILL-005: distinguish declared skills from approved skills actually loaded into a prompt."""

from __future__ import annotations

from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Task


def test_loaded_skills_are_persisted_on_the_run_and_reported_separately(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une page avec méthode")
        app.engine.activate(ticket.id)
        task = Task(ticket_id=ticket.id, title="Rédiger", capability="text.generate",
                    params={"skills": ["declared.skill"]})
        app.engine.add_tasks(ticket.id, [task])
        run = app.engine.start_run(task.id, "writer", model="test-model")
        app.engine.complete_run(run.id, loaded_skills=["declared.skill", "loaded.skill"],
                                metrics={"prompt_tokens": 20, "output_tokens": 7})
        saved = app.store.require(type(run), run.id)
        assert saved.loaded_skills == ["declared.skill", "loaded.skill"]
        skills = PM.collect(app.store)["skills"]
        assert skills["runs_with_loaded_skills"] == 1
        loaded = {row["skill"]: row for row in skills["loaded_by_skill"]}
        assert loaded["loaded.skill"]["runs"] == 1 and loaded["loaded.skill"]["succeeded"] == 1
        assert loaded["loaded.skill"]["prompt_tokens"] == 20 and loaded["loaded.skill"]["output_tokens"] == 7
        assert "Skills actually loaded on demand" in PM.render_markdown(PM.collect(app.store))
    finally:
        app.close()
