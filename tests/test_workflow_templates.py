"""Target tests for workflow templates (docs/spec-workflow-roles-and-lineage.md, section 7, tests 1-7)."""

import logging

import pytest

from usine import templates as T
from usine.contracts import Task


def deps(res, step):
    return set(step["depends_on"])


def only(res, role):
    steps = res.by_role(role)
    assert len(steps) == 1, (role, res.roles())
    return steps[0]


# ------------------------------------------------------------------ classifier


def test_classifier_kinds():
    assert T.classify(["src/usine/engine.py"], "speed up the scheduler") == T.ENGINE_ONLY
    assert T.classify(["src/usine/static/app.css"], "fix colours") == T.UI
    assert T.classify(["src/game/rules.py"], "change the settings screen") == T.UI
    assert T.classify(["src/game/rules.py"], "new feature: a deck builder screen") == T.NEW_FEATURE_WITH_UI
    assert T.classify(["data/elves.json"], "design 12 Elves cards") == T.CONTENT


# ------------------------------------------------------------------ 1-2 templates


def test_engine_only_story_gets_implement_review_acceptance():
    res = T.apply_template(T.build_template(T.ENGINE_ONLY), T.ENGINE_ONLY)
    assert res.roles() == [T.IMPLEMENT, T.CODE_REVIEW, T.ACCEPT]
    assert not {T.UX, T.UI_DESIGN, T.UI_TEST} & set(res.roles())
    impl, rev, acc = res.steps
    assert deps(res, rev) == {impl["id"]} and deps(res, acc) == {rev["id"]}
    assert res.corrections == []


def test_ui_story_gets_ux_ui_and_ui_test():
    res = T.apply_template(T.build_template(T.UI), T.UI)
    assert {T.UX, T.UI_DESIGN, T.UI_TEST} <= set(res.roles())
    ui_test = only(res, T.UI_TEST)
    assert only(res, T.IMPLEMENT)["id"] in ui_test["depends_on"]


def test_ui_file_touched_adds_ui_test_after_the_step():
    impl = {"id": "s1", "role": T.IMPLEMENT, "title": "impl", "files": ["src/usine/static/board.js", "web/index.html"]}
    rev = {"id": "s2", "role": T.CODE_REVIEW, "title": "rev", "depends_on": ["s1"]}
    acc = {"id": "s3", "role": T.ACCEPT, "title": "acc", "depends_on": ["s2"]}
    res = T.apply_template([impl, rev, acc], T.ENGINE_ONLY)
    ui_test = only(res, T.UI_TEST)
    assert ui_test["depends_on"] == ["s1"]
    assert ui_test["id"] in res.steps[1]["depends_on"]


# ------------------------------------------------------------------ 3 merge verify


def test_three_implementation_steps_get_one_merge_verify():
    steps = [
        {"id": "i1", "role": T.IMPLEMENT, "title": "cards"},
        {"id": "i2", "role": T.IMPLEMENT, "title": "art slots"},
        {"id": "i3", "role": T.IMPLEMENT, "title": "tests"},
        {"id": "r", "role": T.CODE_REVIEW, "title": "review", "depends_on": ["i1", "i2", "i3"]},
        {"id": "a", "role": T.ACCEPT, "title": "accept", "depends_on": ["r"]},
    ]
    res = T.apply_template(steps, T.ENGINE_ONLY)
    merge = only(res, T.MERGE)
    assert {"i1", "i2", "i3"} <= deps(res, merge)
    assert merge["id"] in only(res, T.ACCEPT)["depends_on"]


def test_new_feature_template_merge_depends_on_both_implementations():
    res = T.apply_template(T.build_template(T.NEW_FEATURE_WITH_UI), T.NEW_FEATURE_WITH_UI)
    impl = {s["id"] for s in res.by_role(T.IMPLEMENT)}
    assert len(impl) == 2
    assert impl <= deps(res, only(res, T.MERGE))
    assert len(res.steps) <= T.MAX_STEPS_PER_STORY


# ------------------------------------------------------------------ 4 mandatory step re-added


def test_dropped_mandatory_step_is_readded_and_logged(caplog):
    steps = [
        {"id": "i", "role": T.IMPLEMENT, "title": "impl"},
        {"id": "a", "role": T.ACCEPT, "title": "accept", "depends_on": ["i"]},
    ]
    with caplog.at_level(logging.INFO, logger="usine.templates"):
        res = T.apply_template(steps, T.ENGINE_ONLY)
    review = only(res, T.CODE_REVIEW)
    assert review["depends_on"] == ["i"]
    assert review["id"] in only(res, T.ACCEPT)["depends_on"]
    assert any("code.review" in c for c in res.corrections)
    assert any("code.review" in r.getMessage() for r in caplog.records)


def test_decomposition_gets_plan_review():
    steps = [
        {"id": "d", "role": T.DECOMPOSE, "title": "decompose"},
        {"id": "i", "role": T.IMPLEMENT, "title": "impl", "depends_on": ["d"]},
        {"id": "r", "role": T.CODE_REVIEW, "title": "review", "depends_on": ["i"]},
        {"id": "a", "role": T.ACCEPT, "title": "accept", "depends_on": ["r"]},
    ]
    res = T.apply_template(steps, T.ENGINE_ONLY)
    pr = only(res, T.PLAN_REVIEW)
    assert pr["depends_on"] == ["d"]
    assert pr["id"] in res.steps[1]["depends_on"]


# ------------------------------------------------------------------ 5 over-splitting


def test_nine_steps_rejected():
    steps = [{"id": f"i{n}", "role": T.IMPLEMENT, "title": f"part {n}"} for n in range(9)]
    with pytest.raises(T.TemplateError):
        T.apply_template(steps, T.ENGINE_ONLY)


def test_thirteen_children_rejected():
    T.check_epic_children(12)
    with pytest.raises(T.TemplateError):
        T.check_epic_children(13)
    with pytest.raises(T.TemplateError):
        T.check_epic_children(list(range(13)))


def test_review_only_chain_longer_than_two_refused():
    steps = [
        {"id": "i", "role": T.IMPLEMENT, "title": "impl"},
        {"id": "r1", "role": T.CODE_REVIEW, "title": "r1", "depends_on": ["i"]},
        {"id": "r2", "role": T.CODE_REVIEW, "title": "r2", "depends_on": ["r1"]},
        {"id": "r3", "role": T.CODE_REVIEW, "title": "r3", "depends_on": ["r2"]},
        {"id": "a", "role": T.ACCEPT, "title": "accept", "depends_on": ["r3"]},
    ]
    with pytest.raises(T.TemplateError):
        T.apply_template(steps, T.ENGINE_ONLY)


# ------------------------------------------------------------------ 6 one-screen merge


def test_one_screen_story_merges_ux_and_ui():
    res = T.apply_template(T.build_template(T.UI), T.UI, screens=1)
    assert T.UX not in res.roles()
    design = only(res, T.UI_DESIGN)
    assert design["depends_on"] == []
    assert design["id"] in only(res, T.IMPLEMENT)["depends_on"]


def test_two_screens_keep_ux_and_ui():
    res = T.apply_template(T.build_template(T.UI), T.UI, screens=["a", "b"])
    assert T.UX in res.roles() and T.UI_DESIGN in res.roles()


def test_one_screen_with_new_flow_keeps_ux():
    res = T.apply_template(T.build_template(T.UI), T.UI, screens=1, new_flow=True)
    assert T.UX in res.roles()


# ------------------------------------------------------------------ 7 reviewer model


def test_reviewer_model_differs_from_reviewed():
    steps = T.build_template(T.ENGINE_ONLY)
    steps[0]["model"] = "gpt-oss:20b"
    steps[1]["model"] = "gpt-oss:20b"
    res = T.apply_template(steps, T.ENGINE_ONLY, models=["gpt-oss:20b", "qwen3:14b"])
    assert only(res, T.CODE_REVIEW)["model"] == "qwen3:14b"
    assert res.waiting == []


def test_reviewer_waits_for_decision_with_one_model():
    steps = T.build_template(T.ENGINE_ONLY)
    steps[0]["model"] = "gpt-oss:20b"
    res = T.apply_template(steps, T.ENGINE_ONLY, models=["gpt-oss:20b"])
    review = only(res, T.CODE_REVIEW)
    assert review["status"] == "waiting_decision" and review["model"] is None
    assert res.waiting and res.waiting[0]["step_id"] == review["id"]


# ------------------------------------------------------------------ conversion


def test_tasks_are_accepted_and_returned():
    impl = Task(ticket_id="tkt_x", title="impl", capability=T.IMPLEMENT, params={"files": ["web/app.html"]})
    res = T.apply_template([impl], T.ENGINE_ONLY)
    tasks = T.to_tasks(res.steps, "tkt_x")
    assert {t.capability for t in tasks} == {T.IMPLEMENT, T.UI_TEST, T.CODE_REVIEW, T.ACCEPT}
    assert all(t.ticket_id == "tkt_x" for t in tasks)
    ids = {t.id for t in tasks}
    assert all(set(t.depends_on) <= ids for t in tasks)
