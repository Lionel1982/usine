"""Width check wiring: an 'unsure' width becomes a human decision, and the verdict is recorded on the
ticket (store meta ticket.width.<id>) so a request is classified once."""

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


TEN = "Create expansions: Elves, Water folk, Dwarves, Spectres, Zombies, Otters, Robots, Super heroes, Blob, Gym addicts."
LONG = "x " * 400
CAT = {"plan.decompose": {}, "text.generate": {}}


def key(t):
    return planner.WIDTH_META_PREFIX + t.id


def test_wide_request_is_recorded(u):
    t = u.engine.create_ticket("t")
    res = planner._decompose_task(ctx_for(u, t.id, TEN, catalogue=CAT), TEN, [])
    assert res.new_tasks[0]["capability"] == "plan.decompose"
    assert u.store.meta_get(key(t)) == "wide"


def test_recorded_verdict_is_reused(u):
    t = u.engine.create_ticket("t")
    u.store.meta_set(key(t), "narrow")
    assert planner._decompose_task(ctx_for(u, t.id, TEN, catalogue=CAT), TEN, []) is None


def test_long_request_without_width_model_is_narrow_and_makes_no_model_call(u, monkeypatch):
    calls = []
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: calls.append(1) or {"verdict": "unsure"})
    t = u.engine.create_ticket("t")
    assert planner._decompose_task(ctx_for(u, t.id, LONG, catalogue=CAT), LONG, []) is None
    assert calls == [] and u.store.meta_get(key(t)) == "narrow"


def unsure(u, monkeypatch):
    u.settings.workflow.width_model = True
    calls = []
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: calls.append(a[1]) or {"verdict": "unsure"})
    t = u.engine.create_ticket("t")
    res = planner._decompose_task(ctx_for(u, t.id, LONG, catalogue=CAT), LONG, [])
    return t, res, calls


def test_unsure_becomes_a_question_for_a_human(u, monkeypatch):
    t, res, calls = unsure(u, monkeypatch)
    assert calls == ["decomposer"]
    assert res.question is not None and res.question.options == list(planner.WIDTH_OPTIONS)
    assert res.new_tasks == [] and u.store.meta_get(key(t)) == "unsure"


def test_answer_wide_decomposes_without_a_new_classification(u, monkeypatch):
    t, _, calls = unsure(u, monkeypatch)
    decisions = [{"question": planner.WIDTH_QUESTION, "label": planner.WIDTH_OPTIONS[1]}]
    res = planner._decompose_task(ctx_for(u, t.id, LONG, catalogue=CAT, params={"decisions": decisions}), LONG, [])
    assert res.new_tasks[0]["capability"] == "plan.decompose"
    assert len(calls) == 1 and u.store.meta_get(key(t)) == "wide"


def test_answer_narrow_plans_normally(u, monkeypatch):
    t, _, calls = unsure(u, monkeypatch)
    decisions = [{"question": planner.WIDTH_QUESTION, "label": planner.WIDTH_OPTIONS[0]}]
    assert planner._decompose_task(ctx_for(u, t.id, LONG, catalogue=CAT, params={"decisions": decisions}), LONG, []) is None
    assert len(calls) == 1 and u.store.meta_get(key(t)) == "narrow"


def test_width_from_answer():
    assert planner.width_from_answer([{"question": planner.WIDTH_QUESTION, "text": "split it please"}]) == "wide"
    assert planner.width_from_answer([{"question": planner.WIDTH_QUESTION, "label": "narrow: plan it as one ticket"}]) == "narrow"
    assert planner.width_from_answer([]) == "narrow"
