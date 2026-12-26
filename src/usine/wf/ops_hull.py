"""mesh.visual_hull: a 3D body from the silhouettes of TWO views (front and side) -- native, no model, no GPU.

Every row of the front silhouette gives the width of the subject at that height (one run per limb), every row of the side silhouette
its depth. Each (width run x depth run) pair of a row is filled with an ellipse, so a torso is round and two legs are two columns.
The voxels' outer faces become a welded closed surface, which is then smoothed (Taubin: smooths without shrinking). Unlike mesh.inflate
nothing is invented about the depth: it is measured from the side picture. Its limit is also known: a view-only hull cannot show
what no picture shows (a hollow between the arm and the hip seen only from the front), it fills it.
"""

from __future__ import annotations

import array
from typing import Any

from . import inspect3d as I
from . import mesh_io
from .ops import Env, OpError, op
from .ops_native import _p


def _runs(row: list[int]) -> list[tuple[int, int]]:
    out, start = [], None
    for i, v in enumerate(row + [0]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i - 1))
            start = None
    return out


def _rows(path, height: int) -> tuple[list[list[int]], int]:
    """The silhouette of a picture cut to its box and scaled to `height` rows: ([row of 0/1], width)."""
    from PIL import Image

    mask, _, _ = I.subject_mask(path)
    box = mask.getbbox()
    if not box:
        raise OpError(f"mesh.visual_hull: no subject in {path.name}")
    m = mask.crop(box)
    w = max(3, round(m.size[0] * height / m.size[1]))
    m = m.resize((w, height), Image.BILINEAR)
    px = list(I.pixels(m))
    return [[1 if px[y * w + x] > 127 else 0 for x in range(w)] for y in range(height)], w


def _facing_right(side: list[list[int]]) -> bool:
    """Which way the subject faces in a side silhouette: the feet (bottom rows) stand forward of the body's axis."""
    h = len(side)
    def centre(y0: int, y1: int) -> float:
        xs = [x for y in range(y0, y1) for x, v in enumerate(side[y]) if v]
        return sum(xs) / len(xs) if xs else 0.0
    return centre(int(h * 0.92), h) > centre(int(h * 0.30), int(h * 0.60))


@op("mesh.visual_hull", {"front": "image", "side": "image"}, "mesh_shape",
    doc="Body from a front and a side silhouette (depth measured, not invented). Native.", cost=3.0,
    defaults={"height_cells": 170, "smooth": 8, "facing": "auto"})
def mesh_visual_hull(env: Env, a: dict[str, Any]) -> str:
    H = int(a.get("height_cells", 170))
    front, wf = _rows(_p(a["front"]), H)
    side, ws = _rows(_p(a["side"]), H)
    right = _facing_right(side) if a.get("facing", "auto") == "auto" else a["facing"] == "right"
    cx, cz = wf / 2, ws / 2
    filled: set[tuple[int, int, int]] = set()
    for y in range(H):
        fr, sr = _runs(front[y]), _runs(side[y])
        for x0, x1 in fr:
            ax, rx = (x0 + x1 + 1) / 2, max(0.7, (x1 - x0 + 1) / 2)
            for z0, z1 in sr:
                az, rz = (z0 + z1 + 1) / 2, max(0.7, (z1 - z0 + 1) / 2)
                for x in range(x0, x1 + 1):
                    dx = ((x + 0.5 - ax) / rx) ** 2
                    for z in range(z0, z1 + 1):
                        if dx + ((z + 0.5 - az) / rz) ** 2 <= 1.0:
                            filled.add((x, H - 1 - y, z if right else ws - 1 - z))  # y up; +z is the front
    if not filled:
        raise OpError("mesh.visual_hull: the two silhouettes share no volume")
    corner: dict[tuple[int, int, int], int] = {}
    mesh = mesh_io.Mesh()
    quads: list[tuple[int, int, int, int]] = []

    def vid(c: tuple[int, int, int]) -> int:
        i = corner.get(c)
        if i is None:
            i = corner[c] = len(corner)
            mesh.pos.extend(((c[0] - cx) / H, c[1] / H, (c[2] - cz) / H))
        return i

    for (x, y, z) in filled:
        for axis in (0, 1, 2):
            for sign in (1, -1):
                n = [x, y, z]
                n[axis] += sign
                if tuple(n) in filled:
                    continue
                u, v = (axis + 1) % 3, (axis + 2) % 3
                base = [x, y, z]
                if sign > 0:
                    base[axis] += 1
                pts = []
                for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    c = list(base)
                    c[u] += du
                    c[v] += dv
                    pts.append(vid((c[0], c[1], c[2])))
                if sign < 0:
                    pts.reverse()
                quads.append((pts[0], pts[1], pts[2], pts[3]))
    for p0, p1, p2, p3 in quads:
        mesh.idx.extend((p0, p1, p2, p0, p2, p3))
    # Taubin smoothing (lambda/mu): rounds the voxel steps without shrinking the body
    nv = mesh.n_vertices
    nbr: list[set[int]] = [set() for _ in range(nv)]
    for p0, p1, p2, p3 in quads:
        for u, v in ((p0, p1), (p1, p2), (p2, p3), (p3, p0)):
            nbr[u].add(v)
            nbr[v].add(u)
    lists = [list(s) for s in nbr]
    pos = mesh.pos
    for it in range(int(a.get("smooth", 8)) * 2):
        k = 0.5 if it % 2 == 0 else -0.53
        new = array.array("f", pos)
        for i in range(nv):
            nb = lists[i]
            if not nb:
                continue
            mx = sum(pos[3 * j] for j in nb) / len(nb)
            my = sum(pos[3 * j + 1] for j in nb) / len(nb)
            mz = sum(pos[3 * j + 2] for j in nb) / len(nb)
            new[3 * i] += k * (mx - pos[3 * i])
            new[3 * i + 1] += k * (my - pos[3 * i + 1])
            new[3 * i + 2] += k * (mz - pos[3 * i + 2])
        pos = new
    mesh.pos = pos
    dest = env.workdir / f"{_p(a['front']).stem}_hull.glb"
    env.workdir.mkdir(parents=True, exist_ok=True)
    mesh_io.write_glb(dest, mesh)
    env.log(f"mesh.visual_hull: {len(filled)} voxels, {mesh.n_triangles} triangles, subject faces {'right' if right else 'left'} in the side picture")
    return str(dest)
