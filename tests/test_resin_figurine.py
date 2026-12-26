import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from usine.builtins import resin_figurine

ROOT = Path(__file__).resolve().parent.parent
PY = Path(resin_figurine._py())


def test_manifest_declares_monochrome_contract():
    d = tomllib.loads((ROOT / "src/usine/components/builtin.media-3d-resin-figurine.toml").read_text(encoding="utf-8"))
    cap = d["capabilities"][0]
    assert cap["name"] == "media.3d.resin_figurine"
    assert "MONOCHROME" in cap["description"] and d["requirements"]["gpu_vram_mb"] == 0


@pytest.mark.skipif(not PY.is_file(), reason="mesh venv not installed")
def test_prepare_makes_a_watertight_assembly_from_a_leaky_mesh(tmp_path):
    src = tmp_path / "leaky.glb"
    code = ("import trimesh,numpy as np;m=trimesh.creation.capsule(height=3,radius=1);"
            f"m.update_faces(np.arange(len(m.faces))%7!=0);m.export(r'{src}')")
    subprocess.run([str(PY), "-I", "-c", code], check=True)
    out = tmp_path / "out"
    r = subprocess.run([str(PY), "-I", str(resin_figurine.SCRIPT), str(src), str(out), "--up", "z", "--height-mm", "100"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    rep = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert rep["verdict"]["printable_by_mesh_checks"] is True
    assert rep["raw_measure"]["watertight"] is False  # the defect was really there and really measured
    assert {"personnage.stl", "socle.stl", "assemblage.3mf", "figurine_assemblee.stl"} <= set(rep["files"])
