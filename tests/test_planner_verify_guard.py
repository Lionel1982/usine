"""20/12 (autonomous planner ticket, ticket): the model's plan put a software.verify task without
params.command. Nothing used to notice before the task ran -- it failed deep inside software.verify ("no
verification command", AdapterError), spending a retry for nothing. The planner now either deduces a command from
the project's own entry point, or asks the model again by name, the same way it already does for unknown
capabilities."""

from types import SimpleNamespace

import pytest

from usine.adapters.base import AdapterError
from usine.app import build
from usine.builtins import planner, software
from usine.config import load

CAT = {"software.generate": {}, "software.verify": {}}

VERIFY_NO_COMMAND = [
    {"key": "gen", "title": "write it", "capability": "software.generate"},
    {"key": "check", "title": "verify it", "capability": "software.verify", "depends_on": ["gen"]},
]


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def ctx_for(u, ticket_id, request, catalogue=None, params=None):
    # params.replan always set: it skips the "sure line" shortcut so every test goes through the model loop
    # that _fix_verify_commands is wired into, regardless of what usine.lines.choose makes of the request text.
    return SimpleNamespace(
        inputs={"request": request, "project_id": None, "attachments": []},
        params={"replan": "test", **(params or {})},
        catalogue=dict(catalogue or CAT),
        settings=u.settings,
        artifacts=u.artifacts,
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


def plan_once(tasks):
    def ask(*_a, **_k):
        return {"title": "T", "spec": "Verify it", "acceptance": [], "unknowns": [], "recipe": "", "tasks": tasks}

    return ask


def test_entry_point_prefers_main_app_run_then_the_guarded_file():
    assert software.entry_point({"main.py": "x = 1"}) == "main.py"
    assert software.entry_point({"app.py": "x = 1", "lib.py": ""}) == "app.py"
    assert software.entry_point({"tool.py": "if __name__ == '__main__':\n    run()\n"}) == "tool.py"
    assert software.entry_point({"lib.py": "def helper(): pass"}) is None
    assert software.entry_point({}) is None


def test_command_is_deduced_from_an_existing_entry_point(u, monkeypatch):
    """The project already has app/main.py (a previous software.generate succeeded; this is a replan): the guard
    fills params.command by itself, with no extra call to the model."""
    t = u.engine.create_ticket("Build a tool")
    u.artifacts.put_text("app/main.py", "if __name__ == '__main__':\n    print('hi')\n", ticket_id=t.id)
    calls = []

    def ask(*a, **k):
        calls.append(a)
        return plan_once(VERIFY_NO_COMMAND)(*a, **k)

    monkeypatch.setattr(planner, "ask_json", ask)
    res = planner.plan(ctx_for(u, t.id, "Build a small CLI tool and verify it works"))
    verify = next(x for x in res.new_tasks if x["capability"] == "software.verify")
    assert verify["params"]["command"] == ["{python}", "{project}/main.py"]
    assert len(calls) == 1  # fixed without asking the model again


def test_without_an_existing_entry_point_the_model_is_asked_again(u, monkeypatch):
    """No project files exist yet (nothing was generated before): the guard cannot guess a command, so it rejects
    the plan with an explicit reason, naming the task and the missing param, and the model is asked again -- the
    same mechanism as the existing 'unknown capabilities' retry."""
    t = u.engine.create_ticket("Build a tool")
    attempts = []

    def ask(_ctx, _role, prompt, *a, **k):
        attempts.append(prompt)
        if len(attempts) == 1:
            return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": VERIFY_NO_COMMAND}
        fixed = [
            VERIFY_NO_COMMAND[0],
            {**VERIFY_NO_COMMAND[1], "params": {"command": ["{python}", "{project}/main.py"]}},
        ]
        return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": fixed}

    monkeypatch.setattr(planner, "ask_json", ask)
    res = planner.plan(ctx_for(u, t.id, "Build a small CLI tool and verify it works"))
    assert len(attempts) == 2
    assert "software.verify" in attempts[1] and "params.command" in attempts[1]
    verify = next(x for x in res.new_tasks if x["capability"] == "software.verify")
    assert verify["params"]["command"] == ["{python}", "{project}/main.py"]


def test_a_plan_that_never_fixes_it_is_refused_not_crashed_at_execution(u, monkeypatch):
    """Both attempts omit params.command: the planner raises its own clear AdapterError right away -- never the
    old silent pass-through that only blew up later, inside software.verify's subprocess call."""
    monkeypatch.setattr(planner, "ask_json", plan_once(VERIFY_NO_COMMAND))
    t = u.engine.create_ticket("Build a tool")
    with pytest.raises(AdapterError, match="software.verify"):
        planner.plan(ctx_for(u, t.id, "Build a small CLI tool and verify it works"))


def test_prompt_documents_the_command_requirement(u, monkeypatch):
    """Instruction 7: the planner's own prompt now tells the model what software.verify needs, the same way
    instruction 6 already documents content.structured's params."""
    captured = {}

    def ask(_ctx, _role, prompt, *a, **k):
        captured["prompt"] = prompt
        return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": []}

    monkeypatch.setattr(planner, "ask_json", ask)
    t = u.engine.create_ticket("x")
    with pytest.raises(AdapterError):
        planner.plan(ctx_for(u, t.id, "do a thing"))
    assert "software.verify needs params.command" in captured["prompt"]
    assert "{python}" in captured["prompt"] and "{project}" in captured["prompt"] and "{out}" in captured["prompt"]


def test_a_sure_line_with_an_unfixable_verify_task_falls_back_to_the_model(monkeypatch):
    """_plan_from_route (the deterministic, no-model path for a 'sure' production line) never ships a
    software.verify task it cannot complete: it defers to the model loop instead."""
    from usine.builtins.planner import _plan_from_route

    route = SimpleNamespace(recipe="", tasks=VERIFY_NO_COMMAND, line="code", why="", summary=lambda: "code", workflow=None)
    ctx = SimpleNamespace(
        catalogue=CAT,
        artifacts=SimpleNamespace(store=SimpleNamespace(find=lambda *a, **k: [])),
        settings=None,
        task=SimpleNamespace(ticket_id="t"),
    )
    assert _plan_from_route(ctx, route, "build it", [], {}, None) is None
