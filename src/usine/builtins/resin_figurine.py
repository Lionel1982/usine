"""media.3d.resin_figurine: the finishing half of the resin-figurine skill (a generated mesh -> printable parts + validation report).

Reuse before developing (the owner, 24/12): generation stays with the existing engines run by ComfyUI through the factory queue
(TRELLIS.2 first, Direct3D / TripoSG when installed); this step only ORCHESTRATES existing libraries (trimesh, manifold3d,
scipy, scikit-image) in an isolated venv (RESIN_MESH_PYTHON, default <ENGINES_DIR>\\venv-mesh) through mesh_tools/resin_prep.py.
It never touches the GPU, ComfyUI or Ollama.

Contract for the judge: a resin figurine is MONOCHROME. Missing colour, texture or UV map is NOT a reason to refuse it
(outputs.colour_expected = false); what is judged is the sculpture (whole figure, a pose, readable volumes) and printability
measured on the real mesh (watertight, normals, thickness, base), never a 2D render alone.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from .render3d import _glb_resolution

DEFAULT_PY = r"<ENGINES_DIR>\venv-mesh\Scripts\python.exe"
SCRIPT = Path(__file__).resolve().parent.parent / "mesh_tools" / "resin_prep.py"
MIME = {".stl": "model/stl", ".3mf": "model/3mf", ".glb": "model/gltf-binary", ".json": "application/json"}


def _py() -> str:
    return os.environ.get("RESIN_MESH_PYTHON", DEFAULT_PY)


def prepare(ctx: RunContext) -> Result:
    src, art = _glb_resolution(ctx, ctx.inputs.get("glb") if ctx.inputs.get("glb") is not None else ctx.params.get("glb"))
    py = _py()
    if not Path(py).is_file():
        raise AdapterError(f"media.3d.resin_figurine: mesh venv not found ({py}); set RESIN_MESH_PYTHON")
    out = ctx.workdir / "resin"
    p = ctx.params
    cmd = [py, "-I", str(SCRIPT), str(src), str(out), "--height-mm", str(p.get("height_mm", 200)), "--base-mm", str(p.get("base_mm", 5)),
           "--base-diameter-mm", str(p.get("base_diameter_mm", 70)), "--up", str(p.get("up", "y"))]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1500)
    except (OSError, subprocess.SubprocessError) as e:
        raise AdapterError(f"media.3d.resin_figurine: preparation could not run: {e}") from e
    rep_path = out / "report.json"
    if r.returncode != 0 or not rep_path.is_file():
        raise AdapterError("media.3d.resin_figurine: preparation failed: " + ((r.stderr or r.stdout) or "")[-400:])
    rep: dict[str, Any] = json.loads(rep_path.read_text(encoding="utf-8"))
    ids = [ctx.save_file(f"resin/{f.name}", f, kind="file", mime=MIME.get(f.suffix, "application/octet-stream")).id for f in sorted(out.iterdir())]
    v = rep.get("verdict", {})
    return Result(outputs={"files": ids, "printable_by_mesh_checks": bool(v.get("printable_by_mesh_checks")), "colour_expected": False,
                           "thin_wall_share": v.get("thin_wall_share"), "repair_ops": rep.get("repair_ops"), "report": rep},
                  log=f"media.3d.resin_figurine: {len(ids)} files; printable by mesh checks={v.get('printable_by_mesh_checks')}; not validated: physical print, slicer")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    return (True, "mesh venv") if Path(_py()).is_file() else (False, f"mesh venv missing ({_py()})")
