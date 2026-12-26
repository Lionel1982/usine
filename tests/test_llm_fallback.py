import types

import pytest

from usine.adapters.base import AdapterError
from usine.builtins import llm


def test_the_last_attempt_of_the_coder_goes_to_the_other_model(monkeypatch):
    seen = []

    def fake(ctx, role, prompt, **kw):
        seen.append(kw.get("model"))
        return types.SimpleNamespace(text="not json", raw={}, retried_without_format=False)

    monkeypatch.setattr(llm, "ask_model", fake)
    ctx = types.SimpleNamespace(params={}, settings=types.SimpleNamespace(models={"coder": "gpt-oss:20b"}, llm=None), log=lambda m: None)
    with pytest.raises(AdapterError):
        llm.ask_json(ctx, "coder", "p", {"type": "object"}, retries=2)
    assert seen == ["gpt-oss:20b", "gpt-oss:20b", llm.DEFAULT_MODELS["coder"]]


def _ctx(models, params=None):
    return types.SimpleNamespace(params=params or {}, settings=types.SimpleNamespace(models=models, llm=None), log=lambda m: None)


def test_planner_invalid_json_goes_to_the_default_model_on_the_last_attempt(monkeypatch):
    seen, answers = [], [
        types.SimpleNamespace(text="not valid JSON", raw={}, retried_without_format=False),
        types.SimpleNamespace(text='{"x": 3}', raw={}, retried_without_format=False),
    ]

    def fake(ctx, role, prompt, **kw):
        seen.append(kw.get("model"))
        return answers.pop(0)

    monkeypatch.setattr(llm, "ask_model", fake)
    ctx = _ctx({"planner": "gpt-oss:20b"})
    assert llm.ask_json(ctx, "planner", "plan", {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}) == {"x": 3}
    assert seen == ["gpt-oss:20b", llm.DEFAULT_MODELS["planner"]]


def test_null_optional_fields_do_not_reject_a_valid_plan_answer(monkeypatch):
    answer = types.SimpleNamespace(text='{"x": 1, "question": null, "recommended": null}', raw={}, retried_without_format=False)
    monkeypatch.setattr(llm, "ask_model", lambda *a, **k: answer)
    schema = {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}, "question": {"type": "string"}, "recommended": {"type": "integer"}}}
    assert llm.ask_json(_ctx({"planner": "gpt-oss:20b"}), "planner", "plan", schema) == {"x": 1}


def test_a_whole_json_object_inside_prose_or_a_fence_is_read(monkeypatch):
    answer = types.SimpleNamespace(text='Here is the plan:\n```json\n{"x": 2}\n```', raw={}, retried_without_format=False)
    monkeypatch.setattr(llm, "ask_model", lambda *a, **k: answer)
    assert llm.ask_json(_ctx({"planner": "gpt-oss:20b"}), "planner", "plan",
                        {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}) == {"x": 2}
