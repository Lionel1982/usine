"""23/12 (the owner): improve a 3D model by iterations; repair it in place, keep a repair only if it is better, regenerate last."""

import time

import pytest

from usine import modeler, review
from usine.adapters.base import RunContext
from usine.builtins import refine3d as R
from usine.contracts import Task

GOOD = {"base_colour_texture": True, "vertex_colours": False, "uv": True, "normals": True, "triangles": 1000, "vertices": 600}
TWO = [{"vertices": 500, "diagonal": 1.0}, {"vertices": 480, "diagonal": 1.0}]
ONE = TWO[:1]


def test_a_stray_copy_or_missing_normals_is_repairable_in_place():
    assert R.ops_for(GOOD, TWO)[0] == "fragments"
    assert "normals" in R.ops_for({**GOOD, "normals": False}, ONE)
    assert R.ops_for(GOOD, ONE) == []  # nothing visible in the file and nothing said: no pointless repair
    assert "holes" in R.ops_for(GOOD, ONE, "le maillage a des trous")


def test_a_grey_model_is_not_repairable_by_geometry_work():
    grey = {**GOOD, "base_colour_texture": False, "uv": False}
    assert R.ops_for(grey, TWO) == []  # colour and UV come from a new generation, not from a repair


def test_a_repair_is_kept_only_when_the_model_is_better_and_lost_nothing():
    ok, _ = R.accept(GOOD, GOOD, TWO, ONE, {"dropped_parts": 1, "dropped_vertices": 480})
    assert ok
    ok, why = R.accept(GOOD, {**GOOD, "base_colour_texture": False}, TWO, ONE, {"dropped_parts": 1})
    assert not ok and "texture" in why
    ok, _ = R.accept(GOOD, GOOD, ONE, ONE, {"dropped_parts": 0})  # nothing changed
    assert not ok
    ok, why = R.accept(GOOD, {**GOOD, "triangles": 100}, ONE, ONE, {"dropped_parts": 0})
    assert not ok and "geometry" in why


def test_score_counts_extra_large_objects_against_a_model():
    assert R.model_score(GOOD, ONE) > R.model_score(GOOD, TWO)


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _ticket_with_model(u, monkeypatch, groups):
    t = u.engine.create_ticket("Une figurine")
    glb = u.artifacts.put_bytes("result/model.glb", b"glTF", filename="model.glb", ticket_id=t.id)
    model = Task(ticket_id=t.id, title="Modèle 3D", capability="media.workflow", status="succeeded",
                 params={"workflow": "wf_full"}, outputs={"files": [glb.id], "workflow": "wf_full"})
    u.store.put(model)
    monkeypatch.setattr(modeler, "glb_facts", lambda p: GOOD)
    monkeypatch.setattr(modeler, "glb_object_groups", lambda p: groups)
    return t, glb


def test_a_refused_model_with_a_stray_copy_is_repaired_before_anything_is_regenerated(u, monkeypatch):
    t, glb = _ticket_with_model(u, monkeypatch, TWO)
    steps = review.redo_steps(u.store, t.id, ["tsk_verdict"], "plusieurs copies du sujet", u.settings.home)
    assert [s["capability"] for s in steps] == ["3d.refine"]
    assert steps[0]["inputs"] == {"glb": glb.id} and "fragments" in steps[0]["params"]["ops"]
    assert steps[0]["depends_on"] == ["tsk_verdict"]


def test_a_repair_that_did_not_improve_ends_that_path(u, monkeypatch):
    t, glb = _ticket_with_model(u, monkeypatch, TWO)
    u.store.put(Task(ticket_id=t.id, title="Réparer", capability="3d.refine", status="succeeded",
                     outputs={"files": [glb.id], "improved": False}))
    assert review._refine_steps(u.store, t.id, [], "copies", u.settings.home) == []


def test_the_repaired_file_becomes_the_model_under_review(u, monkeypatch):
    t, glb = _ticket_with_model(u, monkeypatch, TWO)
    new = u.artifacts.put_bytes("result/model.glb", b"glTF2", filename="model.glb", ticket_id=t.id)
    u.store.put(Task(ticket_id=t.id, title="Réparer", capability="3d.refine", status="succeeded", outputs={"files": [new.id], "improved": True}))
    made = [x for x in u.store.find(Task, ticket_id=t.id) if x.capability in review.MODEL_MAKERS and (x.outputs or {}).get("files")]
    assert len(made) == 2 and review.MODEL_MAKERS == ("media.workflow", "3d.refine")


def _run(u, tmp_path, glb_id):
    wd = tmp_path / "wd"
    wd.mkdir(exist_ok=True)
    task = Task(ticket_id="tkt_r", title="Réparer", capability="3d.refine", params={"ops": ["fragments"]})
    return RunContext(task=task, inputs={"glb": glb_id}, run_id="run_r", workdir=wd, artifacts=u.artifacts,
                      deadline=time.monotonic() + 60, settings=u.settings)


def test_a_rejected_repair_returns_the_original_untouched(u, tmp_path, monkeypatch):
    art = u.artifacts.put_bytes("result/model.glb", b"glTF", filename="model.glb", ticket_id="tkt_r")
    monkeypatch.setattr(modeler, "blender_exe", lambda: "blender")
    monkeypatch.setattr(modeler, "glb_facts", lambda p: GOOD)
    monkeypatch.setattr(modeler, "glb_object_groups", lambda p: ONE)

    def fake(cmd, **kw):
        (tmp_path / "wd" / "refined.glb").write_bytes(b"glTF")
        (tmp_path / "wd" / "refine_report.json").write_text('{"dropped_parts": 0, "dropped_vertices": 0}')

        class P:
            returncode, stdout, stderr = 0, "", ""
        return P()

    monkeypatch.setattr(R.subprocess, "run", fake)
    res = R.refine(_run(u, tmp_path, art.id))
    assert res.outputs["improved"] is False and res.outputs["files"] == [art.id]


def test_when_the_loop_gives_up_the_best_model_is_the_one_delivered(u, monkeypatch):
    """23/12 (the owner): a later attempt that came out worse must not replace a better model."""
    t = u.engine.create_ticket("Une figurine")
    good = u.artifacts.put_bytes("result/model.glb", b"GOOD", filename="model.glb", ticket_id=t.id)
    bad = u.artifacts.put_bytes("result/model.glb", b"BAD", filename="model.glb", ticket_id=t.id)
    u.store.put(Task(ticket_id=t.id, title="3D 1", capability="media.workflow", status="succeeded", outputs={"files": [good.id]}))
    u.store.put(Task(ticket_id=t.id, title="3D 2", capability="media.workflow", status="succeeded", outputs={"files": [bad.id]}))
    monkeypatch.setattr(modeler, "glb_facts", lambda p: GOOD if p.read_bytes() == b"GOOD" else {**GOOD, "base_colour_texture": False, "uv": False})
    monkeypatch.setattr(modeler, "glb_object_groups", lambda p: ONE)
    ctx = RunContext(task=Task(ticket_id=t.id, title="Juge", capability="review.verdict"), inputs={}, run_id="r", workdir=u.settings.home,
                     artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
    res = review._reserve(ctx, {"decision": "reservations"})
    kept = res.outputs["kept_best_model"]
    assert kept and kept[0]["restored"] == good.id
    assert u.artifacts.path(u.artifacts.latest(t.id, "result/model.glb")).read_bytes() == b"GOOD"


def test_proportion_complaints_the_geometry_can_fix_are_read_from_the_judge_words():
    assert R.proportion_factors("La tête est trop grosse et le personnage trop mince") == {"head": 0.88, "width": 1.12}
    assert R.proportion_factors("the head is too small") == {"head": 1.12}
    assert R.proportion_factors("la cravate doit être rouge") == {}  # a colour is not a proportion
    assert "proportions" in R.ops_for(GOOD, ONE, "la tête est trop grosse")
    assert "smooth" in R.ops_for(GOOD, ONE, "surface irrégulière et bruitée")


def test_a_regeneration_always_says_why_it_was_not_a_repair():
    note = review._regeneration_note([{"capability": "media.image"}, {"capability": "media.workflow"}])
    assert "ne se retouche pas" in note["why_regenerated"]
    assert review._regeneration_note([{"capability": "3d.refine"}]) == {}
