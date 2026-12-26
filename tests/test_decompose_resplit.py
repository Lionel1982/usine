"""Re-splitting a child that is too big (spec section 11, open question 3; decided 15 Dec 2026).

A child ticket whose planning fails because the work is too large (failure_kind="size") gets ONE plan.decompose
task instead of failing. An environment failure or an ordinary component failure is never re-split: it fails as
before. Guards: depth limit, descendants limit, one re-split per ticket, the human approval is unchanged.
Written before the code.
"""

import pytest

from usine.contracts import Task, Ticket, TicketStatus
from usine.engine import Engine
from usine.store import Store


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def make_ticket(eng, title="Root", **fields):
    t = eng.create_ticket(title, **fields)
    eng.activate(t.id)
    return t


def child_with_plan(eng, depth=1, title="Elves expansion"):
    """A root ticket with a finished plan, and a child whose plan.request is ready to run."""
    root = make_ticket(eng, "Root")
    done = Task(ticket_id=root.id, title="plan", capability="plan.request")
    eng.add_tasks(root.id, [done])
    eng.complete_run(eng.start_run(done.id, "test").id, outputs={})
    child = make_ticket(eng, title, parent_id=root.id, depth=depth)
    plan = Task(
        ticket_id=child.id,
        title="Understand the request and plan the work",
        capability="plan.request",
        max_attempts=1,
        inputs={"request": f"Create the {title} card series for the game.", "project_id": None, "attachments": []},
    )
    eng.add_tasks(child.id, [plan])
    return root, child, plan


def fail(eng, task, kind, error="the plan exceeds the unit limits"):
    return eng.fail_run(eng.start_run(task.id, "test").id, error, failure_kind=kind)


def decompose_tasks(eng, ticket_id):
    return [t for t in eng.store.find(Task, ticket_id=ticket_id) if t.capability == "plan.decompose"]


def test_size_failure_of_a_child_adds_one_decompose_task_instead_of_failing(eng):
    root, child, plan = child_with_plan(eng)
    fail(eng, plan, "size")
    [dec] = decompose_tasks(eng, child.id)
    assert dec.inputs["request"] and dec.params.get("resplit") is True
    assert eng.store.require(Ticket, child.id).status == TicketStatus.ACTIVE


def test_the_decompose_task_carries_the_reason_the_work_was_too_big(eng):
    root, child, plan = child_with_plan(eng)
    fail(eng, plan, "size", error="the plan exceeds the unit limits: 22 tasks")
    [dec] = decompose_tasks(eng, child.id)
    assert "22 tasks" in dec.params["resplit_reason"]


@pytest.mark.parametrize("kind", ["environment", "component"])
def test_environment_and_component_failures_are_never_re_split(eng, kind):
    root, child, plan = child_with_plan(eng)
    fail(eng, plan, kind, error="read-only lock held")
    assert decompose_tasks(eng, child.id) == []
    assert eng.store.require(Ticket, child.id).status == TicketStatus.FAILED


def test_a_child_is_re_split_only_once(eng):
    root, child, plan = child_with_plan(eng)
    fail(eng, plan, "size")
    [dec] = decompose_tasks(eng, child.id)
    # the split itself fails, then a later plan fails for size too: no second plan.decompose is ever added
    fail(eng, dec, "component", error="the decomposer could not produce a valid split")
    replan = Task(ticket_id=child.id, title="plan again", capability="plan.request", max_attempts=1, inputs=dict(plan.inputs))
    eng.add_tasks(child.id, [replan])
    fail(eng, replan, "size")
    assert len(decompose_tasks(eng, child.id)) == 1
    assert eng.store.require(Ticket, child.id).status == TicketStatus.FAILED


def test_no_re_split_at_the_maximum_depth(eng):
    root, child, plan = child_with_plan(eng, depth=3)
    fail(eng, plan, "size")
    assert decompose_tasks(eng, child.id) == []
    assert eng.store.require(Ticket, child.id).status == TicketStatus.FAILED


def test_no_re_split_when_the_root_would_exceed_its_descendants_limit(eng, monkeypatch):
    root, child, plan = child_with_plan(eng)
    eng.create_children(child.id, [{"key": "a", "title": "A", "request": "Create the a card series."}, {"key": "b", "title": "B", "request": "Create the b card series."}])
    # the root now has 3 descendants (the child and its two children): a limit of 3 leaves no room for a re-split
    monkeypatch.setattr(Engine, "RESPLIT_MAX_DESCENDANTS", 3)
    fail(eng, plan, "size")
    assert decompose_tasks(eng, child.id) == []


def test_a_root_ticket_is_not_re_split_by_this_rule(eng):
    root = make_ticket(eng, "Root")
    plan = Task(ticket_id=root.id, title="plan", capability="plan.request", max_attempts=1)
    eng.add_tasks(root.id, [plan])
    fail(eng, plan, "size")
    assert decompose_tasks(eng, root.id) == []


def test_the_parent_stays_active_while_its_child_is_being_re_split(eng):
    root, child, plan = child_with_plan(eng)
    fail(eng, plan, "size")
    assert eng.refresh(root.id).status == TicketStatus.ACTIVE
    events = [e.summary for e in eng.store.events(ticket_id=child.id)]
    assert any("too big" in s or "re-split" in s for s in events)
