"""audio.stems: split a song into bass, drums, vocals and the rest with Demucs (local, MIT licence).

Taken back from the old audio project (26/12). Demucs lives in the old project's environment (torch + demucs), run through
its base interpreter like the other annex tools. Measured there: about 1.3 GB of video memory and 4 to 7 s for a short
extract on the card, so the component asks the card for 1.5 GB. Each stem is checked (readable, not silent) before it is kept.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from . import audio_analysis as AA
from . import audio_measure as M

DEMUCS_PYTHON = r"<WORKDIR>\usine-audio\venv\Scripts\python.exe"
MODELS = ("htdemucs", "htdemucs_ft", "mdx_extra")
STEMS = ("vocals", "drums", "bass", "other")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _python() -> Path:
    p = Path(os.environ.get("USINE_DEMUCS_PYTHON") or DEMUCS_PYTHON)
    if not p.is_file():
        raise AdapterError(f"audio.stems: the Demucs environment was not found ({p}); set USINE_DEMUCS_PYTHON")
    return p


def split(src: Path, out_dir: Path, model: str = "htdemucs", device: str = "cuda", timeout: int = 1800) -> dict[str, Path]:
    """Run Demucs on one file and return {stem name: wav path}."""
    if model not in MODELS:
        raise AdapterError("audio.stems: model must be one of " + ", ".join(MODELS))
    cmd, env = AA._launcher(_python())
    args = [*cmd, "-m", "demucs", "-n", model, "-d", device, "--segment", "7", "-o", str(out_dir), str(src)]
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise AdapterError(f"audio.stems: Demucs could not run: {e}") from e
    if r.returncode != 0:
        raise AdapterError(f"audio.stems: Demucs failed ({r.returncode}): {(r.stderr or r.stdout)[-400:]}")
    folder = out_dir / model / src.stem
    found = {n: folder / f"{n}.wav" for n in STEMS if (folder / f"{n}.wav").is_file()}
    if len(found) != len(STEMS):
        raise AdapterError(f"audio.stems: Demucs produced {sorted(found)} instead of {list(STEMS)}")
    return found


def stems(ctx: RunContext) -> Result:
    raw = ctx.params.get("file") or ctx.inputs.get("file")
    src = AA._path(ctx, raw, "audio.stems")
    model = str(ctx.params.get("model") or ctx.inputs.get("model") or "htdemucs")
    device = str(ctx.params.get("device") or os.environ.get("USINE_DEMUCS_DEVICE") or "cuda")
    found = split(src, ctx.workdir / "demucs", model, device)
    ids: dict[str, str] = {}
    measures: dict[str, Any] = {}
    for name, path in found.items():
        m = M.measure(path, ctx.workdir)
        if not m.get("readable"):
            raise AdapterError(f"audio.stems: the {name} stem is not readable")
        measures[name] = {"duration_s": m.get("duration_s"), "rms_dbfs": m.get("rms_dbfs"), "silence_ratio": m.get("silence_ratio")}
        ids[name] = ctx.save_file(f"stem_{name}.wav", path, kind="file", mime="audio/wav").id
    return Result(outputs={"files": list(ids.values()), "stems": ids, "measures": measures, "model": model, "ok": True},
                  log=f"audio.stems: {model} on {device}, " + ", ".join(f"{n} {m['duration_s']} s" for n, m in measures.items()))


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    try:
        return True, f"Demucs environment: {_python()}"
    except AdapterError as e:
        return False, str(e)
