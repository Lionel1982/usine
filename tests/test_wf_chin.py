"""Surfaces turned downward (under the chin) are coloured from the face above them, not with the hair behind."""

from __future__ import annotations

import array

from usine.wf import (
    mesh_io,
    ops_native,  # noqa: F401
)
from usine.wf import ops as O


def head_with_chin() -> mesh_io.Mesh:
    """A flat face wall (z=0.1, facing the front) over x -0.2..0.2, y 0.7..1.0, and a downward shelf under it (the chin) from z=-0.2 to 0.1 at y=0.7."""
    m = mesh_io.Mesh()
    m.pos = array.array("f", [-0.2, 0.7, 0.1, 0.2, 0.7, 0.1, 0.2, 1.0, 0.1, -0.2, 1.0, 0.1,   # face wall 0..3
                              -0.2, 0.7, -0.2, 0.2, 0.7, -0.2,                                  # shelf back edge 4,5
                              -0.2, 0.0, 0.0, 0.2, 0.0, 0.0, 0.0, 0.0, 0.1,
                              -0.2, 0.8, 0.1, 0.2, 0.8, 0.1])                   # a foot-ish anchor so the box is tall 6..8
    m.idx = array.array("I", [0, 1, 10, 0, 10, 9, 9, 10, 2, 9, 2, 3,          # face, normal +z
                              4, 5, 1, 4, 1, 0,          # shelf, normal -y (faces down)
                              6, 7, 8])
    return m


def test_downward_surface_takes_the_colour_of_the_face_above(tmp_path):
    from PIL import Image

    src = tmp_path / "head.glb"
    mesh_io.write_glb(src, head_with_chin())
    pic = tmp_path / "p.png"
    im = Image.new("RGB", (200, 400), (255, 255, 255))
    im.paste((230, 190, 160), (60, 20, 140, 100))  # skin where the face is
    im.paste((20, 20, 120), (60, 100, 140, 400))   # dark below
    im.save(pic)
    out = O.REGISTRY["mesh.texture_project"].run(O.Env(workdir=tmp_path / "w"), {"mesh": str(src), "image": str(pic), "yaw": 0})
    m = mesh_io.read_glb(out)
    assert m.n_triangles == 7
    # the shelf (triangles 2 and 3) sits at y=0.7, i.e. v=0.3 in the picture; lifted, its vertices read the face above (v < 0.3), not the dark area
    for t in range(12, 18):
        v = m.idx[t]
        assert m.uv[2 * v] <= 0.5 and m.uv[2 * v + 1] < 0.3, (m.uv[2 * v], m.uv[2 * v + 1])
