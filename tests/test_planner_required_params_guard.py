"""20/12: generic counterpart of the software.verify guard (test_planner_verify_guard.py). A capability's manifest
can declare "inputs": {"required": [...]} -- the planner now enforces it for ANY capability that declares it, not
just software.verify, with no planner change needed when a new capability ships with such a declaration."""

from types import SimpleNamespace

import pytest

from usine.adapters.base import AdapterError
from usine.app import build
from usine.builtins import planner
from usine.config import load

# a made-up capability, declared the same way builtin.software-verifier.toml now declares software.verify
CAT = {
    "software.generate": {},
    "demo.frobnicate": {"description": "frobnicates a widget", "inputs": {"type": "object", "required": ["widget_id"]}},
}

MISSING = [{"key": "a", "title": "frobnicate it", "capability": "demo.frobnicate"}]


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def ctx_for(u, ticket_id, request, catalogue=None, params=None):
    return SimpleNamespace(
        inputs={"request": request, "project_id": None, "attachments": []},
        params={"replan": "test", **(params or {})},
        catalogue=dict(catalogue or CAT),
        settings=u.settings,
        artifacts=u.artifacts,
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


def test_required_params_schema_is_read_from_the_catalogue():
    ctx = SimpleNamespace(catalogue=CAT)
    assert planner._required_params_schema(ctx, "demo.frobnicate") == {"type": "object", "required": ["widget_id"]}
    assert planner._required_params_schema(ctx, "software.generate") == {}
    assert planner._required_params_schema(ctx, "unknown.capability") == {}


def test_missing_required_params_flags_the_task_by_name():
    ctx = SimpleNamespace(catalogue=CAT)
    tasks = [{"id": "t1", "title": "Frobnicate the widget", "capability": "demo.frobnicate", "params": {}}]
    assert planner._missing_required_params(ctx, tasks) == [("Frobnicate the widget", "demo.frobnicate", ["widget_id"])]
    tasks[0]["params"] = {"widget_id": "w1"}
    assert planner._missing_required_params(ctx, tasks) == []


def test_a_plan_missing_a_declared_required_param_is_rejected_and_retried(u, monkeypatch):
    attempts = []

    def ask(_ctx, _role, prompt, *a, **k):
        attempts.append(prompt)
        if len(attempts) == 1:
            return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": MISSING}
        fixed = [{**MISSING[0], "params": {"widget_id": "w1"}}]
        return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": fixed}

    monkeypatch.setattr(planner, "ask_json", ask)
    t = u.engine.create_ticket("Frobnicate")
    res = planner.plan(ctx_for(u, t.id, "Frobnicate the main widget"))
    assert len(attempts) == 2
    assert "demo.frobnicate" in attempts[1] and "widget_id" in attempts[1]
    task = next(x for x in res.new_tasks if x["capability"] == "demo.frobnicate")
    assert task["params"]["widget_id"] == "w1"


def test_a_capability_with_no_declared_schema_is_never_flagged(u, monkeypatch):
    """software.generate (and anything else without a declared "inputs.required") is unaffected: the guard is opt-in,
    driven only by what a manifest actually declares."""
    plain = [{"key": "a", "title": "write it", "capability": "software.generate"}]
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: {
        "title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": plain,
    })
    t = u.engine.create_ticket("Write")
    res = planner.plan(ctx_for(u, t.id, "Write something simple", catalogue={"software.generate": {}}))
    assert [x["capability"] for x in res.new_tasks] == ["software.generate"]


def test_a_plan_that_never_adds_the_param_is_refused_not_crashed_at_execution(u, monkeypatch):
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: {
        "title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": MISSING,
    })
    t = u.engine.create_ticket("Frobnicate")
    with pytest.raises(AdapterError, match="widget_id"):
        planner.plan(ctx_for(u, t.id, "Frobnicate the main widget"))
