import pytest
from pydantic import ValidationError

from usine.contracts import (
    ComponentManifest,
    Decision,
    RunStatus,
    Task,
    TaskStatus,
    TicketStatus,
)
from usine.engine import Engine, GraphError
from usine.store import Store


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def ticket(eng, **kw):
    t = eng.create_ticket("New card series", **kw)
    eng.activate(t.id)
    return t


def T(ticket_id, title, cap="text.generate", **kw):
    return Task(ticket_id=ticket_id, title=title, capability=cap, **kw)


# ---------------------------------------------------------------- contracts


def test_contracts_reject_bad_values():
    with pytest.raises(ValidationError):
        Task(ticket_id="t", title="x", capability="Not A Capability")
    with pytest.raises(ValidationError):
        Decision(ticket_id="t", question="Which one?", options=[{"label": "only one"}])
    with pytest.raises(ValidationError):
        ComponentManifest(id="Bad Id", kind="model", capabilities=[{"name": "text.generate"}], execution={"adapter": "ollama"})
    t = Task(ticket_id="t", title="x", capability="image.generate")
    with pytest.raises(ValidationError):
        Task(ticket_id="t", title="x", capability="a.b", id=t.id, depends_on=[t.id])


def test_ids_are_sortable():
    a = Task(ticket_id="t", title="a", capability="x").id
    b = Task(ticket_id="t", title="b", capability="x").id
    assert a.startswith("tsk_") and a != b


# ---------------------------------------------------------------- graph


def test_dependencies_drive_readiness(eng):
    t = ticket(eng)
    a = T(t.id, "rules")
    b = T(t.id, "cards", depends_on=[a.id])
    c = T(t.id, "art", cap="image.generate", depends_on=[b.id])
    eng.add_tasks(t.id, [a, b, c])
    assert [x.id for x in eng.ready_tasks()] == [a.id]
    run = eng.start_run(a.id, "ollama:qwen3")
    eng.complete_run(run.id, outputs={"text": "rules"})
    assert [x.id for x in eng.ready_tasks()] == [b.id]


def test_parallel_branches_are_ready_together(eng):
    t = ticket(eng)
    a = T(t.id, "spec")
    b = T(t.id, "cards", depends_on=[a.id])
    c = T(t.id, "illustrations", cap="image.generate", depends_on=[a.id])
    eng.add_tasks(t.id, [a, b, c])
    eng.complete_run(eng.start_run(a.id, "x").id)
    assert {x.id for x in eng.ready_tasks()} == {b.id, c.id}


def test_cycles_and_unknown_dependencies_are_refused(eng):
    t = ticket(eng)
    a = T(t.id, "a")
    b = T(t.id, "b", depends_on=[a.id])
    eng.add_tasks(t.id, [a, b])
    with pytest.raises(GraphError, match="cycle"):
        eng.update_task(a.id, depends_on=[b.id])
    with pytest.raises(GraphError, match="unknown"):
        eng.add_tasks(t.id, [T(t.id, "c", depends_on=["tsk_nope"])])


def test_add_tasks_is_atomic(eng):
    t = ticket(eng)
    good = T(t.id, "good")
    bad = T(t.id, "bad", depends_on=["tsk_missing"])
    with pytest.raises(GraphError):
        eng.add_tasks(t.id, [good, bad])
    assert eng.store.find(Task, ticket_id=t.id) == []


def test_input_refs_add_dependency_and_resolve(eng):
    t = ticket(eng)
    a = T(t.id, "rules")
    b = T(t.id, "cards", inputs={"rules": {"from_task": a.id, "key": "text"}, "count": 12})
    eng.add_tasks(t.id, [a, b])
    assert eng.store.require(Task, b.id).depends_on == [a.id]
    eng.complete_run(eng.start_run(a.id, "x").id, outputs={"text": "R1"})
    assert eng.resolve_inputs(eng.store.require(Task, b.id)) == {"rules": "R1", "count": 12}


def test_task_spawns_new_tasks_while_running(eng):
    t = ticket(eng)
    a = T(t.id, "split work")
    eng.add_tasks(t.id, [a])
    run = eng.start_run(a.id, "planner")
    child = T(t.id, "card 1", depends_on=[a.id])
    eng.complete_run(run.id, new_tasks=[child])
    got = eng.store.require(Task, child.id)
    assert got.status == TaskStatus.READY and got.created_by == f"task:{a.id}"
    assert eng.store.require(type(t), t.id).status == TicketStatus.ACTIVE


# ---------------------------------------------------------------- failures and retries


def test_failed_run_retries_with_another_component(eng):
    t = ticket(eng)
    a = T(t.id, "cards", max_attempts=2)
    eng.add_tasks(t.id, [a])
    task = eng.fail_run(eng.start_run(a.id, "gpt-oss").id, "bad json")
    assert task.status == TaskStatus.READY and task.excluded_components == ["gpt-oss"]
    task = eng.fail_run(eng.start_run(a.id, "qwen3").id, "timeout")
    assert task.status == TaskStatus.FAILED
    assert eng.store.require(type(t), t.id).status == TicketStatus.FAILED
    stats = {s.component_id: s for s in eng.store.all_stats()}
    assert stats["gpt-oss"].runs == 1 and stats["gpt-oss"].successes == 0


def test_failure_blocks_dependents_and_retry_unblocks(eng):
    t = ticket(eng)
    a = T(t.id, "a", max_attempts=1)
    b = T(t.id, "b", depends_on=[a.id])
    c = T(t.id, "c", depends_on=[b.id])
    d = T(t.id, "independent")
    eng.add_tasks(t.id, [a, b, c, d])
    eng.fail_run(eng.start_run(a.id, "x").id, "boom")
    assert eng.store.require(Task, b.id).status == TaskStatus.BLOCKED
    assert eng.store.require(Task, c.id).status == TaskStatus.BLOCKED
    assert eng.store.require(Task, d.id).status == TaskStatus.READY  # independent work goes on
    eng.retry_task(a.id, component_hint="y")
    assert eng.store.require(Task, a.id).status == TaskStatus.READY
    assert eng.store.require(Task, b.id).status == TaskStatus.PENDING
    assert eng.store.require(Task, c.id).status == TaskStatus.PENDING


def test_recover_interrupted_runs_without_spending_attempts(tmp_path):
    db = tmp_path / "u.db"
    e1 = Engine(Store(db))
    t = ticket(e1)
    a = T(t.id, "long render", max_attempts=1)
    e1.add_tasks(t.id, [a])
    run = e1.start_run(a.id, "comfyui")
    e2 = Engine(Store(db))  # "restart"
    assert [r.id for r in e2.recover()] == [run.id]
    task = e2.store.require(Task, a.id)
    assert task.status == TaskStatus.READY and task.attempts == 0
    assert e2.store.require(type(run), run.id).status == RunStatus.INTERRUPTED


def test_recover_only_restarts_the_interrupted_task_and_keeps_succeeded_work(tmp_path):
    db = tmp_path / "targeted.db"
    e1 = Engine(Store(db))
    t = ticket(e1)
    done = T(t.id, "already succeeded")
    running = T(t.id, "long render waiting on it", max_attempts=1, depends_on=[done.id])
    e1.add_tasks(t.id, [done, running])
    first = e1.start_run(done.id, "fast-component")
    e1.complete_run(first.id)
    second = e1.start_run(running.id, "comfyui")

    e2 = Engine(Store(db))  # process restart, same durable store
    assert [r.id for r in e2.recover()] == [second.id]
    assert e2.store.require(Task, done.id).status == TaskStatus.SUCCEEDED
    assert [r.id for r in e2.store.find(type(first), task_id=done.id)] == [first.id]
    assert e2.store.require(Task, running.id).status == TaskStatus.READY
    assert e2.store.require(Task, running.id).attempts == 0


# ---------------------------------------------------------------- decisions


def test_decision_blocks_only_its_task(eng):
    t = ticket(eng)
    a = T(t.id, "theme")
    b = T(t.id, "cards", depends_on=[a.id])
    c = T(t.id, "simulation tooling")
    eng.add_tasks(t.id, [a, b, c])
    d = eng.open_decision(t.id, "Dark or light theme?", ["dark", "light"], recommended=0, task_id=a.id)
    assert {x.id for x in eng.ready_tasks()} == {c.id}
    eng.complete_run(eng.start_run(c.id, "x").id)
    assert eng.store.require(type(t), t.id).status == TicketStatus.WAITING_DECISION
    eng.answer_decision(d.id, 1, by="the owner", source="discord")
    task = eng.store.require(Task, a.id)
    assert task.status == TaskStatus.READY
    assert task.params["decisions"][0]["label"] == "light"
    assert eng.store.require(type(t), t.id).status == TicketStatus.ACTIVE


def test_component_can_park_a_run_on_a_question(eng):
    t = ticket(eng)
    a = T(t.id, "cards", max_attempts=1)
    eng.add_tasks(t.id, [a])
    run = eng.start_run(a.id, "x")
    d = eng.park_run(run.id, "How many cards?", ["12", "24"])
    task = eng.store.require(Task, a.id)
    assert task.status == TaskStatus.WAITING_DECISION and task.attempts == 0
    eng.answer_decision(d.id, 0)
    assert eng.store.require(Task, a.id).status == TaskStatus.READY


# ---------------------------------------------------------------- ticket lifecycle and events


def test_pause_resume_cancel_and_done(eng):
    t = ticket(eng)
    a = T(t.id, "a")
    b = T(t.id, "b")
    eng.add_tasks(t.id, [a, b])
    eng.pause(t.id)
    assert eng.ready_tasks() == []
    eng.resume(t.id)
    assert len(eng.ready_tasks()) == 2
    eng.complete_run(eng.start_run(a.id, "x").id)
    eng.cancel_task(b.id, "not needed")
    assert eng.store.require(type(t), t.id).status == TicketStatus.DONE


def test_priority_orders_ready_tasks_across_tickets(eng):
    t1 = ticket(eng, priority=5)
    t2 = ticket(eng, priority=1)
    a = T(t1.id, "a")
    b = T(t2.id, "b")
    eng.add_tasks(t1.id, [a])
    eng.add_tasks(t2.id, [b])
    assert [x.id for x in eng.ready_tasks()] == [b.id, a.id]
    eng.set_priority(t1.id, 0)
    assert [x.id for x in eng.ready_tasks()] == [a.id, b.id]


def test_events_are_persisted_and_resumable(eng):
    seen = []
    eng.bus.subscribe(seen.append, prefix="task.")
    t = ticket(eng)
    eng.add_tasks(t.id, [T(t.id, "a")])
    evs = eng.store.events(ticket_id=t.id)
    types = [e.type for e in evs]
    assert "ticket.created" in types and "task.created" in types and "plan.changed" in types
    assert any(e.type == "task.status" for e in seen)
    last = evs[-1].id
    eng.post_message("Use darker colours", author="the owner", source="discord", ticket_id=t.id)
    newer = eng.store.events(after=last)
    assert [e.type for e in newer] == ["message.posted"] and newer[0].data["author"] == "the owner"


def test_revise_ticket_bumps_revision(eng):
    t = ticket(eng)
    t2 = eng.revise_ticket(t.id, spec="12 cards, 3 factions", unknowns=["card frame size?"], reason="spec v2")
    assert t2.revision == t.revision + 1 + 0 and t2.unknowns == ["card frame size?"]
    with pytest.raises(ValueError):
        eng.revise_ticket(t.id, status="done")
