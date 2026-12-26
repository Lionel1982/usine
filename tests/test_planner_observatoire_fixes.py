"""21/12, real production of "L'Observatoire des Brumes" (ticket ticket): three defects that cost or
degraded the run, each pinned here.

1. The replan was rejected for `render.multiview` lacking `glb` although _repair_multiview_source can wire it: the
   repair ran after the rejection. One planner call (~6 min locally) was burnt per rejection.
2. A stub `code` (imports + comment) was accepted: the Blender assembly step "succeeded" in 1.3 s and built nothing.
3. Each unsatisfied criterion spawned a plan.research sub-goal (0.1 s, no effect on the criterion): five of them used
   up the sub-goal budget before the missing assets could be produced.
"""

from types import SimpleNamespace

import pytest

from usine import meta
from usine.app import build
from usine.builtins import planner
from usine.config import load

CAT = {
    "media.workflow": {"description": "local ComfyUI workflow"},
    "render.multiview": {"description": "render a GLB from several angles", "inputs": {"type": "object", "required": ["glb"]}},
}


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def ctx_for(u, ticket_id, request, catalogue):
    return SimpleNamespace(
        inputs={"request": request, "project_id": None, "attachments": []},
        params={"replan": "test"},
        catalogue=dict(catalogue),
        settings=u.settings,
        artifacts=u.artifacts,
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


def test_stub_code_is_flagged_but_real_code_is_not():
    stub = {"id": "a", "title": "Assemblage", "capability": "mcp.blender.execute_blender_code",
            "params": {"code": "import bpy\n# Logic to position assets and setup lighting/clouds\n"}}
    only_pass = {"id": "b", "title": "Rien", "capability": "x", "inputs": {"code": "from a import b\npass"}}
    real = {"id": "c", "title": "Scene", "capability": "x", "params": {"code": "import bpy\nbpy.ops.mesh.primitive_cube_add()"}}
    no_code = {"id": "d", "title": "Autre", "capability": "x", "params": {"prompt": "p"}}
    assert planner._stub_code_tasks([stub, only_pass, real, no_code]) == [
        ("Assemblage", "mcp.blender.execute_blender_code"), ("Rien", "x")]


def test_a_multiview_plan_missing_glb_is_repaired_not_rejected(u, monkeypatch):
    attempts = []

    def ask(_ctx, _role, prompt, *a, **k):
        attempts.append(prompt)
        return {"title": "T", "spec": "s", "acceptance": [], "unknowns": [], "recipe": "", "tasks": [
            {"key": "m", "title": "Modele 3D de l'ilot", "capability": "media.workflow",
             "params": {"workflow": "w", "prompt": "floating island"}},
            {"key": "r", "title": "Rendu multi-angles", "capability": "render.multiview", "depends_on": ["m"]},
        ]}

    monkeypatch.setattr(planner, "ask_json", ask)
    monkeypatch.setattr(planner, "_invalid_media_workflows", lambda tasks: [])  # no real ComfyUI in a unit test
    t = u.engine.create_ticket("Observatoire")
    res = planner.plan(ctx_for(u, t.id, "Produire un ilot flottant en 3D", CAT))
    assert len(attempts) == 1, "the plan must be repaired, not sent back to the (slow) planner model"
    model = next(x for x in res.new_tasks if x["capability"] == "media.workflow")
    render = next(x for x in res.new_tasks if x["capability"] == "render.multiview")
    assert render["inputs"]["glb"] == {"from_task": model["id"]}


def test_an_unsatisfied_criterion_does_not_spawn_a_research_subgoal():
    gap = {"key": "criterion:crit_01", "code": "criterion_unsatisfied", "title": "Apporter la preuve du critere : X",
           "detail": "", "priority": 6, "required": True, "criterion_id": "crit_01", "evidence_ids": [], "data": {}}
    progress = {"delivery": {"state": "present"}}
    available = {"plan.research": "builtin.goal-researcher"}
    assert meta._delivery_action(SimpleNamespace(), {"ticket_id": "t"}, gap, progress, available, 1) is None


def test_delivery_waits_for_every_inspector_but_never_creates_a_cycle():
    tasks = [
        {"id": "render", "capability": "render.multiview", "depends_on": []},
        {"id": "audit", "capability": "product.audit", "depends_on": ["render"]},
        {"id": "inspect", "capability": "review.visual_compare", "depends_on": ["render"]},
        {"id": "deliver", "capability": "deliver.package", "title": "Livraison", "depends_on": ["audit"]},
        {"id": "late", "capability": "software.verify", "depends_on": ["deliver"]},  # after delivery: must stay out
    ]
    assert planner._deliver_after_inspections(tasks) == ["Livraison"]
    deliver = next(t for t in tasks if t["id"] == "deliver")
    assert deliver["depends_on"] == ["audit", "inspect"]
    assert planner._deliver_after_inspections(tasks) == []  # idempotent
