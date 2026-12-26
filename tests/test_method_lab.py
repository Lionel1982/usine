"""Method lab: the loop observe -> diagnose -> try -> measure -> keep, with fake local models and a fake Blender."""

import json

import pytest

from usine import method_lab as M
from usine.artifacts import ArtifactStore
from usine.contracts import Ticket
from usine.store import Store


def scene(objects):
    return {"objects": objects, "camera": "Cam", "engine": "BLENDER_EEVEE"}


def obj(name, tris, loc=(0, 0, 0), kind="MESH"):
    return {"name": name, "type": kind, "parent": None, "dims": [1, 1, 1], "loc": list(loc), "verts": tris, "tris": tris, "loose_parts": 1, "biggest_parts": []}


BEFORE = scene([obj("island", 1000, (0, 0, 0)), obj("tower", 500, (2, 0, 0)), obj("cloud", 10, (0, 4, 0))])
AFTER = scene([obj("island", 800, (0, 0, 0)), obj("tower", 500, (2, 0, 0)), obj("cloud", 10, (0, 4, 0)), obj("separate_part", 200, (0, 0, 0))])


class FakeBlender:
    """Probe -> the scene it was told to describe; render -> a png; program -> a saved file (or an error)."""

    def __init__(self, probes):
        self.probes = list(probes)
        self.runs = []

    def __call__(self, script, blend, workdir, *args):
        self.runs.append(script[:30])
        workdir.mkdir(parents=True, exist_ok=True)
        if "cells_6x6x6" in script:
            from pathlib import Path
            Path(args[0]).write_text("[]", encoding="utf-8")
            return 0, ""
        if script.lstrip().startswith("import bpy, bmesh"):
            from pathlib import Path
            Path(args[0]).write_text(json.dumps(self.probes.pop(0)), encoding="utf-8")
            return 0, ""
        if "render.render" in script:
            from pathlib import Path
            Path(args[0]).write_bytes(b"\x89PNG" + b"0" * 3000)
            return 0, ""
        if "LAB_ERROR" in script and "BOOM" in script:
            return 3, "Traceback ... BOOM\nLAB_ERROR"
        from pathlib import Path
        Path(args[0]).write_bytes(b"blend")
        return 0, "made a part\nLAB_SAVED"


def test_static_check_keeps_programs_inside_blender():
    assert M.static_check("import bpy\nimport math\nbpy.ops.object.select_all(action='DESELECT')") is None
    assert "import not allowed" in M.static_check("import os\nos.remove('x')")
    assert "import not allowed" in M.static_check("from subprocess import run")
    assert "call not allowed" in M.static_check("exec('1')")
    assert "call not allowed" in M.static_check("open('x').read()")
    assert "attribute not allowed" in M.static_check("import bpy\nbpy.ops.wm.save_as_mainfile(filepath='a')")
    assert "syntax error" in M.static_check("def (")


def test_invariants_reject_a_restructuring_that_loses_geometry():
    ok = M.invariants(BEFORE, AFTER)
    assert ok["ok"] and ok["triangles_after"] == 1510
    lost = M.invariants(BEFORE, scene([obj("island", 100)]))
    assert not lost["nothing_lost"] and not lost["ok"]


def test_journal_keeps_adopted_and_refuted_and_revoke_cancels(tmp_path):
    M.record(tmp_path, {"event": "trial", "id": "m1", "status": "adopted", "rule": "isolate a merged part so it can be replaced", "domain": "3d scene island", "evidence_summary": "x"})
    M.record(tmp_path, {"event": "trial", "id": "m2", "status": "refuted", "rule": "cut parts by connected components", "domain": "3d scene island"})
    M.record(tmp_path, {"event": "trial", "id": "m3", "status": "rejected", "rule": "never shown", "domain": "other"})
    text = M.brief(tmp_path, "build a 3d scene with an island")
    assert "METHOD THAT WORKED" in text and "METHOD REFUTED" in text and "never shown" not in text
    M.revoke(tmp_path, "m1", "worse on the next product")
    assert "METHOD THAT WORKED" not in M.brief(tmp_path, "3d scene island")
    assert {m["id"]: m["status"] for m in M.methods(tmp_path)} == {"m1": "revoked", "m2": "refuted", "m3": "rejected"}
    assert M.brief(tmp_path / "nothing", "x") == ""


def make_dossier(tmp_path):
    blend = tmp_path / "baseline.blend"
    blend.write_bytes(b"blend")
    return {"blend": str(blend), "structure": BEFORE, "intent": {"success_criteria": ["readable silhouettes"]}, "entities": [], "notes": {}, "trace": [], "images": []}


HYP = {"dimension": "decomposition", "claim": "a part is merged in another part", "evidence": "probe"}
EXP = {"hypothesis": 0, "change": "separate it", "prediction": "one more object", "observable": "object count", "rule": "isolate merged parts"}


def test_parse_step_reads_thought_program_and_status():
    ok = M.parse_step("THOUGHT: look first\n```python\nimport bpy\nprint(1)\n```\nSTATUS: continue")
    assert ok == {"thought": "look first", "script": "import bpy\nprint(1)", "done": False}
    assert M.parse_step("THOUGHT: x\n```\nimport bpy\n```\nSTATUS: done")["done"] is True
    assert M.parse_step("no code here") is None


def test_run_experiment_inspects_then_changes_and_keeps_every_step(tmp_path):
    answers = iter([
        {"thought": "look first", "script": "import bpy\nprint(len(bpy.data.objects))", "done": False},
        {"thought": "bad program", "script": "import os", "done": False},
        {"thought": "now change", "script": "import bpy\nprint('x')", "done": True},
    ])
    lab = M.Lab(tmp_path, ask=lambda role, prompt, schema, images: next(answers), blender=FakeBlender([AFTER]))
    trial = M.run_experiment(lab, make_dossier(tmp_path), EXP, HYP, tmp_path / "t", max_steps=5)
    assert [s["status"] for s in trial["steps"]] == ["ok", "refused", "ok"]
    assert trial["finished"] and trial["result"].endswith("step3.blend")
    assert (tmp_path / "t" / "step1.py").is_file() and (tmp_path / "t" / "step3.py").is_file()


def test_done_without_any_change_is_not_accepted(tmp_path):
    lab = M.Lab(tmp_path, ask=lambda *a: "THOUGHT: looked\n```python\nimport bpy\n```\nSTATUS: done", blender=FakeBlender([BEFORE, BEFORE]))
    trial = M.run_experiment(lab, make_dossier(tmp_path), EXP, HYP, tmp_path / "t", max_steps=2)
    assert [s["status"] for s in trial["steps"]] == ["no_change", "no_change"] and not trial["finished"]
    assert "Nothing was changed" in trial["steps"][0]["output"]


def test_run_experiment_stops_at_budget_and_reports_no_result_when_nothing_changed(tmp_path):
    lab = M.Lab(tmp_path, ask=lambda *a: {"thought": "t", "script": "import os", "done": False}, blender=FakeBlender([]))
    trial = M.run_experiment(lab, make_dossier(tmp_path), EXP, HYP, tmp_path / "t", max_steps=2)
    assert len(trial["steps"]) == 2 and trial["result"] is None and not trial["finished"]


def lab_for_measure(tmp_path, probes, text_answer, pair_answers):
    pairs = iter(pair_answers)

    def ask(role, prompt, schema, images):
        if role == "vision":
            return next(pairs)
        return text_answer

    return M.Lab(tmp_path, ask=ask, blender=FakeBlender(probes))


@pytest.mark.parametrize("prediction_met,pairs,verdict", [
    (True, [{"better": "B", "reason": "r"}, {"better": "A", "reason": "r"}], "adopted"),   # after wins in both orders
    (True, [{"better": "same", "reason": "r"}, {"better": "same", "reason": "r"}], "adopted"),  # a split proved by moved geometry may look the same
    (True, [{"better": "A", "reason": "r"}, {"better": "A", "reason": "r"}], "rejected"),  # A first, then A again = order bias, no consensus
    (False, [{"better": "same", "reason": "r"}, {"better": "same", "reason": "r"}], "refuted"),
])
def test_measure_adopts_only_what_is_proved(tmp_path, prediction_met, pairs, verdict):
    d = make_dossier(tmp_path)
    after = tmp_path / "after.blend"
    after.write_bytes(b"blend")
    lab = lab_for_measure(tmp_path, [AFTER], {"prediction_met": prediction_met, "explanation": "island 1000 -> 800, new object 200"}, pairs)
    res = M.measure(lab, d, HYP, EXP, {"result": str(after)}, tmp_path / "m")
    assert res["verdict"] == verdict
    assert res["improved"] == (verdict == "adopted")


def test_a_copy_is_not_a_split(tmp_path):
    d = make_dossier(tmp_path)
    after = tmp_path / "after.blend"
    after.write_bytes(b"blend")
    copy = scene(BEFORE["objects"] + [obj("island_copy", 20)])
    lab = lab_for_measure(tmp_path, [copy], {"prediction_met": True, "explanation": "a new object"}, [{"better": "same", "reason": ""}] * 2)
    res = M.measure(lab, d, HYP, EXP, {"result": str(after)}, tmp_path / "m")
    assert res["verdict"] == "refuted" and not res["improved"] and not res["changes"]["geometry_moved"]


def test_a_method_that_is_not_a_split_must_show_a_better_picture(tmp_path):
    d = make_dossier(tmp_path)
    after = tmp_path / "after.blend"
    after.write_bytes(b"blend")
    hyp = {**HYP, "dimension": "generation"}
    same = lab_for_measure(tmp_path, [AFTER], {"prediction_met": True, "explanation": "e"}, [{"better": "same", "reason": ""}] * 2)
    assert M.measure(same, d, hyp, EXP, {"result": str(after)}, tmp_path / "m")["improved"] is False
    better = lab_for_measure(tmp_path, [AFTER], {"prediction_met": True, "explanation": "e"}, [{"better": "B", "reason": ""}, {"better": "A", "reason": ""}])
    assert M.measure(better, d, hyp, EXP, {"result": str(after)}, tmp_path / "m")["improved"] is True


def test_measure_rejects_a_trial_that_lost_geometry_even_if_the_model_is_happy(tmp_path):
    d = make_dossier(tmp_path)
    after = tmp_path / "after.blend"
    after.write_bytes(b"blend")
    lab = lab_for_measure(tmp_path, [scene([obj("island", 100)])], {"prediction_met": True, "explanation": "e"}, [{"better": "same", "reason": ""}] * 2)
    res = M.measure(lab, d, HYP, EXP, {"result": str(after)}, tmp_path / "m")
    assert res["verdict"] == "rejected" and not res["invariants"]["ok"]


def test_reflect_end_to_end_writes_journal_report_and_replayable_program(tmp_path):
    store = Store(":memory:")
    arts = ArtifactStore(store, tmp_path / "artifacts")
    t = Ticket(id="tkt_demo000001", title="Diorama", goal="a floating island with a tower")
    store.put(t)
    arts.put_bytes("scene/Demo.blend", b"blend", ticket_id=t.id)
    arts.put_bytes("renders/hero.png", b"\x89PNG" + b"0" * 3000, ticket_id=t.id)
    diag = {
        "findings": [{"observation": "the island holds more than rock", "evidence": "probe"}],
        "hypotheses": [HYP],
        "experiments": [EXP],
    }

    def ask(role, prompt, schema, images):
        if role == "code":
            return "THOUGHT: do it\n```python\nimport bpy\nprint('split')\n```\nSTATUS: done"
        if schema is None:
            return "an island with a tower"
        if schema is M.DIAGNOSIS_SCHEMA:
            return diag
        if schema is M.VERDICT_SCHEMA:
            return {"prediction_met": True, "explanation": "island 1000 -> 800; separate_part 200"}
        return {"better": "same", "reason": "equal"}

    lab = M.Lab(tmp_path / "home", ask=ask, blender=FakeBlender([BEFORE, AFTER, AFTER]))
    (tmp_path / "home").mkdir()
    report = M.reflect(store, arts, t.id, lab, out_dir=tmp_path / "out")
    row = report["trials"][0]
    assert row["measure"]["verdict"] == "adopted"
    [m] = M.methods(tmp_path / "home")
    assert m["status"] == "adopted" and m["rule"] == "isolate merged parts" and m["dimension"] == "decomposition"
    assert (tmp_path / "home" / M.LAB_DIR / "methods" / m["id"] / "program.py").read_text().startswith("import bpy")
    assert (tmp_path / "out" / "report.json").is_file()
    assert "isolate merged parts" in M.brief(tmp_path / "home", "diorama island")
