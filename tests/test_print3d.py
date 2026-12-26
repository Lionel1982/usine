"""24/12 (the owner): 3D print preparation skills (adapter over the isolated impression3d project). Real mesh, real files."""

import json
import shutil
import subprocess
import types
import uuid
from pathlib import Path

import pytest

from usine.builtins import print3d as P

pytestmark = pytest.mark.skipif(not P.check(None, None)[0], reason="isolated impression3d environment not installed")

_MAKE = """
import sys, numpy as np, trimesh
m = trimesh.creation.icosphere(subdivisions=3, radius=20)
trimesh.Trimesh(m.vertices, np.delete(m.faces, [5, 6, 7, 120], axis=0), process=False).export(sys.argv[1])
"""


@pytest.fixture
def tmp_path():
    # inside the isolated project's own folder: the system temp folder is not always writable by the tool's interpreter
    p = P.home() / "sorties" / f"test_{uuid.uuid4().hex[:8]}"
    p.mkdir(parents=True)
    yield p
    shutil.rmtree(p, ignore_errors=True)


class _Ctx:
    def __init__(self, workdir, inputs=None, params=None):
        self.workdir = workdir
        self.inputs, self.params = inputs or {}, params or {}
        self.saved = []

    def save_file(self, name, path, **kw):
        self.saved.append((name, Path(path).name))
        return types.SimpleNamespace(id=f"art_{len(self.saved)}")


def _broken_stl(tmp_path):
    p = tmp_path / "broken.stl"
    subprocess.run([str(P._python()), "-c", _MAKE, str(p)], check=True)
    return p


def test_prepare_repairs_and_proves_the_exported_files(tmp_path):
    ctx = _Ctx(tmp_path, {"mesh": str(_broken_stl(tmp_path))}, {"height_mm": 40})
    r = P.prepare(ctx)
    assert r.outputs["printable"] is True and r.outputs["method"]
    assert {n for _, n in ctx.saved} >= {"objet.stl", "objet.3mf", "rapport.md"}
    rep = json.loads((tmp_path / "print3d" / "rapport.json").read_text(encoding="utf-8"))
    assert rep["exports"][0]["watertight"] is True  # the written STL, re-read


def test_check_flags_a_broken_mesh_without_touching_it(tmp_path):
    src = _broken_stl(tmp_path)
    before = src.read_bytes()
    r = P.verify(_Ctx(tmp_path, {"mesh": str(src)}))
    assert r.outputs["printable"] is False and "etanche" in r.outputs["failed"]
    assert src.read_bytes() == before


def test_scad_template_gives_exact_dimensions_and_modification_reuses_the_script(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = P.scad(_Ctx(tmp_path / "a", params={"template": "boitier", "values": {"piece": "cuve"}}))
    b = P.scad(_Ctx(tmp_path / "b", params={"template": "boitier", "values": {"piece": "cuve", "long": 80}}))
    assert a.outputs["extents_mm"] == [60.0, 40.0, 25.0] and b.outputs["extents_mm"][0] == 80.0
    assert a.outputs["printable"] and b.outputs["printable"]


def test_mesh_is_found_in_what_an_earlier_task_returned_not_in_an_invented_file_name(tmp_path):
    # 24/12: the planner wrote inputs.mesh = "support_3d.glb" (nothing of the kind exists) and the real file arrived in `upstream`
    real = _broken_stl(tmp_path)
    ctx = _Ctx(tmp_path, {"mesh": "support_3d.glb", "upstream": {"files": [str(real)], "printable": False}})
    path, _ = P._mesh_input(ctx)
    assert path == real



def test_planner_prefixed_params_template_is_read_too():
    """25/12: the shelf bracket plan carried params.template=equerre / params.values=...; the SCAD step must see them."""
    c = types.SimpleNamespace(params={"params.template": "equerre", "params.values": {"largeur": 40}, "params.scad": ""}, inputs={})
    assert P._ask(c, "template") == "equerre"
    assert P._ask(c, "values") == {"largeur": 40}
    assert P._ask(c, "scad") is None


def test_scad_creates_its_work_and_output_directory(tmp_path):
    """25/12 (echec sur l'equerre): run workdir had no 'scad' subdir and OpenSCAD could not export objet.stl."""
    wd = tmp_path / "not_yet" / "work"
    vals = {"largeur": 40, "branche_a": 60, "branche_b": 50, "epaisseur": 4, "trou_d": 5, "trous_par_branche": 2}
    r = P.scad(_Ctx(wd, params={"template": "equerre", "values": vals}))
    assert r.outputs["printable"] is True and (wd / "scad" / "rapport.json").is_file()

def test_requested_dimensions_are_measured_on_the_file_whatever_the_generator_says(tmp_path):
    (tmp_path / "ok").mkdir()
    (tmp_path / "ko").mkdir()
    vals = {"largeur": 40, "branche_a": 60, "branche_b": 50, "epaisseur": 4, "trou_d": 5, "trous_par_branche": 2}
    ok = P.scad(_Ctx(tmp_path / "ok", params={"template": "equerre", "values": vals, "expect_extents_mm": [60, 50, 40]}))
    ko = P.scad(_Ctx(tmp_path / "ko", inputs={"template": "equerre", "values": vals}, params={"expect_extents_mm": [60, 50, 30]}))
    assert ok.outputs["printable"] is True
    assert ko.outputs["printable"] is False and "dimensions_demandees" in ko.outputs["failed"]


def test_isolated_tool_runs_with_the_base_interpreter_and_the_venv_packages():
    cmd, env = P._launcher()
    out = subprocess.run([*cmd, "-c", "import trimesh, manifold3d, impression3d; print('ok')"], capture_output=True,
                         text=True, env=env, cwd=str(P.home()))
    assert out.stdout.strip() == "ok", out.stderr[-400:]
    assert str(P.home()) in env["PYTHONPATH"]