"""audio.analyze and audio.compare: tempo, key, spectrum, energy curve, silences of a sound file, and what changed between two files.

Taken back from the old audio project (26/12): the measuring programs live in ``audio_tool/`` (numpy only, plus ffmpeg
for mp3/flac/ogg/m4a) and run in a separate interpreter that has numpy, because the platform's own environment has none.
They only MEASURE: tempo and key come with a reliability, and a value that cannot be measured is null with a reason.
audio.inspect (builtins/audio.py) stays the cheap check that refuses a broken file; these two say what the sound is.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact

TOOL = Path(__file__).parent / "audio_tool"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CANDIDATES = (r"<COMFYUI_DIR>\venv\Scripts\python.exe", r"<WORKDIR>\usine-audio\venv\Scripts\python.exe")


def _python() -> Path:
    for c in (os.environ.get("USINE_AUDIO_PYTHON"), *CANDIDATES):
        if c and Path(c).is_file():
            return Path(c)
    raise AdapterError("audio.analyze: no Python with numpy found (set USINE_AUDIO_PYTHON)")


def _launcher(py: Path | None = None) -> tuple[list[str], dict[str, str]]:
    """The base interpreter reading the venv's packages through PYTHONPATH (a venv python.exe is refused under .home/runs, WinError 5)."""
    py = py or _python()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    root = py.parent.parent
    try:
        kv = {k.strip(): v for k, v in (x.split("=", 1) for x in (root / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace").splitlines() if "=" in x)}
        basedir = Path(kv["home"].strip())
        base = next(basedir / n for n in ("python.exe", "python") if (basedir / n).is_file())
        site = next(c for c in (root / "Lib" / "site-packages", *root.glob("lib/python*/site-packages")) if c.is_dir())
    except (OSError, StopIteration, KeyError):
        return [str(py)], env
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(site), env.get("PYTHONPATH", "")) if x)
    return [str(base)], env


def _path(ctx: RunContext, raw: Any, what: str) -> Path:
    if isinstance(raw, str) and raw.startswith("art_"):
        art = ctx.artifacts.store.get(Artifact, raw)
        p = ctx.artifacts.path(art) if art else None
    elif isinstance(raw, str) and Path(raw).is_file():
        p = Path(raw)
    else:
        p = None
    if p is None:
        raise AdapterError(f"{what}: the input must be an audio artifact id or a file path")
    return p


def run_tool(script: str, files: list[Path], timeout: int = 600) -> dict[str, Any]:
    """Run one measuring program and return its JSON (the program prints it on stdout)."""
    cmd, env = _launcher()
    try:
        r = subprocess.run([*cmd, str(TOOL / script), *map(str, files)], cwd=str(TOOL), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=env, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise AdapterError(f"audio: the measuring program could not run: {e}") from e
    try:
        return json.loads(r.stdout)
    except ValueError as e:
        raise AdapterError(f"audio: the measuring program gave no JSON ({(r.stderr or r.stdout)[-300:]})") from e


def _result(ctx: RunContext, what: str, data: dict[str, Any], name: str) -> Result:
    if data.get("erreur"):
        e = data["erreur"]
        raise AdapterError(f"{what}: {e.get('code')}: {str(e.get('detail'))[:300]}")
    out = ctx.workdir / name
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    art = ctx.save_file(name, out, kind="file", mime="application/json")
    return Result(outputs={"files": [art.id], "ok": bool(data.get("ok", True)), "result": data}, log=f"{what}: " + "; ".join(data.get("resume") or data.get("constats") or ["done"]))


def analyze(ctx: RunContext) -> Result:
    raw = ctx.params.get("file") or ctx.inputs.get("file")
    return _result(ctx, "audio.analyze", run_tool("analyse_fichier.py", [_path(ctx, raw, "audio.analyze")]), "audio_analysis.json")


def compare(ctx: RunContext) -> Result:
    a = ctx.params.get("a") or ctx.inputs.get("a")
    b = ctx.params.get("b") or ctx.inputs.get("b")
    return _result(ctx, "audio.compare", run_tool("comparer_fichiers.py", [_path(ctx, a, "audio.compare"), _path(ctx, b, "audio.compare")]), "audio_comparison.json")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    try:
        return True, f"numpy interpreter: {_python()}"
    except AdapterError as e:
        return False, str(e)
