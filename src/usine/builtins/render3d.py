"""render.multiview: real multi-angle renders of an EXISTING .glb/.gltf file, with Blender -- not a text-to-image guess.

20/12 (ticket root-cause fix, item 1 of 3 of the same wiring defect): the planner's "Rendu
multi-angles" step used media.image (a pure text -> image generator, builtin.image-comfy) with params like
{"prompt": "3D render of the generated asset from different angles...", "count": 4} and inputs = {} -- no GLB, no
reference picture, nothing: the 4 images it returned had nothing to do with the actual model, only with the prompt
text. ComfyUI's Preview3DAdvanced / Save3DAdvanced nodes (used by the existing 3D-generation workflow,
3d_pixal3d_trellis2_image_to_model) looked like the fix at first (they accept a model_3d input and a camera
viewport_state) but a live round-trip against the running ComfyUI during this session showed they are UI-preview
nodes only: queued headlessly through /prompt they complete with no IMAGE output at all (object_info for
Preview3DAdvanced lists outputs model_3d / model_3d_info / camera_info only) -- the actual pixels are drawn
client-side in the browser's WebGL canvas, never written to a file ComfyUI's API can hand back. There is no
"render.*" capability gap to fill with ComfyUI: the already-working, already-proven GLB renderer in this codebase is
modeler.preview() (Blender, headless, the Studio's own projets/3d/apercu_glb.py), already used by review.py so the
judge's experts can "see" a 3D model. This module gives that renderer its OWN graph node and a REQUIRED, enforced
input (inputs.required = ["glb"], contracts.CapabilitySpec.inputs, checked both by the planner's
_missing_required_params before any run and by the orchestrator's _check_contract at run time): a plan that forgets
to wire the GLB is rejected before a single Blender process starts, instead of silently rendering nothing real.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import modeler
from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact

DEFAULT_ANGLES: tuple[int, ...] = (0, 90, 180, 270)
ANGLE_NAMES: dict[int, str] = {0: "front", 90: "side_right", 180: "back", 270: "side_left"}


def _glb_candidates(raw: Any) -> list[str]:
    """All string values carried by a whole producer output or a selected field."""
    if isinstance(raw, dict):
        raw = raw.get("files") or raw.get("file") or raw.get("glb") or raw.get("images")
    if isinstance(raw, (list, tuple)):
        return [x for x in raw if isinstance(x, str)]
    return [raw] if isinstance(raw, str) else []


def _glb_resolution(ctx: RunContext, raw: Any) -> tuple[Path, Artifact | None]:
    wrong_type: list[str] = []
    found: list[tuple[Artifact, Path]] = []
    plain_files: list[Path] = []
    for value in _glb_candidates(raw):
        path: Path | None = None
        art: Artifact | None = None
        if value.startswith("art_"):
            art = ctx.artifacts.store.get(Artifact, value)
            if art is None:
                continue
            path = ctx.artifacts.path(art)
        elif Path(value).is_file():
            path = Path(value)
        if path is None:
            continue
        if path.suffix.lower() in (".glb", ".gltf"):
            if art is not None:
                found.append((art, path))
            else:
                plain_files.append(path)
            continue
        wrong_type.append(path.name)
    if found:
        art, path = max(found, key=lambda item: (item[0].version, item[0].created_at, item[0].id))
        return path, art
    if plain_files:
        return plain_files[-1], None
    if wrong_type:
        raise AdapterError(f"render.multiview: {wrong_type[0]} is not a .glb/.gltf file, it cannot be rendered as a 3D model")
    raise AdapterError(
        f"render.multiview: inputs.glb must resolve to a real .glb/.gltf artifact produced by an earlier task "
        f'(use {{"from": "<task key>"}} on the task that made it), not {raw!r}'
    )


def _glb_path(ctx: RunContext, raw: Any) -> Path:
    return _glb_resolution(ctx, raw)[0]


def multiview(ctx: RunContext) -> Result:
    glb, glb_artifact = _glb_resolution(ctx, ctx.inputs.get("glb") if ctx.inputs.get("glb") is not None else ctx.params.get("glb"))
    if glb.suffix.lower() not in (".glb", ".gltf"):
        raise AdapterError(f"render.multiview: {glb.name} is not a .glb/.gltf file, it cannot be rendered as a 3D model")
    if not modeler.blender_exe():
        raise AdapterError(
            "render.multiview: Blender was not found (BLENDER env var, or an install under "
            r"C:\Program Files\Blender Foundation); no render can be made without it -- this is a hard failure, "
            "never a silent empty success."
        )
    try:
        angles = [int(a) for a in (ctx.params.get("angles") or DEFAULT_ANGLES)]
    except (TypeError, ValueError) as e:
        raise AdapterError(f"render.multiview: params.angles must be a list of degrees, got {ctx.params.get('angles')!r}") from e
    ids: list[str] = []
    made: list[int] = []
    for a in angles:
        out = ctx.workdir / f"render_{a}.png"
        png = modeler.preview(glb, out, angles=str(a))
        if png is None or not png.is_file():
            continue
        name = ANGLE_NAMES.get(a % 360, f"angle_{a}")
        ids.append(ctx.save_file(f"result/render_{name}.png", png, kind="image", mime="image/png").id)
        made.append(a)
    if not ids:
        raise AdapterError(
            f"render.multiview: Blender produced no image for {glb.name} (angles {angles}); Blender itself may be "
            "missing projets/3d/apercu_glb.py or failed to import the GLB -- this is a hard failure, never a silent "
            "empty success."
        )
    return Result(
        outputs={"images": ids, "count": len(ids), "angles": made, "source_glb": glb.name,
                 "source_glb_artifact": glb_artifact.id if glb_artifact else None,
                 "source_glb_version": glb_artifact.version if glb_artifact else None,
                 "source_glb_kind": glb_artifact.kind if glb_artifact else ""},
        log=f"{len(ids)} render(s) of {glb.name} at {', '.join(str(a) + chr(176) for a in made)}",
    )


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    if not modeler.blender_exe():
        return False, "Blender is not installed, or not found (BLENDER env var / Program Files)"
    return True, "Blender"
