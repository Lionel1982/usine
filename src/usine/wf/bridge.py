"""The existing pipeline (media.workflow, ticket by ticket) gets the same two corrections the native engine applies.

26/12: every Hunyuan result of the pipeline was refused -- 18 of 18 "plain grey mesh" -- and the others carried a board behind the
figure: the pictures it sends keep their own grey background (the "squared" picture is completed with the background colour, the
opposite of what a matted-subject generator wants) and the model it gets back has geometry only. So, for a geometry-only generator:

  prepare_for_generator   the picture goes in matted, centred, on white (image.prepare)
  colour_the_result       the geometry comes out coloured by projecting that same picture (mesh.texture_project), the grey file kept aside
  inspect                 the stage report of the result (board, pieces, open surface...) goes into the log and the result outputs

Nothing here changes a graph's nodes. Every call is best-effort: when it cannot run, the pipeline behaves as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import inspect3d as I
from . import ops as O
from . import (
    ops_comfy,  # noqa: F401
    ops_native,  # noqa: F401
)


def geometry_only(graph: dict[str, Any]) -> bool:
    """A 3D graph whose output has no colour: Hunyuan3D shape generators (class names), no texture/paint/bake node."""
    from .ops_comfy import profile

    classes = " ".join(str(n.get("class_type")) for n in graph.values() if isinstance(n, dict))
    p = profile(graph)
    return bool(p["makes_3d"] and not p["textured"] and "Hunyuan3D" in classes)


def prepare_for_generator(src: Path, out_dir: Path) -> Path:
    env = O.Env(workdir=out_dir)
    return Path(O.REGISTRY["image.prepare"].run(env, {"image": src}))


def colour_the_result(glb: Path, front: Path, out_dir: Path, back: Path | None = None) -> tuple[Path, dict[str, Any]]:
    """(coloured glb, inspection). The grey original is kept next to it as <name>_shape.glb; when the file already has colour it is
    returned untouched."""
    from .. import modeler

    rep = I.inspect_model(glb, front)
    rep["defects"] = I.diagnose(rep)
    rep["quality"] = I.quality(rep["defects"])
    facts = modeler.glb_facts(glb)
    if facts.get("base_colour_texture") or facts.get("vertex_colours"):
        return glb, rep
    env = O.Env(workdir=out_dir)
    args = {"mesh": glb, "image": front}
    if back is not None:
        args["back"] = back
    coloured = Path(O.REGISTRY["mesh.texture_project"].run(env, args))
    return coloured, rep


def report_json(rep: dict[str, Any]) -> str:
    keep = {k: rep.get(k) for k in ("triangles", "extents", "depth_ratio", "plate_cover", "silhouette_iou", "pieces", "open_edge_ratio", "defects", "quality")}
    return json.dumps(keep, ensure_ascii=False, indent=1, default=str)
