"""The planner signals a plan that is too big (decided 15 Dec 2026, completes test_decompose_resplit.py).

A plan with more than `plan.max_tasks` tasks (default 15) raises PlanTooLargeError on a CHILD ticket; the
orchestrator turns it into failure_kind="size", which makes the engine re-split the child once. A root ticket keeps
its current behaviour (the plan is accepted). Written before the code: the model is scripted, no GPU.
"""

from types import SimpleNamespace

import pytest

from usine.adapters.base import AdapterError, PlanTooLargeError
from usine.builtins import planner
from usine.contracts import Task, TicketStatus


@pytest.fixture
def u(tmp_path):
    from usine.app import build
    from usine.config import load

    app = build(load(tmp_path / "home"))
    yield app
    app.close()


CAT = {"text.generate": {}, "software.change": {}}


def answer(n_tasks):
    return {
        "title": "T",
        "spec": "S",
        "acceptance": [],
        "unknowns": [],
        "recipe": "",
        "tasks": [{"key": f"k{i}", "title": f"Step {i}", "capability": "text.generate"} for i in range(n_tasks)],
    }


def ctx_for(u, ticket_id, request="Create the Elves card series for the game.", params=None):
    return SimpleNamespace(
        inputs={"request": request, "project_id": None, "attachments": []},
        params=dict(params or {}),
        catalogue=dict(CAT),
        settings=u.settings,
        artifacts=SimpleNamespace(store=u.store),
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


def child_ticket(u):
    root = u.engine.create_ticket("Root")
    u.engine.activate(root.id)
    child = u.engine.create_ticket("Elves", parent_id=root.id, depth=1)
    u.engine.activate(child.id)
    return root, child


@pytest.fixture
def scripted(monkeypatch):
    box = {"n": 15}
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: answer(box["n"]))
    monkeypatch.setattr(planner, "choose_line", lambda ctx, r, a, rec: SimpleNamespace(sure=False, line="unknown", why="", recipe="", workflow="", summary=lambda: ""))
    return box


def test_a_plan_of_exactly_the_limit_is_accepted_on_a_child(u, scripted):
    root, child = child_ticket(u)
    scripted["n"] = 15
    assert len(planner.plan(ctx_for(u, child.id)).new_tasks) == 15


def test_a_plan_over_the_limit_raises_plan_too_large_on_a_child(u, scripted):
    root, child = child_ticket(u)
    scripted["n"] = 16
    with pytest.raises(PlanTooLargeError) as e:
        planner.plan(ctx_for(u, child.id))
    assert "16" in str(e.value) and "15" in str(e.value)


def test_plan_too_large_is_an_adapter_error(u):
    assert issubclass(PlanTooLargeError, AdapterError)


def test_a_root_ticket_keeps_its_current_behaviour_with_a_big_plan(u, scripted):
    root = u.engine.create_ticket("Root")
    u.engine.activate(root.id)
    scripted["n"] = 30
    assert len(planner.plan(ctx_for(u, root.id)).new_tasks) == 30


def test_the_limit_is_configurable(u, scripted):
    root, child = child_ticket(u)
    u.settings.plan.max_tasks = 5
    scripted["n"] = 6
    with pytest.raises(PlanTooLargeError):
        planner.plan(ctx_for(u, child.id))


def test_the_limit_is_read_from_usine_toml_and_validated(tmp_path):
    from pydantic import ValidationError

    from usine.config import load

    home = tmp_path / "h"
    home.mkdir()
    (home / "usine.toml").write_text("[plan]\nmax_tasks = 9\n", encoding="utf-8")
    assert load(home).plan.max_tasks == 9
    assert load(tmp_path / "nothing").plan.max_tasks == 15
    (home / "usine.toml").write_text("[plan]\nmax_tasks = 1\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load(home)


def test_a_quality_refusal_is_not_a_size_failure(u, monkeypatch):
    root, child = child_ticket(u)
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: answer(0))
    monkeypatch.setattr(planner, "choose_line", lambda ctx, r, a, rec: SimpleNamespace(sure=False, line="unknown", why="", recipe="", workflow="", summary=lambda: ""))
    with pytest.raises(AdapterError) as e:
        planner.plan(ctx_for(u, child.id))
    assert not isinstance(e.value, PlanTooLargeError)


def test_orchestrator_marks_the_failure_as_size_and_the_engine_re_splits(u):
    """End to end on the engine: what the orchestrator does with a PlanTooLargeError."""
    from usine.orchestrator import failure_kind_of

    assert failure_kind_of(PlanTooLargeError("the plan has 22 tasks (max 15)")) == "size"
    assert failure_kind_of(AdapterError("cannot start MCP server mcp.regnes")) == "environment"
    assert failure_kind_of(AdapterError("no executable plan")) == "component"
    root, child = child_ticket(u)
    plan = Task(ticket_id=child.id, title="plan", capability="plan.request", max_attempts=1, inputs={"request": "Create the Elves card series.", "project_id": None, "attachments": []})
    u.engine.add_tasks(child.id, [plan])
    err = PlanTooLargeError("the plan has 22 tasks (max 15)")
    u.engine.fail_run(u.engine.start_run(plan.id, "builtin.planner").id, str(err), failure_kind=failure_kind_of(err))
    assert [t.capability for t in u.store.find(Task, ticket_id=child.id)].count("plan.decompose") == 1
    assert u.store.get(type(child), child.id).status == TicketStatus.ACTIVE
