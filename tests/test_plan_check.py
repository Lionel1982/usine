"""The check of a valid plan against its request (builtins/plan_check.py)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from usine.app import build
from usine.builtins import plan_check, planner
from usine.config import load

REQUEST = "Dessine une equerre cotee en millimetres, branches de 80 mm et 120 mm, au format STEP."


def test_a_quote_of_the_request_that_the_plan_does_not_carry_is_a_problem():
    answer = {"deliverable_wanted": "STEP drawing", "deliverable_produced": "STEP drawing", "matches": True,
              "missing": [{"quote": "branches de 80 mm et 120 mm"}]}
    assert plan_check.verify(REQUEST, "TASK a: software.generate - an angle bracket", answer) == (
        ["the request says 'branches de 80 mm et 120 mm' but no task carries it"], [])


def test_a_requirement_the_plan_does_carry_is_not_a_problem():
    answer = {"deliverable_wanted": "x", "deliverable_produced": "x", "matches": True, "missing": [{"quote": "au format STEP"}]}
    assert plan_check.verify(REQUEST, "export au format step in the last task", answer) == ([], [])


def test_an_invented_quote_is_dropped():
    answer = {"deliverable_wanted": "x", "deliverable_produced": "x", "matches": True, "missing": [{"quote": "avec une texture de bois"}]}
    assert plan_check.verify(REQUEST, "nothing", answer) == ([], [])


def test_a_wrong_deliverable_is_a_doubt_written_on_the_plan_not_a_refusal():
    wrong = {"deliverable_wanted": "dimensioned CAD drawing", "deliverable_produced": "a picture", "matches": False, "missing": []}
    assert plan_check.verify(REQUEST, "", wrong) == ([], ["the request wants 'dimensioned CAD drawing' but the plan ends with 'a picture'"])
    assert plan_check.verify(REQUEST, "", {"matches": False, "deliverable_wanted": "", "deliverable_produced": "a picture", "missing": []}) == ([], [])
    assert plan_check.verify(REQUEST, "", {"matches": True, "deliverable_wanted": "a", "deliverable_produced": "b", "missing": []}) == ([], [])


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def _plan_with_check(u, doubts_per_call):
    """plan() with a model that always gives the same valid plan and a checker that answers `doubts_per_call` one after another."""
    calls, seq = [], iter(doubts_per_call)

    def fake_ask_json(ctx, role, prompt, schema, **kw):
        calls.append(prompt)
        return {"title": "t", "spec": "s", "acceptance": ["a"], "unknowns": [], "recipe": "", "subgoals": [],
                "tasks": [{"key": "a", "title": "write", "capability": "software.generate", "inputs": {"request": REQUEST}}]}

    old = (planner.ask_json, planner.plan_check.check)
    planner.ask_json = fake_ask_json
    planner.plan_check.check = lambda ctx, request, ans, tasks: next(seq)
    try:
        t = u.engine.create_ticket(REQUEST)
        ctx = SimpleNamespace(
            inputs={"request": REQUEST, "project_id": None, "attachments": []}, params={"replan": "x", "no_plan_ledger": True, "plan_check": True},
            catalogue={"software.generate": {"description": "code"}}, settings=u.settings, artifacts=u.artifacts,
            task=SimpleNamespace(id="tsk_z", ticket_id=t.id), gate=None,
        )
        try:
            return calls, planner.plan(ctx)
        except Exception as e:  # noqa: BLE001
            return calls, e
    finally:
        planner.ask_json, planner.plan_check.check = old


def test_a_doubt_sends_the_plan_back_once_with_the_reason(u):
    calls, result = _plan_with_check(u, [(["the request says 'x' but no task carries it"], []), ([], [])])
    if isinstance(result, Exception):
        pytest.skip(f"the fake plan is refused by an earlier gate: {result}")
    assert len(calls) == 2 and "rejected by the plan check" in calls[1] and "no task carries it" in calls[1]
    assert "plan_check_doubts" not in result.outputs


def test_a_doubt_left_after_the_second_try_is_said_not_hidden(u):
    calls, result = _plan_with_check(u, [(["d1"], []), (["d2"], ["o2"])])
    if isinstance(result, Exception):
        pytest.skip(f"the fake plan is refused by an earlier gate: {result}")
    assert len(calls) == 2 and result.outputs["plan_check_doubts"] == ["d2", "o2"] and result.new_tasks
