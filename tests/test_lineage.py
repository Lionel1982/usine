"""Target tests for lineage (docs/spec-workflow-roles-and-lineage.md, section 7, tests 8-12).

Tests that need the ticket hierarchy (Ticket.parent_id, from the hierarchy spec) are skipped while that field
does not exist; the lineage code itself treats a missing field as "every ticket is a root".
"""

import pytest

from usine.contracts import Artifact, Task, Ticket
from usine.engine import Engine
from usine.store import Store

HAS_HIERARCHY = "parent_id" in Ticket.model_fields
needs_hierarchy = pytest.mark.skipif(not HAS_HIERARCHY, reason="Ticket.parent_id not implemented yet (hierarchy spec)")


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def epic_with_story(eng):
    req = eng.create_request("Create 10 extensions")
    epic = eng.create_ticket("Extensions", request_id=req.id)
    eng.activate(epic.id)
    story = eng.create_ticket("Elves", request_id=req.id, parent_id=epic.id, depth=1)
    eng.activate(story.id)
    return req, epic, story


def add_step(eng, ticket, title="design the Elves cards", capability="content.design", **kw):
    t = Task(ticket_id=ticket.id, title=title, capability=capability, **kw)
    return eng.add_tasks(ticket.id, [t])[0]


def test_task_origin_defaults_to_none():
    assert Task(ticket_id="tkt_x", title="x", capability="text.generate").origin_task_id is None


@needs_hierarchy
def test_lineage_of_run_walks_up_to_request(eng):
    req, epic, story = epic_with_story(eng)
    step = add_step(eng, story)
    run = eng.start_run(step.id, "gpt-oss:20b")
    chain = eng.lineage(run.id)
    assert [n["level"] for n in chain] == ["run", "step", "story", "epic", "request"]
    assert [n["id"] for n in chain] == [run.id, step.id, story.id, epic.id, req.id]
    for n in chain:
        assert {"level", "id", "title", "role", "status"} <= set(n)
    assert chain[1]["role"] == "content.design"


def test_lineage_without_hierarchy_stops_at_ticket_then_request(eng):
    req = eng.create_request("need")
    t = eng.intake(req.id)
    step = eng.store.find(Task, ticket_id=t.id)[0]
    chain = eng.lineage(step.id)
    assert [n["level"] for n in chain] == ["step", "epic", "request"]
    assert chain[-1]["id"] == req.id


@needs_hierarchy
def test_lineage_of_artifact_goes_through_its_task(eng):
    req, epic, story = epic_with_story(eng)
    step = add_step(eng, story)
    art = Artifact(name="cards.json", task_id=step.id, ticket_id=story.id)
    eng.store.put(art)
    chain = eng.lineage(art.id)
    assert [n["level"] for n in chain] == ["artifact", "step", "story", "epic", "request"]
    assert chain[1]["id"] == step.id


def test_lineage_unknown_id_raises(eng):
    with pytest.raises(KeyError):
        eng.lineage("tsk_doesnotexist")


def _walk(node, tickets, steps):
    for s in node.get("steps", []):
        steps.append(s["id"])
    for c in node.get("children", []):
        tickets.append(c["id"])
        _walk(c, tickets, steps)


@needs_hierarchy
def test_tree_contains_every_descendant_exactly_once(eng):
    req, epic, story = epic_with_story(eng)
    story2 = eng.create_ticket("Water folk", request_id=req.id, parent_id=epic.id, depth=1)
    eng.activate(story2.id)
    sub = eng.create_ticket("sub-story", parent_id=story.id, depth=2)  # no request_id: still found via parent
    eng.activate(sub.id)
    s1 = add_step(eng, epic, "decompose", "plan.decompose")
    s2 = add_step(eng, story)
    s3 = add_step(eng, story2)
    s4 = add_step(eng, sub)
    tree = eng.tree(req.id)
    assert tree["level"] == "request" and tree["id"] == req.id
    tickets, steps = [], []
    _walk(tree, tickets, steps)
    assert sorted(tickets) == sorted([epic.id, story.id, story2.id, sub.id])
    assert len(tickets) == len(set(tickets))
    assert sorted(steps) == sorted([s1.id, s2.id, s3.id, s4.id])
    assert len(steps) == len(set(steps))
    assert tree["children"][0]["level"] == "epic"
    assert {c["level"] for c in tree["children"][0]["children"]} == {"story"}


@needs_hierarchy
def test_timeline_of_epic_includes_story_events_in_time_order(eng):
    req, epic, story = epic_with_story(eng)
    add_step(eng, epic, "decompose", "plan.decompose")
    step = add_step(eng, story)
    eng.complete_run(eng.start_run(step.id, "test").id, outputs={})
    events = eng.timeline(epic.id)
    tickets = {e.ticket_id for e in events}
    assert {epic.id, story.id} <= tickets
    keys = [(e.ts, e.id) for e in events]
    assert keys == sorted(keys)
    assert any(e.type == "run.succeeded" and e.ticket_id == story.id for e in events)
    assert len({e.id for e in events}) == len(events)


def test_timeline_of_single_ticket(eng):
    t = eng.create_ticket("solo")
    eng.activate(t.id)
    add_step(eng, t)
    events = eng.timeline(t.id)
    assert events and all(e.ticket_id == t.id for e in events)


def test_step_created_by_repair_points_to_failed_step(eng):
    t = eng.create_ticket("repair")
    eng.activate(t.id)
    check = add_step(eng, t, "check", "software.verify")
    repair = Task(ticket_id=t.id, title="repair", capability="software.change")
    eng.complete_run(eng.start_run(check.id, "test").id, outputs={}, continuation=[repair])
    stored = eng.store.require(Task, repair.id)
    assert stored.origin_task_id == check.id
    assert stored.created_by == f"task:{check.id}"
    assert eng.lineage(repair.id)[0]["origin_task_id"] == check.id


def test_explicit_origin_is_kept(eng):
    t = eng.create_ticket("x")
    eng.activate(t.id)
    a = add_step(eng, t, "a", "text.generate")
    b = add_step(eng, t, "b", "text.generate", origin_task_id=a.id)
    assert b.origin_task_id == a.id


@needs_hierarchy
def test_children_created_by_decompose_walk_up_to_the_epic_request(eng):
    req = eng.create_request("Create 10 extensions")
    epic = eng.intake(req.id, title="Extensions")
    decompose = add_step(eng, epic, "decompose", "plan.decompose")
    ids = eng.create_children(
        epic.id,
        [
            {"key": "a", "title": "Foundation", "request": "extension format"},
            {"key": "b", "title": "Elves", "request": "Elves expansion", "depends_on": ["a"]},
        ],
        origin_task_id=decompose.id,
    )
    elves_plan = eng.store.find(Task, ticket_id=ids[1])[0]
    chain = eng.lineage(elves_plan.id)
    assert [n["level"] for n in chain] == ["step", "story", "epic", "request"]
    assert chain[-1]["id"] == req.id  # the need of the epic, not the child's own request
    assert elves_plan.origin_task_id == decompose.id
    tickets, steps = [], []
    _walk(eng.tree(req.id), tickets, steps)
    assert sorted(tickets) == sorted([epic.id, *ids])
    assert len(steps) == len(set(steps))
    events = eng.timeline(epic.id)
    assert any(e.type == "ticket.decomposed" for e in events)
    assert {ids[0], ids[1]} <= {e.ticket_id for e in events}
