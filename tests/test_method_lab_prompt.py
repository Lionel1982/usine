"""MEM-004: methods learned by the Method Lab reach the real Planner prompt."""

from __future__ import annotations

from types import SimpleNamespace

from usine import method_lab
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Task

CATALOGUE = {
    "software.generate": {"components": ["builtin.software-generator"]},
    "media.image": {"components": ["mcp.comfyui"]},
    "deliver.package": {},
}


def test_planner_prompt_carries_adopted_and_refuted_method_lab_methods(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        method_lab.record(app.settings.home, {
            "event": "trial", "id": "mth_adopted", "status": "adopted",
            "rule": "jeu interactif isolate merged parts", "domain": "jeu interactif",
            "evidence_summary": "trial improved without loss",
        })
        method_lab.record(app.settings.home, {
            "event": "trial", "id": "mth_refuted", "status": "refuted",
            "rule": "jeu interactif duplicate everything", "domain": "jeu interactif",
            "evidence_summary": "geometry was lost",
        })
        ticket = app.engine.create_ticket("Fais un jeu interactif")
        task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
        prompts: list[str] = []

        def ask(ctx, role, prompt, schema, system="", **kw):
            prompts.append(prompt)
            return {
                "title": "Jeu", "spec": "Un petit jeu", "acceptance": ["jouable"], "unknowns": [], "recipe": "",
                "subgoals": [], "tasks": [{"key": "code", "title": "Écrire le jeu", "capability": "software.generate"}],
            }

        monkeypatch.setattr(planner, "ask_json", ask)
        monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
        ctx = SimpleNamespace(
            inputs={"request": "Fais un jeu interactif", "project_id": None, "attachments": []},
            params={}, settings=app.settings, task=task, catalogue=CATALOGUE,
            artifacts=SimpleNamespace(store=app.store),
            save_json=lambda name, obj, **kw: app.artifacts.put_json(name, obj, ticket_id=ticket.id, **kw),
        )
        planner.plan(ctx)
        assert any("METHODS LEARNT FROM EARLIER PRODUCTIONS" in p for p in prompts)
        prompt = next(p for p in prompts if "METHODS LEARNT FROM EARLIER PRODUCTIONS" in p)
        assert "isolate merged parts" in prompt and "METHOD THAT WORKED" in prompt
        assert "duplicate everything" in prompt and "METHOD REFUTED" in prompt
    finally:
        app.close()
