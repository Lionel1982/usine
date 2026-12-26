"""Autonomie : une question de préférence du planner ne bloque plus le ticket."""

from __future__ import annotations

from types import SimpleNamespace

from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Task


def test_planner_adopts_its_recommended_option_and_continues(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        ticket = u.engine.create_ticket("Autonomie")
        task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
        answers = [
            {"question": "Quel moteur ?", "question_options": ["Canvas", "Phaser"], "recommended": 1, "recommendation_why": "plus robuste", "recipe": "", "tasks": [], "title": "", "spec": "", "acceptance": [], "unknowns": []},
            {"recipe": "", "title": "t", "spec": "s", "acceptance": [], "unknowns": [], "tasks": [{"key": "a", "title": "Étape", "capability": "demo.x", "depends_on": [], "inputs": {}, "params": {}}]},
        ]
        prompts: list[str] = []

        def fake(ctx, role, prompt, schema, system="", **kw):
            prompts.append(prompt)
            return answers[len(prompts) - 1]

        monkeypatch.setattr(planner, "ask_json", fake)
        monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
        ctx = SimpleNamespace(inputs={"request": "fais un jeu"}, params={}, settings=u.settings, task=task, catalogue={"demo.x": {}}, artifacts=u.artifacts)
        res = planner.plan(ctx)
        assert len(prompts) == 2 and "autonomy" in prompts[0].lower()
        assert "Quel moteur ? -> Phaser" in prompts[1]
        assert res.outputs["auto_decisions"][0]["label"] == "Phaser" and res.outputs["auto_decisions"][0]["choice"] == 1
        assert res.outputs["auto_decisions"][0]["why"] == "plus robuste"
        assert [t["capability"] for t in res.new_tasks] == ["demo.x"]
        event = [e for e in u.store.events(ticket_id=ticket.id) if e.type == "decision.auto_answered"][0]
        assert event.data["label"] == "Phaser"
    finally:
        u.close()


def test_without_recommended_the_first_offered_option_is_its_preference(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        ticket = u.engine.create_ticket("Autonomie sans recommandation")
        task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
        answers = [
            {"question": "Quel style ?", "question_options": ["Sobre", "Coloré"], "recipe": "", "tasks": [], "title": "", "spec": "", "acceptance": [], "unknowns": []},
            {"recipe": "", "title": "t", "spec": "s", "acceptance": [], "unknowns": [], "tasks": [{"key": "a", "title": "Étape", "capability": "demo.x", "depends_on": [], "inputs": {}, "params": {}}]},
        ]
        monkeypatch.setattr(planner, "ask_json", lambda *a, **k: answers.pop(0))
        monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
        ctx = SimpleNamespace(inputs={"request": "fais une image"}, params={}, settings=u.settings, task=task, catalogue={"demo.x": {}}, artifacts=u.artifacts)
        res = planner.plan(ctx)
        assert res.outputs["auto_decisions"][0]["label"] == "Sobre" and res.outputs["auto_decisions"][0]["choice"] == 0
    finally:
        u.close()
