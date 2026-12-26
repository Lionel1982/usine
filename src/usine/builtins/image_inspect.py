"""image.inspect: mechanical checks of a picture (painted checkerboard, sheet instead of one sprite, upscaled, plain background, alpha, size).

No model, no GPU. Observation only: it returns the problems and ok, and decides nothing (usine.imagechecks has the checks)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from .. import imagechecks
from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact


def inspect(ctx: RunContext) -> Result:
    raw = ctx.params.get("file") or ctx.inputs.get("file")
    path: Path | None = None
    if isinstance(raw, str) and raw.startswith("art_"):
        art = ctx.artifacts.store.get(Artifact, raw)
        path = ctx.artifacts.path(art) if art else None
    elif isinstance(raw, str) and Path(raw).is_file():
        path = Path(raw)
    if path is None:
        raise AdapterError("image.inspect: inputs.file must be an image artifact id or a file path")
    kind = str(ctx.params.get("kind") or ctx.inputs.get("kind") or "generic")
    try:
        with Image.open(path) as img:
            img.load()
            res = imagechecks.inspect(img, kind)
    except OSError as e:
        raise AdapterError(f"image.inspect: the file is not a readable image ({e})") from e
    return Result(outputs=res, log="image.inspect: " + ("ok" if res["ok"] else "; ".join(res["problems"])))


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    return True, "built in (Pillow)"
