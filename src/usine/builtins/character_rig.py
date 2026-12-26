"""character.rig: put a Mixamo-named skeleton and skin weights on a painted figurine (Blender, headless).

Taken back from Creation Studio (26/12): the skeleton is found on the figurine itself (chin, wrists, elbows, knees,
groin read from the silhouette), the bones carry Mixamo names so any Mixamo animation applies as is, and the skin is
weighted automatically (with a remeshed copy when Blender fails on a model in several pieces). Seven test poses are
rendered and measured when the animation library is present. The measures are reported, never used to refuse the file.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from ..blender_skills import find_blender
from . import audio_analysis as AA

TOOL = Path(__file__).with_name("character_tool")
MIXAMO_DEFAULT = r"<WORKDIR>\creation-studio\projets\mixamo"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _mixamo() -> str:
    d = os.environ.get("USINE_MIXAMO_DIR") or MIXAMO_DEFAULT
    return d if Path(d).is_dir() else ""


def rig(ctx: RunContext) -> Result:
    blender = find_blender()
    if not blender:
        raise AdapterError("character.rig: Blender was not found")
    src = AA._path(ctx, ctx.params.get("file") or ctx.inputs.get("file"), "character.rig")
    name = "".join(c for c in str(ctx.params.get("name") or ctx.inputs.get("name") or "perso") if c.isalnum() or c in "-_") or "perso"
    out = ctx.workdir / "rig"
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "FIGURINE_GLB": str(src), "OUT_DIR": str(out), "MIXAMO_DIR": _mixamo(), "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run([blender, "-b", "--factory-startup", "-P", str(TOOL / "rig_perso.py"), "--", name], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=1500, env=env, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise AdapterError(f"character.rig: Blender could not run: {e}") from e
    blend = out / f"{name}_rigge.blend"
    if r.returncode != 0 or not blend.is_file():
        tail = "\n".join(x for x in (r.stdout or "").splitlines() if "[squelette]" in x or "ERREUR" in x)[-400:] or (r.stderr or "")[-400:]
        raise AdapterError(f"character.rig: no rigged file ({r.returncode}): {tail}")
    mes: dict[str, Any] = {}
    mf = out / "squelette" / "mesures.json"
    if mf.is_file():
        mes = json.loads(mf.read_text(encoding="utf-8"))
    files = [ctx.save_file(blend.name, blend, kind="file", mime="application/x-blender").id]
    for extra in (out / "squelette" / "reperes.png", *sorted((out / "squelette").glob("test_*_0.png"))[:4]):
        if extra.is_file():
            files.append(ctx.save_file(extra.name, extra, kind="image", mime="image/png").id)
    return Result(outputs={"files": files, "measures": mes, "skeleton": "mixamo-named", "ok": True},
                  log=f"character.rig: {name}, {len(files)} files, score {mes.get('score_mesure', 'n/a')}, uncovered vertices {mes.get('sans_os_pct', 'n/a')} %")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    b = find_blender()
    return (True, f"Blender: {b}; animations: {_mixamo() or 'absent (no test poses)'}") if b else (False, "Blender was not found")
