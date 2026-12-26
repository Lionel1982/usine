"""mesh.visual_hull (two silhouettes -> body), bridge helpers, the capability component and the multi-picture composer."""

from __future__ import annotations

from pathlib import Path

from usine.wf import (
    compose,
    mesh_io,
    ops_hull,  # noqa: F401 - registers mesh.visual_hull
    ops_native,  # noqa: F401
)
from usine.wf import inspect3d as I
from usine.wf import ops as O


def view(path: Path, width: int, bg=(255, 255, 255)) -> Path:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (400, 800), bg)
    d = ImageDraw.Draw(im)
    cx = 200
    d.ellipse((cx - width // 2, 60, cx + width // 2, 160), fill=(200, 60, 40))
    d.rectangle((cx - width, 160, cx + width, 520), fill=(40, 90, 200))
    d.rectangle((cx - width // 2, 520, cx - 10, 740), fill=(30, 30, 30))
    d.rectangle((cx + 10, 520, cx + width // 2, 740), fill=(30, 30, 30))
    im.save(path)
    return path


def test_visual_hull_measures_depth_from_the_side_picture(tmp_path):
    front, side = view(tmp_path / "f.png", 120), view(tmp_path / "s.png", 50)
    env = O.Env(workdir=tmp_path / "w")
    glb = O.REGISTRY["mesh.visual_hull"].run(env, {"front": str(front), "side": str(side), "height_cells": 90})
    rep = I.inspect_model(glb, str(front), "solid", str(side))
    assert rep["pieces"] == 1 and rep["open_edge_ratio"] < 0.01
    # the body is wider than deep, as the two pictures say (front 240 wide, side 100 deep)
    w, h, d = rep["extents"]
    assert 0.25 < d / w < 0.6
    assert rep["silhouette_iou"] > 0.8 and rep["side_iou"] > 0.7


def test_composer_does_not_reuse_the_front_picture_as_a_missing_side_view():
    chains = compose.chains("mesh_textured", {"image": "image"}, {"blender": True, "comfy": False}, goal="g")
    assert "mesh.visual_hull" not in {c["method"] for c in chains}
    both = compose.chains("mesh_textured", {"front": "image", "side": "image"}, {"blender": True, "comfy": False}, goal="g")
    assert "mesh.visual_hull" in {c["method"] for c in both}


def test_side_share_counts_the_surface_that_a_front_projection_smears(tmp_path):
    front, side = view(tmp_path / "f.png", 120), view(tmp_path / "s.png", 50)
    glb = O.REGISTRY["mesh.visual_hull"].run(O.Env(workdir=tmp_path / "w"), {"front": str(front), "side": str(side), "height_cells": 60})
    assert 0.1 < I.side_share(glb) < 0.9
    assert mesh_io.read_glb(glb).n_triangles > 100
