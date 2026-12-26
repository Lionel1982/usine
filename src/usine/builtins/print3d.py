"""3d.print.*: preparation a l'impression 3D (controle, reparation, export STL/3MF, OpenSCAD parametrique).

Adapter only (the owner 24/12: reuse before developing). The work is done by <WORKDIR>, an
ISOLATED project with its own venv (trimesh, manifold3d, pymeshfix, scikit-image, portable OpenSCAD), so none of
the dependencies touch usine-platform, ComfyUI or Ollama. The checks are measured on the written files, never on
what the generator claims. Licences are information (docs), never a filter in this code.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext

MESH_SUFFIXES = (".glb", ".gltf", ".stl", ".obj", ".3mf", ".ply", ".off")


def home() -> Path:
    return Path(os.environ.get("USINE_PRINT3D_HOME") or r"<WORKDIR>")


def _python() -> Path:
    for rel in (r".venv\Scripts\python.exe", ".venv/bin/python"):
        if (home() / rel).is_file():
            return home() / rel
    raise AdapterError(f"3d.print: isolated environment not found in {home()} (USINE_PRINT3D_HOME)")


def _launcher() -> tuple[list[str], dict[str, str]]:
    """Command and environment that run the isolated tool.

    The venv's own python.exe is refused by Windows (WinError 5) when it creates folders under .home/runs (25/12:
    that folder carries a deny rule that only the base interpreter and the platform's one pass). The venv is only a
    folder of packages: the base interpreter it was built from reads it through PYTHONPATH, so dependencies stay
    isolated and nothing is installed in the platform. Falls back to the venv python when the base is unknown.
    """
    py = _python()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    root = py.parent.parent
    try:
        kv = {k.strip(): v for k, v in (x.split("=", 1) for x in (root / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines() if "=" in x)}
        basedir = Path(kv["home"].strip())
        base = next(basedir / n for n in ("python.exe", "python") if (basedir / n).is_file())
        site = next(c for c in (root / "Lib" / "site-packages", *root.glob("lib/python*/site-packages")) if c.is_dir())
    except (OSError, StopIteration, KeyError):
        return [str(py)], env
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(home()), str(site), env.get("PYTHONPATH", "")) if x)
    return [str(base)], env


def _run(args: list[str], timeout: int) -> tuple[int, str]:
    cmd, env = _launcher()
    try:
        r = subprocess.run([*cmd, "-m", "impression3d", *args], cwd=str(home()), capture_output=True, text=True,
                           timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        raise AdapterError(f"3d.print: the isolated tool could not run: {e}") from e
    lines = (r.stdout or "").strip().splitlines()
    return r.returncode, lines[-1] if lines else (r.stderr or "")[-600:]


def _flatten(value: Any) -> list[str]:
    """Every string a task input carries, however nested (a result of an earlier task arrives as a dict or a list)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _flatten(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _flatten(v)]
    return []


def _mesh_input(ctx: RunContext) -> tuple[Path, Any]:
    # The planner names the mesh in `mesh`, but what really carries an earlier task's file is the other inputs
    # (`upstream`...): a literal file name invented by the model must not hide the real artifact (24/12, support d'étagère).
    first = [ctx.inputs.get("mesh"), ctx.inputs.get("glb"), ctx.params.get("mesh")]
    rest = [v for k, v in {**ctx.inputs}.items() if k not in ("mesh", "glb")]
    values = [s for raw in [*first, *rest] for s in _flatten(raw)]
    best: tuple[Path, Any] | None = None
    for v in values:
        if not v:
            continue
        v = str(v)
        art, path = None, None
        if v.startswith("art_"):
            from ..contracts import Artifact
            art = ctx.artifacts.store.get(Artifact, v)
            path = ctx.artifacts.path(art) if art is not None else None
        elif Path(v).is_file():
            path = Path(v)
        if path is not None and path.suffix.lower() in MESH_SUFFIXES:
            best = (path, art)
    if best is None:
        raise AdapterError("3d.print: inputs.mesh is required (a .glb, .stl, .obj, .3mf or .ply artifact or path)")
    return best


def _ask(ctx: RunContext, key: str) -> Any:
    """A value the planner may have put in params or in inputs: both are read, the model does not know which one counts.

    25/12: some plans wrote the literal key "params.template"/"params.values" (and params.scad) in the params dict;
    the SCAD step then claimed the template was missing although the plan carried it. Read the prefixed spelling too.
    """
    for bag in (ctx.params, ctx.inputs):
        for name in (key, f"params.{key}"):
            v = bag.get(name)
            if v not in (None, "", {}, []):
                return v
    return None


def _expect_args(ctx: RunContext) -> list[str]:
    """Requested dimensions (mm, any order): the exported file is measured against them, whatever the generator claims."""
    ext = _ask(ctx, "expect_extents_mm") or _ask(ctx, "extents_mm")
    if isinstance(ext, (list, tuple)) and len(ext) == 3:
        return ["--expect-extents", ",".join(str(float(x)) for x in ext), "--tol", str(_ask(ctx, "tol_mm") or 0.5)]
    return []


def _publish(ctx: RunContext, out: Path, names: list[str]) -> list[str]:
    ids = []
    for n in names:
        f = out / n
        if f.is_file():
            ids.append(ctx.save_file(f"result/{n}", f, kind="file").id)
    return ids


def _report(out: Path) -> dict:
    f = out / "rapport.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}


def _summary(rep: dict) -> dict:
    r = rep.get("report", {})
    after = r.get("after", r)
    return {"printable": bool(after.get("printable")), "failed": after.get("failed", []), "warnings": after.get("warnings", []),
            "height_mm": after.get("height_mm"), "extents_mm": after.get("extents_mm"),
            "method": (r.get("repair") or {}).get("method")}


def prepare(ctx: RunContext) -> Result:
    src, _ = _mesh_input(ctx)
    out = ctx.workdir / "print3d"
    out.mkdir(parents=True, exist_ok=True)
    args = ["prepare", str(src), "--out", str(out), "--min-wall", str(ctx.params.get("min_wall_mm", 0.8))]
    if ctx.params.get("height_mm"):
        args += ["--height", str(ctx.params["height_mm"])]
    args += _expect_args(ctx)
    code, last = _run(args, timeout=1500)
    rep = _report(out)
    if not rep:
        raise AdapterError(f"3d.print.prepare failed: {last}")
    s = _summary(rep)
    files = _publish(ctx, out, ["objet.stl", "objet.3mf", "rapport.md", "rapport.json"])
    return Result(outputs={"files": files, **s}, log=f"3d.print.prepare: printable={s['printable']} failed={s['failed']} method={s['method']}")


def verify(ctx: RunContext) -> Result:
    src, _ = _mesh_input(ctx)
    out = ctx.workdir / "print3d"
    out.mkdir(parents=True, exist_ok=True)
    args = ["check", str(src), "--out", str(out), "--min-wall", str(ctx.params.get("min_wall_mm", 0.8))]
    if ctx.params.get("height_mm"):
        args += ["--height", str(ctx.params["height_mm"])]
    args += _expect_args(ctx)
    _, last = _run(args, timeout=600)
    rep = _report(out)
    if not rep:
        raise AdapterError(f"3d.print.check failed: {last}")
    s = _summary(rep)
    return Result(outputs={"files": _publish(ctx, out, ["rapport.md", "rapport.json"]), **s}, log=f"3d.print.check: printable={s['printable']} failed={s['failed']}")


def scad(ctx: RunContext) -> Result:
    # 25/12: OpenSCAD cannot write under .home/runs (nor %TEMP% on this Windows account): only the tool's own sorties
    # directory is writable for it. Run there, publish from there, then copy the report back into the run folder.
    trace = ctx.workdir / "scad"
    trace.mkdir(parents=True, exist_ok=True)
    sorties = home() / "sorties"
    sorties.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="usine_scad_", dir=str(sorties)))
    args = ["scad", "--out", str(out), "--min-wall", str(ctx.params.get("min_wall_mm", 0.8))]
    tpl, source = _ask(ctx, "template"), _ask(ctx, "scad")
    if tpl:
        args += ["--template", str(tpl)]
    elif source:
        f = ctx.workdir / "input.scad"
        f.write_text(str(source), encoding="utf-8")
        args.append(str(f))
    else:
        raise AdapterError("3d.parametric.scad: params.template (equerre, boitier) or params.scad (OpenSCAD source) is required")
    for k, v in (_ask(ctx, "values") or {}).items():
        args += ["--param", f"{k}={json.dumps(v)}"]
    args += _expect_args(ctx)
    _, last = _run(args, timeout=900)
    rep = _report(out)
    if not rep:
        raise AdapterError(f"3d.parametric.scad failed: {last}")
    s = _summary(rep)
    files = _publish(ctx, out, ["objet.stl", "objet.3mf", "objet.scad", "rapport.md", "rapport.json"])
    for f in out.iterdir():
        if f.is_file():
            shutil.copy2(f, trace / f.name)
    shutil.rmtree(out, ignore_errors=True)
    return Result(outputs={"files": files, **s},
                  log=f"3d.parametric.scad: printable={s['printable']} extents={s['extents_mm']}")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    try:
        _python()
    except AdapterError as e:
        return False, str(e)
    return True, f"impression3d @ {home()}"


