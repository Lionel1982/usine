"""Wiring of workflow templates into the planner (workflow.templates, default off)."""

from types import SimpleNamespace

import pytest

from usine.app import build
from usine.builtins import planner
from usine.config import load


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def ctx_for(u, ticket_id, request, project_id=None, catalogue=None, params=None):
    return SimpleNamespace(
        inputs={"request": request, "project_id": project_id, "attachments": []},
        params=dict(params or {}),
        catalogue=dict(catalogue or {}),
        settings=u.settings,
        artifacts=SimpleNamespace(store=u.store),
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


CAT = {"software.change": {}, "code.review": {}, "software.verify": {}}


def answer(tasks):
    def ask(*_a, **_k):
        return {"title": "T", "spec": "Change the engine", "acceptance": [], "unknowns": [], "recipe": "", "tasks": tasks}

    return ask


IMPL = [{"key": "impl", "title": "implement", "capability": "software.change"}]


def test_templates_are_off_by_default(u, monkeypatch):
    assert u.settings.workflow.templates is False
    monkeypatch.setattr(planner, "ask_json", answer(IMPL))
    t = u.engine.create_ticket("t")
    res = planner.plan(ctx_for(u, t.id, "Change the scoring engine", catalogue=CAT))
    assert [x["capability"] for x in res.new_tasks] == ["software.change"]


def test_templates_add_the_mandatory_steps_and_log_the_corrections(u, monkeypatch, caplog):
    u.settings.workflow.templates = True
    monkeypatch.setattr(planner, "ask_json", answer(IMPL))
    t = u.engine.create_ticket("t")
    with caplog.at_level("INFO", logger="usine.templates"):
        res = planner.plan(ctx_for(u, t.id, "Change the scoring engine", catalogue=CAT))
    caps = [x["capability"] for x in res.new_tasks]
    assert sorted(caps) == ["code.review", "software.change", "software.verify"]
    ids = {x["capability"]: x["id"] for x in res.new_tasks}
    verify = next(x for x in res.new_tasks if x["capability"] == "software.verify")
    assert ids["code.review"] in verify["depends_on"]
    assert "template engine-only" in res.log and "mandatory step" in res.log
    assert any("mandatory step" in r.getMessage() for r in caplog.records)


def test_plan_without_implementation_step_is_untouched(u, monkeypatch):
    u.settings.workflow.templates = True
    monkeypatch.setattr(planner, "ask_json", answer([{"key": "w", "title": "write", "capability": "text.generate"}]))
    t = u.engine.create_ticket("t")
    res = planner.plan(ctx_for(u, t.id, "Write a text", catalogue={"text.generate": {}}))
    assert [x["capability"] for x in res.new_tasks] == ["text.generate"] and "template" not in res.log


def test_template_error_keeps_the_plan(u, monkeypatch):
    u.settings.workflow.templates = True
    many = [{"key": f"i{n}", "title": f"impl {n}", "capability": "software.change"} for n in range(9)]
    monkeypatch.setattr(planner, "ask_json", answer(many))
    t = u.engine.create_ticket("t")
    res = planner.plan(ctx_for(u, t.id, "Change the scoring engine", catalogue=CAT))
    assert len(res.new_tasks) == 9 and "not applied" in res.log
