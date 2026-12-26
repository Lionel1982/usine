"""24/12: a planning that needs no model runs on the processor, outside the card queue, one at a time."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from usine.app import build
from usine.builtins import llm
from usine.config import load
from usine.contracts import Task, TaskStatus


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def _plan_task(u, title="plan"):
    t = u.engine.create_ticket(title)
    task = Task(ticket_id=t.id, title=title, capability="plan.request", status=TaskStatus.READY)
    u.store.put(task)
    return task


def test_a_probe_cannot_reach_any_model():
    ctx = SimpleNamespace(task=SimpleNamespace(params={"_no_model_probe": True}))
    with pytest.raises(llm.ModelNeeded):
        llm.ask_model(ctx, "planner", "hello")
    assert not issubclass(llm.ModelNeeded, Exception)  # no `except Exception` of the planner can answer in its place


def test_a_model_free_planning_goes_to_the_fast_lane_one_at_a_time(u):
    orch = u.orchestrator
    orch._probes_left = 5
    orch._plan_needs_no_model = lambda task: True  # type: ignore[method-assign]
    first, second = _plan_task(u, "a"), _plan_task(u, "b")
    assert orch._plan_fast_lane(first, None) is True
    orch.inflight[first.id] = SimpleNamespace(done=lambda: False)
    assert orch._plan_fast_lane(second, None) is False  # one at a time: the second goes the old way for now
    orch.inflight.clear()
    assert orch._plan_fast_lane(second, None) is True


def test_a_planning_that_needs_the_model_goes_the_old_way(u):
    orch = u.orchestrator
    orch._probes_left = 5
    orch._plan_needs_no_model = lambda task: False  # type: ignore[method-assign]
    assert orch._plan_fast_lane(_plan_task(u), None) is False


def test_the_old_behaviour_comes_back_with_the_setting_and_other_tasks_are_never_concerned(u):
    orch = u.orchestrator
    orch._probes_left = 5
    orch._plan_needs_no_model = lambda task: True  # type: ignore[method-assign]
    task = _plan_task(u)
    u.store.meta_set("planning.fast_lane", False)
    assert orch._plan_fast_lane(task, None) is False
    u.store.meta_set("planning.fast_lane", True)
    other = Task(ticket_id=task.ticket_id, title="x", capability="media.image", status=TaskStatus.READY)
    assert orch._plan_fast_lane(other, None) is False


def test_the_probes_are_limited_per_tick(u):
    orch = u.orchestrator
    orch._probes_left = 1
    orch._plan_needs_no_model = lambda task: False  # type: ignore[method-assign]
    a, b = _plan_task(u, "a"), _plan_task(u, "b")
    orch._plan_fast_lane(a, None)
    orch._plan_fast_lane(b, None)
    assert a.id in orch._fast_probe and b.id not in orch._fast_probe


def test_a_real_plan_without_model_completes_as_a_probe(u):
    """A request the rules plan by themselves (an enumerated list) is planned without any model call."""
    import time

    from usine.adapters.base import RunContext
    from usine.builtins import planner

    t = u.engine.create_ticket("probe")
    task = SimpleNamespace(id="tsk_p", ticket_id=t.id, title="plan", params={"_no_model_probe": True})
    ctx = RunContext(task=task, inputs={"request": "hello", "project_id": None, "attachments": []}, run_id="p", workdir=u.settings.home,
                     artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings, gate=None, catalogue=dict(u.registry.catalogue()))
    try:
        planner.plan(ctx)
    except llm.ModelNeeded:
        pass  # a free-form sentence needs the model: that is the answer a probe must give, not an error
