"""20/12 (ticket root-cause fix): the planner can build a dependency graph (depends_on) that is
perfectly ordered while carrying NO DATA at all between its tasks. Two concrete defects from that ticket, both
"succeeded" without anyone touching them:

  - "Comparaison visuelle concept vs 3D" (content.structured) depended on the tasks that made the concept art, the
    3D model and the renders, but inputs == {}; the model truthfully said "no concept art or 3D model renders
    provided" with similarity_score 0, and the task still reported "succeeded".
  - "Nouvelle inspection technique et visuelle" (software.verify) was given params.glb_file = "{task_07_correction}"
    but params.command never referenced {glb_file}: the command printed a fixed string and "verified": true meant
    nothing.

_unwired_dependencies and _dummy_verify_commands catch exactly these two shapes before the plan is ever accepted.
"""

from types import SimpleNamespace

import pytest

from usine.app import build
from usine.builtins import planner
from usine.config import load

CAT = {
    "media.workflow": {},
    "media.image": {},
    "content.structured": {},
    "software.verify": {"inputs": {"type": "object", "required": ["command"]}},
    "review.visual_compare": {},
}


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def ctx_for(u, ticket_id, request, catalogue=None, params=None):
    return SimpleNamespace(
        inputs={"request": request, "project_id": None, "attachments": []},
        params={"replan": "test", **(params or {})},
        catalogue=dict(catalogue or CAT),
        settings=u.settings,
        artifacts=u.artifacts,
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


# ------------------------------------------------------------------ _unwired_dependencies (unit level)


def test_a_task_depending_on_a_producer_with_no_from_reference_is_flagged():
    tasks = [
        {"id": "t1", "title": "3D model", "capability": "media.workflow", "depends_on": [], "inputs": {}, "params": {}},
        {"id": "t2", "title": "Compare", "capability": "content.structured", "depends_on": ["t1"], "inputs": {}, "params": {}},
    ]
    flagged = planner._unwired_dependencies(tasks)
    assert flagged == [("Compare", "content.structured", ["3D model"])]


def test_a_task_that_actually_references_its_producer_is_not_flagged():
    tasks = [
        {"id": "t1", "title": "3D model", "capability": "media.workflow", "depends_on": [], "inputs": {}, "params": {}},
        {
            "id": "t2", "title": "Compare", "capability": "content.structured", "depends_on": ["t1"],
            "inputs": {"model": {"from_task": "t1"}}, "params": {},
        },
    ]
    assert planner._unwired_dependencies(tasks) == []


def test_a_from_task_reference_hidden_inside_params_is_also_accepted():
    tasks = [
        {"id": "t1", "title": "3D model", "capability": "media.workflow", "depends_on": [], "inputs": {}, "params": {}},
        {
            "id": "t2", "title": "Verify", "capability": "software.verify", "depends_on": ["t1"], "inputs": {},
            "params": {"command": ["{python}"], "glb_file": {"from_task": "t1", "key": "files"}},
        },
    ]
    assert planner._unwired_dependencies(tasks) == []


def test_review_and_plan_capabilities_are_exempt_they_read_the_ticket_directly():
    tasks = [
        {"id": "t1", "title": "3D model", "capability": "media.workflow", "depends_on": [], "inputs": {}, "params": {}},
        {"id": "t2", "title": "Compare", "capability": "review.visual_compare", "depends_on": ["t1"], "inputs": {}, "params": {}},
    ]
    assert planner._unwired_dependencies(tasks) == []


def test_a_task_that_does_not_depend_on_any_file_producer_is_not_flagged():
    tasks = [
        {"id": "t1", "title": "Verify", "capability": "software.verify", "depends_on": [], "inputs": {}, "params": {"command": ["x"]}},
        {"id": "t2", "title": "Report", "capability": "content.structured", "depends_on": ["t1"], "inputs": {}, "params": {}},
    ]
    assert planner._unwired_dependencies(tasks) == []


# ------------------------------------------------------------------ _dummy_verify_commands (unit level)


def test_a_file_param_never_placed_in_the_command_is_flagged():
    tasks = [
        {
            "id": "t1", "title": "Inspect", "capability": "software.verify", "depends_on": [],
            "params": {"command": ["python", "-c", "print('ok')"], "glb_file": "{task_x}"},
        }
    ]
    assert planner._dummy_verify_commands(tasks) == [("Inspect", "software.verify", ["glb_file"])]


def test_a_file_param_referenced_as_a_placeholder_is_not_flagged():
    tasks = [
        {
            "id": "t1", "title": "Inspect", "capability": "software.verify", "depends_on": [],
            "params": {"command": ["python", "check.py", "{glb_file}"], "glb_file": "/tmp/x.glb"},
        }
    ]
    assert planner._dummy_verify_commands(tasks) == []


def test_a_verify_task_with_no_file_param_at_all_is_not_flagged():
    tasks = [{"id": "t1", "title": "Inspect", "capability": "software.verify", "depends_on": [], "params": {"command": ["echo", "ok"]}}]
    assert planner._dummy_verify_commands(tasks) == []


# ------------------------------------------------------------------ integration: plan() rejects and retries


def test_plan_rejects_an_unwired_comparison_and_accepts_the_fixed_retry(u, monkeypatch):
    attempts = []
    bad = [
        {"key": "model", "title": "3D model", "capability": "media.workflow"},
        {"key": "compare", "title": "Compare", "capability": "content.structured", "depends_on": ["model"]},
    ]
    good = [
        {"key": "model", "title": "3D model", "capability": "media.workflow"},
        {
            "key": "compare", "title": "Compare", "capability": "content.structured", "depends_on": ["model"],
            "inputs": {"model": {"from": "model"}},
        },
    ]

    def ask(_ctx, _role, prompt, *a, **k):
        attempts.append(prompt)
        tasks = bad if len(attempts) == 1 else good
        return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": tasks}

    monkeypatch.setattr(planner, "ask_json", ask)
    t = u.engine.create_ticket("Compare 3D model")
    res = planner.plan(ctx_for(u, t.id, "Make a 3D model and compare it", catalogue={"media.workflow": {}, "content.structured": {}}))

    assert len(attempts) == 2
    assert "never references them" in attempts[1]
    compare = next(x for x in res.new_tasks if x["capability"] == "content.structured")
    assert compare["inputs"]  # the retry actually carries data


def test_plan_rejects_a_verify_task_whose_command_ignores_its_own_file_param(u, monkeypatch):
    attempts = []
    bad = [{"key": "verify", "title": "Verify", "capability": "software.verify",
            "params": {"command": ["{python}", "-c", "print('ok')"], "glb_file": "/x.glb"}}]
    good = [{"key": "verify", "title": "Verify", "capability": "software.verify",
             "params": {"command": ["{python}", "check.py", "{glb_file}"], "glb_file": "/x.glb"}}]

    def ask(_ctx, _role, prompt, *a, **k):
        attempts.append(prompt)
        tasks = bad if len(attempts) == 1 else good
        return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": tasks}

    monkeypatch.setattr(planner, "ask_json", ask)
    t = u.engine.create_ticket("Verify a file")
    res = planner.plan(ctx_for(u, t.id, "Verify a produced file", catalogue={"software.verify": {}}))

    assert len(attempts) == 2
    assert "inspect nothing" in attempts[1]
    assert res.new_tasks[0]["params"]["command"] == ["{python}", "check.py", "{glb_file}"]


def test_plan_wires_the_data_itself_when_the_model_never_fixes_the_wiring(u, monkeypatch):
    """23/12: refused twice for the same slip, the whole ticket failed. Last try: the producer's result is carried
    into the task's inputs and the plan is accepted."""
    bad = [
        {"key": "model", "title": "3D model", "capability": "media.workflow"},
        {"key": "compare", "title": "Compare", "capability": "content.structured", "depends_on": ["model"]},
    ]
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: {
        "title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": bad,
    })
    t = u.engine.create_ticket("Compare 3D model")
    res = planner.plan(ctx_for(u, t.id, "Make a 3D model and compare it", catalogue={"media.workflow": {}, "content.structured": {}}))
    model = next(x for x in res.new_tasks if x["capability"] == "media.workflow")
    compare = next(x for x in res.new_tasks if x["capability"] == "content.structured")
    assert compare["inputs"]["upstream"] == {"from_task": model["id"]}
    assert compare["depends_on"] == [model["id"]]
