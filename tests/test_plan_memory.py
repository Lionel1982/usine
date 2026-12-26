"""Memory of the plans that worked: reused for similar requests, dropped when results turn bad (24/12)."""

from types import SimpleNamespace

import pytest

from usine import plan_memory as pm
from usine.app import build
from usine.config import load

REQ = "Cree une figurine 3D imprimable de une jeune femme glamour robe soiree style anime japonais corps entier visible pose elegante fond uni"
SIMILAR = "Cree une figurine 3D imprimable de une femme gothique robe noire style manga corps entier visible pose elegante fond uni"
OTHER = "Ecris une chanson triste sur la mer avec guitare acoustique et voix douce pour un film"
ANS = {"title": "x", "recipe": "", "tasks": [{"key": "a", "capability": "media.image"}]}


@pytest.fixture
def store(tmp_path):
    u = build(load(tmp_path / "home"))
    yield u.store
    u.close()


def worked(store, ticket="t1"):
    eid = pm.remember(store, REQ, ANS, ticket)
    pm.outcome(store, ticket, True)
    return eid


def test_nothing_known_means_the_model_plans(store):
    assert pm.find(store, REQ) is None


def test_a_plan_is_not_reused_before_it_has_worked(store):
    pm.remember(store, REQ, ANS, "t1")
    assert pm.find(store, SIMILAR) is None


def test_a_plan_that_worked_is_given_to_a_similar_request_only(store):
    eid = worked(store)
    assert pm.find(store, SIMILAR)["id"] == eid
    assert pm.find(store, OTHER) is None


def test_reuse_counts_and_is_scored_on_the_new_ticket(store):
    eid = worked(store)
    pm.remember(store, SIMILAR, ANS, "t2", reused=eid)
    pm.outcome(store, "t2", True)
    e = pm.find(store, SIMILAR)
    assert e["ok"] == 2 and e["uses"] == 2


def test_a_plan_that_stops_working_is_dropped(store):
    eid = worked(store)
    for i in (2, 3):
        pm.remember(store, SIMILAR, ANS, f"t{i}", reused=eid)
        pm.outcome(store, f"t{i}", False)
    assert pm.find(store, SIMILAR) is None


def test_a_refused_reuse_counts_as_a_failure(store):
    eid = worked(store)
    pm.rejected(store, eid)
    pm.rejected(store, eid)
    assert pm.find(store, SIMILAR) is None


def test_a_ticket_is_scored_once(store):
    worked(store)
    assert pm.outcome(store, "t1", False) is None


def test_a_plan_with_a_question_is_not_kept(store):
    assert pm.remember(store, REQ, {**ANS, "question": "?"}, "t1") is None


def _plan(u, monkeypatch, request, ask):
    from usine.builtins import planner
    from usine.contracts import Task


    ticket = u.engine.create_ticket(request[:20])
    task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
    monkeypatch.setattr(planner, "ask_json", ask)
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    ctx = SimpleNamespace(inputs={"request": request}, params={}, settings=u.settings, task=task, catalogue={"demo.x": {}}, artifacts=u.artifacts)
    return ticket, planner.plan(ctx)


def test_full_path_two_similar_requests_with_different_subjects(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        calls = []

        def model(ctx, role, prompt, schema, system="", **kw):
            calls.append(role)
            return {"recipe": "", "title": "Figurine ANIME", "spec": "une jeune femme anime", "acceptance": ["style anime"], "unknowns": [],
                    "tasks": [{"key": "a", "title": "etape", "capability": "demo.x", "depends_on": [], "inputs": {"prompt": REQ}, "params": {"note": "anime"}}]}

        t1, r1 = _plan(u, monkeypatch, REQ, model)
        assert calls == ["planner"] and "plan_reused" not in r1.outputs

        def never(*a, **k):
            raise AssertionError("the planner model must not be called for a similar request that worked")

        # not scored yet: the model plans again
        t2, r2 = _plan(u, monkeypatch, SIMILAR, model)
        assert len(calls) == 2
        # the first plan worked
        pm.outcome(u.store, t1.id, True)
        t3, r3 = _plan(u, monkeypatch, SIMILAR, never)
        assert r3.outputs["plan_reused"]
        task = r3.new_tasks[0]
        assert SIMILAR in str(task["inputs"]) and "anime" not in str(task["inputs"]).replace("style manga", "")
        assert "jeune femme" not in str(task["inputs"]) and task["capability"] == "demo.x"
        # it stops working: the model plans again
        for t in (t3,):
            pm.outcome(u.store, t.id, False)
        pm.outcome(u.store, t2.id, False)
        n = len(calls)
        _plan(u, monkeypatch, SIMILAR, model)
        assert len(calls) == n + 1
    finally:
        u.close()
