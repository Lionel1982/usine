"""Target tests for the ticket hierarchy (docs/spec-ticket-hierarchy-and-decompose.md).

They describe behaviour that does not exist yet: every test here is expected to FAIL until the feature is built.
They are written first so the specification is executable. Do not weaken a test to make it pass; fix the code.
"""

import pytest
from pydantic import ValidationError

from usine.contracts import Task, Ticket, TicketStatus
from usine.engine import Engine, GraphError
from usine.store import Store


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def make_ticket(eng, title="Root", **fields):
    t = eng.create_ticket(title, **fields)
    eng.activate(t.id)
    return t


def finish_task(eng, task):
    eng.complete_run(eng.start_run(task.id, "test").id, outputs={})


def done_ticket(eng, **fields):
    """A ticket whose only task succeeded, hence DONE under the rules that exist today."""
    t = make_ticket(eng, **fields)
    task = Task(ticket_id=t.id, title="work", capability="text.generate")
    eng.add_tasks(t.id, [task])
    finish_task(eng, task)
    return eng.store.require(Ticket, t.id)


# ------------------------------------------------------------------ data model


def test_ticket_has_hierarchy_fields_with_safe_defaults():
    t = Ticket(title="x")
    assert t.parent_id is None
    assert t.depends_on_tickets == []
    assert t.depth == 0


def test_ticket_depth_is_bounded():
    with pytest.raises(ValidationError):
        Ticket(title="x", depth=4)
    with pytest.raises(ValidationError):
        Ticket(title="x", depth=-1)


def test_old_ticket_documents_still_load(eng):
    """A document written before the feature has none of the new keys."""
    t = make_ticket(eng)
    doc = t.model_dump(exclude={"parent_id", "depends_on_tickets", "depth"})
    loaded = Ticket.model_validate(doc)
    assert loaded.parent_id is None and loaded.depth == 0


def test_store_finds_children_by_parent(eng):
    root = make_ticket(eng, "root")
    a = make_ticket(eng, "a", parent_id=root.id, depth=1)
    b = make_ticket(eng, "b", parent_id=root.id, depth=1)
    make_ticket(eng, "unrelated")
    found = eng.store.find(Ticket, parent_id=root.id)
    assert {t.id for t in found} == {a.id, b.id}


def test_migration_adds_parent_column_to_existing_database(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    cx = sqlite3.connect(path)
    cx.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    cx.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    cx.execute(
        "CREATE TABLE tickets (id TEXT PRIMARY KEY, status TEXT, request_id TEXT, project_id TEXT, doc TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    cx.commit()
    cx.close()
    Store(path).close()
    Store(path).close()  # idempotent
    cols = [r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(tickets)")]
    assert "parent_id" in cols
    assert sqlite3.connect(path).execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2"


# ------------------------------------------------------------------ parent closing rules


def test_parent_with_open_child_is_not_done(eng):
    root = make_ticket(eng, "root")
    child = make_ticket(eng, "child", parent_id=root.id, depth=1)
    eng.add_tasks(child.id, [Task(ticket_id=child.id, title="work", capability="text.generate")])
    task = Task(ticket_id=root.id, title="plan", capability="plan.request")
    eng.add_tasks(root.id, [task])
    finish_task(eng, task)
    assert eng.refresh(root.id).status != TicketStatus.DONE


def test_parent_is_done_when_all_children_are_done(eng):
    root = make_ticket(eng, "root")
    plan = Task(ticket_id=root.id, title="plan", capability="plan.request")
    eng.add_tasks(root.id, [plan])
    finish_task(eng, plan)
    kids = []
    for name in ("a", "b"):
        c = make_ticket(eng, name, parent_id=root.id, depth=1)
        task = Task(ticket_id=c.id, title="work", capability="text.generate")
        eng.add_tasks(c.id, [task])
        finish_task(eng, task)
        kids.append(c)
    assert all(eng.store.require(Ticket, k.id).status == TicketStatus.DONE for k in kids)
    assert eng.refresh(root.id).status == TicketStatus.DONE


def test_failed_child_does_not_hide_running_siblings(eng):
    root = make_ticket(eng, "root")
    plan = Task(ticket_id=root.id, title="plan", capability="plan.request")
    eng.add_tasks(root.id, [plan])
    finish_task(eng, plan)
    failing = make_ticket(eng, "failing", parent_id=root.id, depth=1)
    ftask = Task(ticket_id=failing.id, title="x", capability="text.generate", max_attempts=1)
    eng.add_tasks(failing.id, [ftask])
    eng.fail_run(eng.start_run(ftask.id, "test").id, "boom")
    running = make_ticket(eng, "running", parent_id=root.id, depth=1)
    eng.add_tasks(running.id, [Task(ticket_id=running.id, title="y", capability="text.generate")])
    assert eng.refresh(root.id).status == TicketStatus.ACTIVE
    # once the sibling ends, the failure surfaces on the parent
    rtask = eng.store.find(Task, ticket_id=running.id)[0]
    finish_task(eng, rtask)
    final = eng.refresh(root.id)
    assert final.status == TicketStatus.FAILED
    assert failing.id in final.goal or failing.id in str(eng.store.events(ticket_id=root.id))


# ------------------------------------------------------------------ dependencies between tickets


def test_child_waits_for_ticket_dependency(eng):
    root = make_ticket(eng, "root")
    base = make_ticket(eng, "foundation", parent_id=root.id, depth=1)
    dependent = eng.create_ticket("elves", parent_id=root.id, depth=1, depends_on_tickets=[base.id])
    eng.activate(dependent.id)
    eng.add_tasks(dependent.id, [Task(ticket_id=dependent.id, title="design", capability="text.generate")])
    assert dependent.id not in {t.ticket_id for t in eng.ready_tasks()}
    task = Task(ticket_id=base.id, title="work", capability="text.generate")
    eng.add_tasks(base.id, [task])
    finish_task(eng, task)
    eng.refresh(root.id)
    assert dependent.id in {t.ticket_id for t in eng.ready_tasks()}


def test_child_is_cancelled_when_its_dependency_fails(eng):
    root = make_ticket(eng, "root")
    base = make_ticket(eng, "foundation", parent_id=root.id, depth=1)
    dependent = eng.create_ticket("elves", parent_id=root.id, depth=1, depends_on_tickets=[base.id])
    eng.activate(dependent.id)
    task = Task(ticket_id=base.id, title="work", capability="text.generate", max_attempts=1)
    eng.add_tasks(base.id, [task])
    eng.fail_run(eng.start_run(task.id, "test").id, "boom")
    eng.refresh(root.id)
    assert eng.store.require(Ticket, dependent.id).status == TicketStatus.CANCELLED


# ------------------------------------------------------------------ creating children from a result


def spec(key, **kw):
    return {"key": key, "title": f"{key} expansion", "request": f"Create the {key} card series.", **kw}


def test_new_tickets_creates_children_with_dependencies(eng):
    root = make_ticket(eng, "root")
    ids = eng.create_children(root.id, [spec("foundation"), spec("elves", depends_on=["foundation"]), spec("dwarves", depends_on=["foundation"])])
    kids = {t.title: t for t in eng.store.find(Ticket, parent_id=root.id)}
    assert len(ids) == 3 and set(kids) == {"foundation expansion", "elves expansion", "dwarves expansion"}
    assert all(k.depth == 1 for k in kids.values())
    assert kids["elves expansion"].depends_on_tickets == [kids["foundation expansion"].id]


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param([spec("only")], id="one-child"),
        pytest.param([spec(f"k{i}") for i in range(21)], id="twenty-one-children"),
        pytest.param([spec("a"), spec("a")], id="duplicate-key"),
        pytest.param([spec("a", depends_on=["ghost"]), spec("b")], id="unknown-dependency"),
        pytest.param([spec("a", depends_on=["b"]), spec("b", depends_on=["a"])], id="cycle"),
    ],
)
def test_invalid_child_lists_create_nothing(eng, bad):
    root = make_ticket(eng, "root")
    with pytest.raises(GraphError):
        eng.create_children(root.id, bad)
    assert eng.store.find(Ticket, parent_id=root.id) == []


def test_depth_limit_blocks_further_decomposition(eng):
    t = make_ticket(eng, "deep", depth=3)
    with pytest.raises(Exception, match="depth"):
        eng.create_children(t.id, [spec("a"), spec("b")])


def test_duplicate_title_guard(eng):
    root = make_ticket(eng, "root")
    make_ticket(eng, "elves expansion")
    with pytest.raises(Exception, match="duplicate"):
        eng.create_children(root.id, [spec("elves"), spec("dwarves")])
