"""Native operations: executed by the factory's own code, no ComfyUI, no GPU (Pillow only; Blender only where named).

  image.prepare         a subject picture made ready for an image-to-3D generator: matted, centred, margin, WHITE background
  image.inspect         the picture stage report (clipped subject, background, size)
  mesh.inflate          a closed 3D body made from the silhouette of a picture (rounded extrusion): a generator that needs no model
  mesh.texture_project  colour for a grey mesh: the picture projected on the front, the back picture (or the front) on the back
  mesh.inspect          the model stage report (pieces, plate, open surface, colour, silhouette against the picture)
  mesh.refine           Blender repair of an existing model (refine3d), kept only when it improves the file
  mesh.render_views     Blender renders of a model from four sides
  mesh.import           an existing file (made by anything) taken into a chain as a mesh
  blender.script        any Blender python script run on a mesh: Blender as a provider of the chain
"""

from __future__ import annotations

import io
import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .. import modeler
from . import inspect3d as I
from . import mesh_io
from .ops import Env, OpError, Unavailable, op


def _p(v: Any) -> Path:
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    p = Path(str(v))
    if not p.is_file():
        raise OpError(f"file not found: {v!r}")
    return p


def _flat(path: Path):
    from PIL import Image

    rgba = Image.open(path).convert("RGBA")
    flat = Image.new("RGB", rgba.size, (255, 255, 255))
    flat.paste(rgba, mask=rgba.split()[3])
    return flat


# ------------------------------------------------------------------ pictures
@op("image.prepare", {"image": "image"}, "image", doc="Matte the subject, centre it with a margin, white background (what image-to-3D generators expect).",
    cost=0.2, defaults={"margin": 0.10, "size": 1024, "background": "white"})
def image_prepare(env: Env, a: dict[str, Any]) -> str:
    from PIL import Image, ImageFilter

    src = _p(a["image"])
    margin, side, bgmode = float(a.get("margin", 0.10)), int(a.get("size", 1024)), a.get("background", "white")
    mask, _bg, _alpha = I.subject_mask(src)
    box = mask.getbbox()
    if not box:
        raise OpError(f"image.prepare: no subject found in {src.name}")
    flat = _flat(src)
    soft = mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.8))  # eats the halo of the old background
    cw, ch = box[2] - box[0], box[3] - box[1]
    inner = side * (1 - 2 * margin)
    k = inner / max(cw, ch)
    nw, nh = max(1, round(cw * k)), max(1, round(ch * k))
    subj = flat.crop(box).resize((nw, nh), Image.LANCZOS)
    m = soft.crop(box).resize((nw, nh), Image.LANCZOS)
    if bgmode == "alpha":
        out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        out.paste(subj.convert("RGBA"), ((side - nw) // 2, (side - nh) // 2), m)
    else:
        out = Image.new("RGB", (side, side), (255, 255, 255))
        out.paste(subj, ((side - nw) // 2, (side - nh) // 2), m)
    dest = env.workdir / f"{src.stem}_prepared.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest)
    return str(dest)


@op("image.inspect", {"image": "image"}, "report", doc="Report of the picture stage (clipped subject, background, size).", cost=0.1)
def image_inspect(env: Env, a: dict[str, Any]) -> str:
    rep = I.inspect_image(_p(a["image"]))
    rep["defects"] = I.diagnose(rep)
    dest = env.workdir / "image_report.json"
    dest.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return str(dest)


# ------------------------------------------------------------------ meshes
def _chamfer(inside: list[list[bool]]) -> list[list[float]]:
    """Distance (in cells) of every inside cell to the nearest outside cell: two-pass 3-4 chamfer, pure python."""
    h, w = len(inside), len(inside[0])
    big = 1e9
    d = [[big if inside[y][x] else 0.0 for x in range(w)] for y in range(h)]
    for y in range(h):
        for x in range(w):
            if d[y][x]:
                best = d[y][x]
                if x:
                    best = min(best, d[y][x - 1] + 1)
                if y:
                    best = min(best, d[y - 1][x] + 1)
                    if x:
                        best = min(best, d[y - 1][x - 1] + 1.414)
                    if x + 1 < w:
                        best = min(best, d[y - 1][x + 1] + 1.414)
                d[y][x] = best
    for y in range(h - 1, -1, -1):
        for x in range(w - 1, -1, -1):
            if d[y][x]:
                best = d[y][x]
                if x + 1 < w:
                    best = min(best, d[y][x + 1] + 1)
                if y + 1 < h:
                    best = min(best, d[y + 1][x] + 1)
                    if x + 1 < w:
                        best = min(best, d[y + 1][x + 1] + 1.414)
                    if x:
                        best = min(best, d[y + 1][x - 1] + 1.414)
                d[y][x] = best
    return d


@op("mesh.inflate", {"image": "image"}, "mesh_shape", doc="Closed 3D body from the silhouette of a picture (rounded extrusion). Native: no model, no GPU.",
    cost=1.0, defaults={"cells": 150, "depth": 0.2, "round": 0.22}, traits=("invents_depth",))
def mesh_inflate(env: Env, a: dict[str, Any]) -> str:
    import array

    src = _p(a["image"])
    mask, _, _ = I.subject_mask(src)
    box = mask.getbbox()
    if not box:
        raise OpError(f"mesh.inflate: no subject in {src.name}")
    cells = int(a.get("cells", 150))
    sub = mask.crop(box)
    k = cells / max(sub.size)
    gw, gh = max(3, round(sub.size[0] * k)), max(3, round(sub.size[1] * k))
    sub = sub.resize((gw, gh))
    px = list(I.pixels(sub))
    inside = [[px[y * gw + x] > 127 for x in range(gw)] for y in range(gh)]
    for x in range(gw):  # the grid border is outside, so that the rim closes
        inside[0][x] = inside[gh - 1][x] = False
    for y in range(gh):
        inside[y][0] = inside[y][gw - 1] = False
    dist = _chamfer(inside)
    cap = max(2.0, float(a.get("round", 0.22)) * min(gw, gh) * 0.5 + 1.0)
    T = float(a.get("depth", 0.2)) * max(gw, gh) / max(gw, gh)  # in units where the largest side is 1
    scale = 1.0 / max(gw, gh)
    mesh = mesh_io.Mesh()
    front: dict[tuple[int, int], int] = {}
    back: dict[tuple[int, int], int] = {}
    for y in range(gh):
        for x in range(gw):
            if dist[y][x] >= 1:
                m = min(dist[y][x] / cap, 1.0)
                z = T * 0.5 * math.sqrt(max(0.0, 1 - (1 - m) ** 2)) + 0.002
                X, Y = (x - gw / 2) * scale, (gh - y) * scale
                front[(x, y)] = mesh.n_vertices
                mesh.pos.extend((X, Y, z))
                back[(x, y)] = mesh.n_vertices
                mesh.pos.extend((X, Y, -z))
    edges: dict[tuple[int, int], int] = {}

    def tri(i: int, j: int, k_: int) -> None:
        mesh.idx.extend((i, j, k_))

    for y in range(gh - 1):
        for x in range(gw - 1):
            c = [(x, y), (x + 1, y), (x + 1, y + 1), (x, y + 1)]
            if all(p in front for p in c):
                a_, b_, c_, d_ = (front[p] for p in c)
                # seen from +z with y up, (x,y)->(x+1,y)->(x+1,y+1) runs clockwise: reverse for outward-facing front triangles
                for t in ((a_, c_, b_), (a_, d_, c_)):
                    tri(*t)
                    for u, v in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
                        edges[(u, v)] = edges.get((u, v), 0) + 1
                a_, b_, c_, d_ = (back[p] for p in c)
                tri(a_, b_, c_)
                tri(a_, c_, d_)
    # rim: every front edge that has no neighbour in the front surface gets a wall down to the back
    f2b = {front[p]: back[p] for p in front}
    for (u, v) in list(edges):
        if (v, u) not in edges:
            tri(v, u, f2b[u])
            tri(v, f2b[u], f2b[v])
    mesh.idx = array.array("I", mesh.idx)
    dest = env.workdir / f"{src.stem}_inflated.glb"
    mesh_io.write_glb(dest, mesh)
    return str(dest)


def _yaw_for(mesh: mesh_io.Mesh, ref_mask) -> tuple[int, float]:
    """The turn (0/90/180/270) that makes the model's silhouette look like the picture's; front/back are told apart by convention
    (the front is +Z, as in glTF) unless the other side matches clearly better."""
    box = ref_mask.getbbox()
    if not box:
        return 0, 0.0
    ref = ref_mask.crop(box)
    score = {}
    for yaw in (0, 90, 180, 270):
        sil = I.silhouette(mesh, yaw)
        score[yaw] = I._iou(sil, ref) if sil is not None else 0.0
    best = max(score, key=score.get)
    if best in (0, 180) and score[180] <= score[0] + 0.08:
        best = 0
    elif best in (90, 270) and score[270] <= score[90] + 0.08:
        best = 90
    return best, score[best]


def _tile(path: Path, size: int):
    """Subject of a picture cut to its box and stretched to a size x size tile; the matted-out area takes the average colour of the
    subject's own rim (what faces seen edge-on will show), never the old background."""
    from PIL import Image, ImageChops, ImageFilter, ImageStat

    mask, _, _ = I.subject_mask(path)
    box = mask.getbbox()
    if not box:
        raise OpError(f"no subject in {path.name}")
    flat = _flat(path).crop(box)
    m = mask.crop(box)
    inner = m.filter(ImageFilter.MinFilter(3))
    rim = ImageChops.subtract(inner, inner.filter(ImageFilter.MinFilter(9)))
    avg = ImageStat.Stat(flat, mask=rim if rim.getbbox() else inner).mean
    fill = tuple(int(c) for c in avg[:3])
    tile = Image.composite(flat, Image.new("RGB", flat.size, fill), inner.filter(ImageFilter.GaussianBlur(0.7)))
    return tile.resize((size, size), Image.LANCZOS), box


@op("mesh.texture_project", {"mesh": "mesh", "image": "image"}, "mesh_textured",
    doc="Colour a grey mesh by projecting the picture on its front (and a back picture, or the front again, on its back).",
    cost=1.5, defaults={"tile": 1024, "yaw": None, "back_dim": 0.88}, optional={"back": "image"}, traits=("projects_colour",))
def mesh_texture_project(env: Env, a: dict[str, Any]) -> str:
    import array

    from PIL import Image

    src, img = _p(a["mesh"]), _p(a["image"])
    mesh = mesh_io.read_glb(src)
    if not mesh.n_triangles:
        raise OpError("mesh.texture_project: the mesh is empty")
    size = int(a.get("tile", 1024))
    ref_mask, _, _ = I.subject_mask(img, size=192)
    yaw = a.get("yaw")
    if yaw is None:
        yaw, iou = _yaw_for(mesh, ref_mask)
        env.log(f"texture_project: front found at {yaw} deg (silhouette match {iou:.2f})")
    c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    pos = mesh.pos
    us = [pos[i] * c + pos[i + 2] * s for i in range(0, len(pos), 3)]
    ys = pos[1::3]
    u0, u1, y0, y1 = min(us), max(us), min(ys), max(ys)
    du, dy = (u1 - u0) or 1.0, (y1 - y0) or 1.0
    front_tile, _ = _tile(img, size)
    if a.get("back"):
        back_tile, _ = _tile(_p(a["back"]), size)
        real_back = True
    else:
        from PIL import ImageEnhance

        back_tile, real_back = ImageEnhance.Brightness(front_tile).enhance(float(a.get("back_dim", 0.88))), False
    atlas = Image.new("RGB", (2 * size, size))
    atlas.paste(front_tile, (0, 0))
    atlas.paste(back_tile, (size, 0))
    buf = io.BytesIO()
    atlas.save(buf, "PNG")
    out = mesh_io.Mesh()
    out.texture_png = buf.getvalue()
    out.uv = array.array("f")
    remap: dict[tuple[int, bool], int] = {}
    idx, p = mesh.idx, mesh.pos

    def facing(t: int) -> tuple[bool, bool]:
        """(faces the front picture, faces downward)"""
        a3, b3, c3 = idx[t] * 3, idx[t + 1] * 3, idx[t + 2] * 3
        ux, uy, uz = p[b3] - p[a3], p[b3 + 1] - p[a3 + 1], p[b3 + 2] - p[a3 + 2]
        vx, vy, vz = p[c3] - p[a3], p[c3 + 1] - p[a3 + 1], p[c3 + 2] - p[a3 + 2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        n = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        return (-s * nx + c * nz) >= 0, ny / n < -0.45

    # Surfaces turned downward (under the chin, under a brim or a sleeve) are seen by no picture: the front projection would paint them
    # with whatever lies behind them (hair, collar). They take the colour of the first visible surface ABOVE them (the face).
    seen: dict[tuple[int, int], tuple[float, float]] = {}
    for t in range(0, len(idx), 3):
        fr, down = facing(t)
        if fr and not down:
            for v in idx[t:t + 3]:
                x, y = p[3 * v], p[3 * v + 1]
                tx, ty = ((x * c + p[3 * v + 2] * s) - u0) / du, (y - y0) / dy
                seen.setdefault((int(tx * 120), int(ty * 240)), (0.5 * tx * 0.998 + 0.001, 1.0 - ty))

    def above(tx: float, ty: float) -> tuple[float, float] | None:
        for dyb in range(1, 37):
            for dxb in (0, -1, 1):
                hit = seen.get((int(tx * 120) + dxb, int(ty * 240) + dyb))
                if hit:
                    return hit
        return None

    for t in range(0, len(idx), 3):
        is_front, down = facing(t)
        down = down and is_front is not None
        for v in idx[t:t + 3]:
            key = (v, is_front, down)
            j = remap.get(key)
            if j is None:
                j = remap[key] = out.n_vertices
                x, y, z = p[3 * v], p[3 * v + 1], p[3 * v + 2]
                out.pos.extend((x, y, z))
                tx = ((x * c + z * s) - u0) / du
                ty = 1.0 - (y - y0) / dy
                lift = above(tx, 1.0 - ty) if (down and ty < 0.4) else None  # only the head and shoulders (top 40%)
                if lift is not None:
                    out.uv.extend(lift)
                elif is_front:
                    out.uv.extend((0.5 * tx * 0.998 + 0.001, ty))
                else:
                    tb = (1.0 - tx) if real_back else tx
                    out.uv.extend((0.5 + 0.5 * tb * 0.998 + 0.001, ty))
            out.idx.append(j)
    dest = env.workdir / f"{src.stem}_textured.glb"
    mesh_io.write_glb(dest, out)
    return str(dest)


@op("mesh.inspect", {"mesh": "mesh", "image": "image"}, "report", doc="Report of the model stage, with the defects found and the mark of the result.", cost=0.5,
    defaults={"expected": "solid"})
def mesh_inspect(env: Env, a: dict[str, Any]) -> str:
    glb = _p(a["mesh"])
    ref = a.get("image")
    rep = I.inspect_model(glb, _p(ref) if ref else None, a.get("expected", "solid"))
    rep["defects"] = I.diagnose(rep)
    rep["quality"] = I.quality(rep["defects"])
    rep["passed"] = I.passed(rep["defects"])
    dest = env.workdir / f"{glb.stem}_report.json"
    dest.write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return str(dest)


@op("mesh.refine", {"mesh": "mesh"}, "mesh", provider="blender", doc="Repair an existing model with Blender (fragments, normals, holes, smoothing); the original is kept unless the repair is better.",
    cost=3.0, requires={"blender": True}, defaults={"ops": None, "feedback": ""})
def mesh_refine(env: Env, a: dict[str, Any]) -> str:
    from ..builtins import refine3d as R

    src = _p(a["mesh"])
    exe = modeler.blender_exe()
    if not exe:
        raise Unavailable("Blender was not found")
    before, gb = modeler.glb_facts(src), modeler.glb_object_groups(src)
    ops = [o for o in (a.get("ops") or R.ops_for(before, gb, str(a.get("feedback") or ""))) if o in R.ALL_OPS]
    if not ops:
        return str(src)
    dst, rep, job = env.workdir / f"{src.stem}_refined.glb", env.workdir / "refine_report.json", env.workdir / "refine_job.py"
    job.write_text(R._JOB, encoding="utf-8")
    r = subprocess.run([exe, "-b", "--factory-startup", "--python", str(job), "--", str(src), str(dst), str(rep), ",".join(ops),
                        json.dumps(a.get("factors") or R.proportion_factors(str(a.get("feedback") or "")))], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not dst.is_file() or not rep.is_file():
        env.log("mesh.refine: Blender failed, the model is unchanged")
        return str(src)
    after, ga = modeler.glb_facts(dst), modeler.glb_object_groups(dst)
    ok, why = R.accept(before, after, gb, ga, json.loads(rep.read_text(encoding="utf-8")))
    env.log(f"mesh.refine {','.join(ops)}: {'kept' if ok else 'kept out'} ({why})")
    return str(dst if ok else src)


@op("mesh.render_views", {"mesh": "mesh"}, "images", provider="blender", doc="Four renders of the model (Blender).", cost=2.0,
    requires={"blender": True}, defaults={"angles": "0,90,180,270"})
def mesh_render_views(env: Env, a: dict[str, Any]) -> list[str]:
    src = _p(a["mesh"])
    out = modeler.preview(src, env.workdir / f"{src.stem}_views.png", angles=str(a.get("angles", "0,90,180,270")))
    if out is None:
        raise Unavailable("the Blender renderer could not run")
    return [str(out)]


@op("mesh.import", {"file": "any"}, "mesh", provider="external", doc="Take an existing 3D file (made by any software) into the chain.", cost=0.1)
def mesh_import(env: Env, a: dict[str, Any]) -> str:
    src = _p(a["file"])
    if src.suffix.lower() != ".glb":
        raise OpError(f"mesh.import: {src.suffix} is not read natively (convert to .glb first)")
    dest = env.workdir / src.name
    if dest.resolve() != src.resolve():
        shutil.copyfile(src, dest)
    return str(dest)


@op("blender.script", {"mesh": "mesh"}, "mesh", provider="blender",
    doc="Run a Blender python script on a model: bpy scene already holds it; the script writes its result with `export_glb(path)`.",
    cost=4.0, requires={"blender": True}, defaults={"script": ""})
def blender_script(env: Env, a: dict[str, Any]) -> str:
    src = _p(a["mesh"])
    exe = modeler.blender_exe()
    if not exe:
        raise Unavailable("Blender was not found")
    dst = env.workdir / f"{src.stem}_blender.glb"
    job = env.workdir / "blender_job.py"
    job.write_text(
        "import bpy, sys\nargv = sys.argv[sys.argv.index('--') + 1:]\nbpy.ops.wm.read_factory_settings(use_empty=True)\n"
        "bpy.ops.import_scene.gltf(filepath=argv[0])\n"
        "def export_glb(path=argv[1]):\n    bpy.ops.export_scene.gltf(filepath=path, export_format='GLB')\n"
        + str(a.get("script") or "") + "\nimport os\nif not os.path.isfile(argv[1]):\n    export_glb(argv[1])\n", encoding="utf-8")
    r = subprocess.run([exe, "-b", "--factory-startup", "--python", str(job), "--", str(src), str(dst)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not dst.is_file():
        raise OpError("blender.script failed: " + ((r.stderr or r.stdout) or "")[-300:])
    return str(dst)
