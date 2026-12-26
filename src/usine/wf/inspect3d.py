"""What a produced 3D model REALLY is, stage by stage -- not whether the graph ran or a .glb exists (26/12, the owner).

Hunyuan runs were refused again and again with every technical check green: the workflow was valid, ComfyUI accepted it, the nodes ran,
a .glb was written. The defects were in the result: a flat plate instead of a body, stray slabs, a grey mesh, a silhouette that is not
the picture's, a head twice too big. This module measures those, in pure python (Pillow only), on three stages:

  inspect_image   the picture that goes into a generator: subject cut by the border, no margin, noisy background, low resolution
  inspect_views   several pictures of the same subject: are they the same subject? (heights, silhouettes mirrored front/back)
  inspect_model   the mesh: extents, pieces, slabs, open surface, colour, and its silhouette against the reference picture

`diagnose` turns a report into DEFECTS (code, severity, stage, evidence); `quality` turns defects into one 0..10 mark of the RESULT.
Technical success and quality are two different things: a defect-free graph run that gives a plate scores 0 here.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from .. import modeler
from . import mesh_io

PASS_MARK = 6.5


def pixels(im):
    """The pixels of an image as a flat sequence (Pillow 13 renames getdata)."""
    return im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()
BLOCKING = {"flat_slab", "backplate", "copies", "empty_model", "no_subject"}


# ------------------------------------------------------------------ pictures
def _flood_matte(flat, bg, work_side: int = 512, thresh: int = 60):
    """The subject of an opaque picture: everything that is NOT reachable from the border through pixels close to the background
    colour. (A white shirt on a white background stays in the subject when it is bounded by skin or outline; a difference-to-colour
    test would cut holes in it.) Computed on a reduced copy, the mask is brought back to the picture's size."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    w, h = flat.size
    k = min(1.0, work_side / max(w, h))
    small = flat.resize((max(1, round(w * k)), max(1, round(h * k)))) if k < 1 else flat.copy()
    sw, sh = small.size
    marker = (255, 0, 255)
    seeds = [(x, y) for x in range(0, sw, max(1, sw // 24)) for y in (0, sh - 1)] + [(x, y) for y in range(0, sh, max(1, sh // 24)) for x in (0, sw - 1)]
    for pt in seeds:
        px = small.getpixel(pt)
        if px != marker and sum(abs(px[i] - bg[i]) for i in range(3)) <= thresh:
            ImageDraw.floodfill(small, pt, marker, thresh=thresh)
    diff = ImageChops.difference(small, Image.new("RGB", small.size, marker)).convert("L")
    mask = diff.point(lambda p: 255 if p > 0 else 0).filter(ImageFilter.MedianFilter(5))
    if mask.size != (w, h):
        mask = mask.resize((w, h), Image.BILINEAR).point(lambda p: 255 if p > 127 else 0)
    return mask


def subject_mask(path: str | Path, size: int | None = None):
    """(mask L-image, background colour, has_alpha): the subject of a picture, from its alpha or from the colour of its border."""
    from PIL import Image

    im = Image.open(path)
    rgba = im.convert("RGBA")
    w, h = rgba.size
    alpha = rgba.split()[3]
    has_alpha = alpha.getextrema()[0] < 250
    flat = Image.new("RGB", rgba.size, (255, 255, 255))
    flat.paste(rgba, mask=alpha)
    step_x, step_y = max(1, w // 40), max(1, h // 40)
    edge = [flat.getpixel((x, y)) for x in range(0, w, step_x) for y in (0, h - 1)] + [flat.getpixel((x, y)) for y in range(0, h, step_y) for x in (0, w - 1)]
    bg = tuple(sorted(c[i] for c in edge)[len(edge) // 2] for i in range(3))
    if has_alpha:
        mask = alpha.point(lambda p: 255 if p > 127 else 0)
    else:
        mask = _flood_matte(flat, bg)
    if size:
        mask = mask.resize((size, max(1, round(size * h / w))))
    return mask, bg, has_alpha


def inspect_image(path: str | Path) -> dict[str, Any]:
    from PIL import Image

    mask, bg, has_alpha = subject_mask(path)
    w, h = mask.size
    box = mask.getbbox()
    rep: dict[str, Any] = {"stage": "image", "file": str(path), "size": [w, h], "background": list(bg), "has_alpha": has_alpha}
    if not box:
        rep["subject"] = None
        return rep
    cover = sum(1 for v in pixels(mask.resize((64, 64))) if v) / (64 * 64)
    m = 2
    rep.update({"subject": list(box), "subject_fill": round(cover, 3),
                "touches": [box[0] <= m, box[1] <= m, box[2] >= w - m, box[3] >= h - m],
                "margin": round(min(box[0], box[1], w - box[2], h - box[3]) / max(w, h), 3),
                "subject_aspect": round((box[3] - box[1]) / max(1, box[2] - box[0]), 3),
                "subject_height_share": round((box[3] - box[1]) / h, 3)})
    # a background that is not one colour (a scene, a gradient) makes a segmenter take the background for geometry
    edge = [Image.open(path).convert("RGB").getpixel((x, 0)) for x in range(0, w, max(1, w // 30))]
    spread = max(max(c[i] for c in edge) - min(c[i] for c in edge) for i in range(3))
    rep["background_spread"] = spread
    return rep


def inspect_views(paths: list[str | Path]) -> dict[str, Any]:
    """Several views of one subject: the heights of their subjects must agree and a back view must be the mirror of its front."""
    from PIL import ImageOps

    sizes, masks = [], []
    for p in paths:
        mask, _, _ = subject_mask(p, size=128)
        box = mask.getbbox()
        sizes.append((box[2] - box[0], box[3] - box[1]) if box else (0, 0))
        masks.append(mask.crop(box) if box else None)
    rep: dict[str, Any] = {"stage": "views", "count": len(paths), "subject_sizes": sizes}
    heights = [s[1] for s in sizes if s[1]]
    rep["height_spread"] = round((max(heights) - min(heights)) / max(heights), 3) if heights else 1.0
    if len(masks) >= 2 and masks[0] is not None and masks[1] is not None:
        a = masks[0].resize((96, 128))
        b = ImageOps.mirror(masks[1].resize((96, 128)))
        inter = sum(1 for x, y in zip(pixels(a), pixels(b), strict=False) if x and y)
        union = sum(1 for x, y in zip(pixels(a), pixels(b), strict=False) if x or y) or 1
        rep["front_back_iou"] = round(inter / union, 3)
    return rep


# ------------------------------------------------------------------ meshes
def silhouette(mesh: mesh_io.Mesh, yaw: int = 0, size: int = 192):
    """Orthographic silhouette of the mesh seen from +Z after turning it by `yaw` degrees about the vertical axis (Y up), cropped to
    the subject. Returns an L image (255 = subject) or None for an empty mesh."""
    from PIL import Image, ImageDraw

    if not mesh.n_triangles:
        return None
    c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    xs = [mesh.pos[i] * c + mesh.pos[i + 2] * s for i in range(0, len(mesh.pos), 3)]
    ys = mesh.pos[1::3]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    span = max(x1 - x0, y1 - y0) or 1.0
    k = (size - 4) / span
    img = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(img)
    px = [2 + (x - x0) * k for x in xs]
    py = [size - 2 - (y - y0) * k for y in ys]
    idx = mesh.idx
    for t in range(0, len(idx), 3):
        a, b, cc = idx[t], idx[t + 1], idx[t + 2]
        d.polygon([(px[a], py[a]), (px[b], py[b]), (px[cc], py[cc])], fill=255)
    box = img.getbbox()
    return img.crop(box) if box else None


def _profile(mask, bands: int = 10) -> list[float]:
    """Width of the subject in `bands` horizontal slices, as a share of its height."""
    w, h = mask.size
    out = []
    for i in range(bands):
        row = mask.crop((0, int(i * h / bands), w, max(int(i * h / bands) + 1, int((i + 1) * h / bands))))
        box = row.getbbox()
        out.append(((box[2] - box[0]) / max(1, h)) if box else 0.0)
    return out


def _iou(a, b, size: int = 128) -> float:
    from PIL import Image

    def fit(m):
        k = size / max(m.size)
        r = m.resize((max(1, round(m.size[0] * k)), max(1, round(m.size[1] * k))))
        canvas = Image.new("L", (size, size), 0)
        canvas.paste(r, ((size - r.size[0]) // 2, size - r.size[1]))
        return canvas

    fa, fb = fit(a), fit(b)
    ia = [1 if v > 127 else 0 for v in pixels(fa)]
    ib = [1 if v > 127 else 0 for v in pixels(fb)]
    inter = sum(1 for x, y in zip(ia, ib, strict=False) if x and y)
    union = sum(1 for x, y in zip(ia, ib, strict=False) if x or y) or 1
    return inter / union


def _components(mesh: mesh_io.Mesh) -> tuple[list[dict[str, Any]], int, int]:
    """Connected pieces (vertices welded by position), and the number of boundary / total edges after welding."""
    ext = max(mesh.extents()) or 1.0
    q = ext * 1e-5
    weld: dict[tuple[int, int, int], int] = {}
    rid = [0] * mesh.n_vertices
    for v in range(mesh.n_vertices):
        key = (round(mesh.pos[3 * v] / q), round(mesh.pos[3 * v + 1] / q), round(mesh.pos[3 * v + 2] / q))
        rid[v] = weld.setdefault(key, len(weld))
    parent = list(range(len(weld)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edges: dict[tuple[int, int], int] = {}
    idx = mesh.idx
    for t in range(0, len(idx), 3):
        a, b, c = rid[idx[t]], rid[idx[t + 1]], rid[idx[t + 2]]
        for u, v in ((a, b), (b, c), (c, a)):
            if u != v:
                e = (u, v) if u < v else (v, u)
                edges[e] = edges.get(e, 0) + 1
        ra, rb, rc = find(a), find(b), find(c)
        if ra != rb:
            parent[rb] = ra
        if find(ra) != rc:
            parent[rc] = find(ra)
    acc: dict[int, dict[str, Any]] = {}
    for v in range(mesh.n_vertices):
        r = find(rid[v])
        x, y, z = mesh.pos[3 * v], mesh.pos[3 * v + 1], mesh.pos[3 * v + 2]
        p = acc.get(r)
        if p is None:
            acc[r] = {"lo": [x, y, z], "hi": [x, y, z], "verts": 1}
        else:
            p["verts"] += 1
            for i, val in enumerate((x, y, z)):
                if val < p["lo"][i]:
                    p["lo"][i] = val
                if val > p["hi"][i]:
                    p["hi"][i] = val
    tri_count: dict[int, int] = {}
    for t in range(0, len(idx), 3):
        r = find(rid[idx[t]])
        tri_count[r] = tri_count.get(r, 0) + 1
    parts = []
    for r, p in acc.items():
        size = [p["hi"][i] - p["lo"][i] for i in range(3)]
        parts.append({"triangles": tri_count.get(r, 0), "lo": p["lo"], "hi": p["hi"], "size": size})
    parts.sort(key=lambda p: -p["triangles"])
    boundary = sum(1 for n in edges.values() if n == 1)
    return parts, boundary, len(edges)


def plate_cover(mesh: mesh_io.Mesh, bins: int = 48) -> tuple[float, int]:
    """Area (as a multiple of the footprint) that the triangles of ONE depth slice show to the thinnest axis, and that axis: a flat
    sheet standing across the depth. A sheet counts twice (both faces), a body's whole slice stays under 0.2.

    26/12 (FIG25, GLB 118): a Hunyuan model with one piece, one body, no hole -- and a full-height rectangular board behind the figure
    (the figure is a relief on a wall: its back is the board). The input picture had a grey background that the generator read as
    geometry. Connected pieces and extents do not show it (board and figure are welded, the box is 0.84 x 1.96 x 0.35); the flat area
    of the triangles facing the thin axis does: a figure has none of that size at the edge of its depth, a board is the whole footprint."""
    ext = mesh.extents()
    ax = ext.index(min(ext))
    o1, o2 = [i for i in range(3) if i != ax]
    footprint = (ext[o1] * ext[o2]) or 1.0
    lo = mesh.bbox()[0][ax]
    span = ext[ax] or 1.0
    area = [0.0] * bins
    facing = [0.0] * bins  # area turned the other way, in the same slice
    p, idx = mesh.pos, mesh.idx
    for t in range(0, len(idx), 3):
        a, b, c = idx[t] * 3, idx[t + 1] * 3, idx[t + 2] * 3
        ux, uy, uz = p[b] - p[a], p[b + 1] - p[a + 1], p[b + 2] - p[a + 2]
        vx, vy, vz = p[c] - p[a], p[c + 1] - p[a + 1], p[c + 2] - p[a + 2]
        n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
        ln = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]) ** 0.5
        if ln < 1e-12:
            continue
        z = (p[a + ax] + p[b + ax] + p[c + ax]) / 3
        k = min(bins - 1, int((z - lo) / span * bins))
        (area if n[ax] > 0 else facing)[k] += abs(n[ax]) / 2  # the area this triangle shows to the thin axis, by side
    # a SHEET shows both faces in the same slice; the flat end of a box (a crate, a card edge-on) shows one face per slice
    # (the two faces of a thin sheet fall in neighbouring slices: look at three slices at a time)
    best = max(min(sum(area[max(0, k - 1):k + 2]), sum(facing[max(0, k - 1):k + 2])) for k in range(bins))
    return round(2 * best / footprint, 3), ax


def inspect_model(glb: str | Path, reference: str | Path | None = None, expected: str = "solid", side_reference: str | Path | None = None) -> dict[str, Any]:
    """Measure a .glb. `reference` is the picture the model must look like (its silhouette is compared from the four sides, and the
    best-matching side is reported as the model's front)."""
    mesh = mesh_io.read_glb(glb)
    facts = modeler.glb_facts(glb)
    rep: dict[str, Any] = {"stage": "model", "file": str(glb), "facts": facts, "expected": expected,
                           "triangles": mesh.n_triangles, "vertices": mesh.n_vertices}
    if not mesh.n_triangles:
        rep["empty"] = True
        return rep
    ext = mesh.extents()
    rep["extents"] = [round(e, 4) for e in ext]
    tall = max(ext) or 1.0
    rep["depth_ratio"] = round(min(ext) / tall, 4)
    parts, boundary, nedges = _components(mesh)
    total = sum(p["triangles"] for p in parts) or 1
    big = [p for p in parts if p["triangles"] >= 0.02 * total]
    rep["pieces"] = len(parts)
    rep["significant_pieces"] = len(big)
    main = parts[0]
    diag_main = math.sqrt(sum(s * s for s in main["size"])) or 1.0
    rep["main_share"] = round(main["triangles"] / total, 3)
    slabs = []
    for p in parts[:200]:
        if p["triangles"] < 0.004 * total:
            continue
        mx = max(p["size"]) or 1.0
        if min(p["size"]) < 0.06 * mx and mx > 0.25 * tall:
            slabs.append({"triangles": p["triangles"], "size": [round(s, 3) for s in p["size"]]})
    rep["slabs"] = slabs
    rep["copies"] = sum(1 for p in big[1:] if math.sqrt(sum(s * s for s in p["size"])) >= 0.6 * diag_main)
    rep["open_edge_ratio"] = round(boundary / max(1, nedges), 4)
    rep["plate_cover"], rep["plate_axis"] = plate_cover(mesh)
    if reference and Path(reference).is_file():
        ref_mask, _, _ = subject_mask(reference, size=192)
        rb = ref_mask.getbbox()
        if rb:
            ref = ref_mask.crop(rb)
            best = (-1.0, 0)
            for yaw in (0, 90, 180, 270):
                sil = silhouette(mesh, yaw)
                if sil is None:
                    continue
                v = _iou(sil, ref)
                if v > best[0]:
                    best = (v, yaw)
            sil = silhouette(mesh, best[1])
            rep["silhouette_iou"], rep["best_yaw"] = round(best[0], 3), best[1]
            rep["mesh_aspect"] = round(sil.size[0] / sil.size[1], 3)
            rep["ref_aspect"] = round(ref.size[0] / ref.size[1], 3)
            pm, pr = _profile(sil), _profile(ref)
            rep["profile_mesh"], rep["profile_ref"] = [round(x, 3) for x in pm], [round(x, 3) for x in pr]
            if side_reference and Path(side_reference).is_file():
                sm, _, _ = subject_mask(side_reference, size=192)
                sb = sm.getbbox()
                if sb:
                    side = sm.crop(sb)
                    scores = [(_iou(s, side), y) for y in (90, 270) if (s := silhouette(mesh, y)) is not None]
                    rep["side_iou"] = round(max(scores)[0], 3) if scores else 0.0
            rep["head_ratio"] = round((sum(pm[:2]) or 1e-6) / (sum(pr[:2]) or 1e-6), 3)
            rep["legs_ratio"] = round((sum(pm[6:]) or 1e-6) / (sum(pr[6:]) or 1e-6), 3)
    return rep


# ------------------------------------------------------------------ diagnosis
def diagnose(rep: dict[str, Any]) -> list[dict[str, Any]]:
    """Defects of ONE stage report: [{code, severity 0..1, stage, evidence}]. Codes are what the corrections are keyed on."""
    out: list[dict[str, Any]] = []

    def add(code: str, sev: float, evidence: str) -> None:
        out.append({"code": code, "severity": round(min(1.0, max(0.0, sev)), 2), "stage": rep.get("stage"), "evidence": evidence})

    stage = rep.get("stage")
    if stage == "image":
        if rep.get("subject") is None:
            add("no_subject", 1.0, "no subject found in the picture (blank, or the background took everything)")
            return out
        if any(rep.get("touches", [])):
            add("input_clipped", 0.8, f"the subject touches the picture border {rep['touches']}: a generator will cut it")
        elif rep.get("margin", 1) < 0.04:
            add("input_tight", 0.4, f"margin {rep['margin']:.3f} of the picture: no air around the subject")
        if rep.get("background_spread", 0) > 40 and not rep.get("has_alpha"):
            add("input_background", 0.5, f"the background is not one colour (spread {rep['background_spread']})")
        if not rep.get("has_alpha") and min(rep.get("background", [255, 255, 255])) < 235:
            add("input_bg_not_white", 0.8, f"the background {rep['background']} is neither transparent nor white: an image-to-3D model reads it as a wall behind the subject")
        if rep.get("subject_height_share", 1) < 0.45:
            add("input_small", 0.5, f"the subject fills {rep['subject_height_share']:.0%} of the height")
        if min(rep.get("size", [9999, 9999])) < 384:
            add("input_resolution", 0.5, f"picture {rep['size']} is small")
    elif stage == "views":
        if rep.get("height_spread", 0) > 0.12:
            add("views_inconsistent", min(1.0, rep["height_spread"] * 3), f"the subject height differs by {rep['height_spread']:.0%} between views")
        if rep.get("front_back_iou") is not None and rep["front_back_iou"] < 0.55:
            add("views_inconsistent", 0.7, f"back view is not the mirror of the front (IoU {rep['front_back_iou']})")
    elif stage == "model":
        if rep.get("empty"):
            add("empty_model", 1.0, "the file holds no triangle")
            return out
        facts = rep.get("facts") or {}
        solid = rep.get("expected", "solid") == "solid"
        if solid and rep.get("depth_ratio", 1) < 0.08:
            add("flat_slab", 1.0, f"extents {rep['extents']}: the thinnest side is {rep['depth_ratio']:.1%} of the largest (a plate, not a body)")
        if solid and rep.get("plate_cover", 0) > 0.7:
            add("backplate", min(1.0, rep["plate_cover"]), f"one depth slice shows {rep['plate_cover']:.1f}x the footprint to the thin axis: a board across the model (a relief on a wall, not a body)")
        if rep.get("copies", 0) >= 1:
            add("copies", 0.9, f"{rep['copies'] + 1} large separate objects instead of one")
        if rep.get("slabs"):
            add("stray_slab", min(1.0, 0.4 + 0.2 * len(rep["slabs"])), f"{len(rep['slabs'])} thin plate(s) attached to or floating near the subject: {rep['slabs'][0]['size']}")
        if rep.get("main_share", 1) < 0.85 and rep.get("pieces", 1) > 3:
            add("fragments", min(1.0, (1 - rep["main_share"]) * 2), f"the main piece holds only {rep['main_share']:.0%} of the triangles ({rep['pieces']} pieces)")
        if rep.get("open_edge_ratio", 0) > 0.02:
            add("open_surface", min(1.0, rep["open_edge_ratio"] * 8), f"{rep['open_edge_ratio']:.1%} of the edges are open (holes)")
        if not (facts.get("base_colour_texture") or facts.get("vertex_colours")):
            add("no_colour", 0.6, "plain grey mesh: no colour, no texture")
        elif facts.get("base_colour_texture") and not facts.get("uv"):
            add("no_uv", 0.7, "a texture without a UV map")
        if rep.get("triangles", 0) > 500000:
            add("too_heavy", 0.2, f"{rep['triangles']} triangles")
        iou = rep.get("silhouette_iou")
        if iou is not None:
            if iou < 0.75:
                add("silhouette_mismatch", (0.75 - iou) / 0.4, f"the silhouette overlaps the picture's by {iou:.0%} only")
            if rep.get("side_iou") is not None and rep["side_iou"] < 0.65:
                add("side_mismatch", (0.65 - rep["side_iou"]) / 0.4, f"the profile overlaps the side picture's by {rep['side_iou']:.0%} only")
            ar_m, ar_r = rep.get("mesh_aspect", 1), rep.get("ref_aspect", 1)
            if ar_m > 0 and ar_r > 0 and abs(math.log(ar_m / ar_r)) > 0.3:
                add("proportion_aspect", min(1.0, abs(math.log(ar_m / ar_r))), f"width/height {ar_m} against {ar_r} in the picture")
            hr = rep.get("head_ratio", 1.0)
            if hr > 1.35:
                add("proportion_head_large", min(1.0, (hr - 1) / 1.0), f"the upper fifth is {hr:.2f}x wider than the picture's")
            elif hr < 0.7:
                add("proportion_head_small", min(1.0, (1 - hr) / 0.5), f"the upper fifth is {hr:.2f}x the picture's")
            lr = rep.get("legs_ratio", 1.0)
            if lr < 0.6 or lr > 1.6:
                add("proportion_legs", 0.5, f"the lower part is {lr:.2f}x the picture's width")
    return out


_WEIGHT = {"colour_smeared": 3.5, "side_mismatch": 4.0, "depth_invented": 5.5, "flat_slab": 8.0, "backplate": 7.0, "copies": 4.0, "empty_model": 10.0, "no_subject": 10.0, "stray_slab": 2.5, "fragments": 3.0, "open_surface": 1.5,
           "no_colour": 3.0, "no_uv": 1.5, "too_heavy": 0.5, "silhouette_mismatch": 6.0, "proportion_aspect": 2.0, "proportion_head_large": 1.5,
           "proportion_head_small": 1.5, "proportion_legs": 1.0, "views_inconsistent": 2.0, "input_clipped": 1.0, "input_tight": 0.3,
           "input_bg_not_white": 3.0, "input_background": 0.5, "input_small": 0.5, "input_resolution": 0.5}


def side_share(glb: str | Path) -> float:
    """Share of the surface that faces sideways (|normal.z| < 0.4, front = +Z): a picture projected from the front only smears there."""
    from . import mesh_io
    m = mesh_io.read_glb(glb)
    p, ix = m.pos, m.idx
    tot = side = 0.0
    for i in range(0, len(ix) - 2, 3):
        a, b, c = ix[i] * 3, ix[i + 1] * 3, ix[i + 2] * 3
        ux, uy, uz = p[b] - p[a], p[b + 1] - p[a + 1], p[b + 2] - p[a + 2]
        vx, vy, vz = p[c] - p[a], p[c + 1] - p[a + 1], p[c + 2] - p[a + 2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        n = (nx * nx + ny * ny + nz * nz) ** 0.5
        if n <= 1e-12:
            continue
        tot += n
        if abs(nz) / n < 0.4:
            side += n
    return side / tot if tot else 0.0


def quality(defects: list[dict[str, Any]], colour_matters: bool = True) -> float:
    """The mark (0..10) of a RESULT from its defects. Blocking defects (a plate, copies, nothing) cap it under the pass mark."""
    mark = 10.0
    for d in defects:
        w = _WEIGHT.get(d["code"], 1.0)
        if d["code"] == "no_colour" and not colour_matters:
            continue
        mark -= w * max(0.3, d["severity"])
    mark = max(0.0, mark)
    if any(d["code"] in BLOCKING for d in defects):
        mark = min(mark, PASS_MARK - 1.0)
    return round(mark, 2)


def passed(defects: list[dict[str, Any]], colour_matters: bool = True) -> bool:
    return quality(defects, colour_matters) >= PASS_MARK and not any(d["code"] in BLOCKING for d in defects)


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Two versions of a result: which defects were fixed, which are new, and the change of mark."""
    a = {d["code"] for d in before.get("defects", [])}
    b = {d["code"] for d in after.get("defects", [])}
    return {"fixed": sorted(a - b), "new": sorted(b - a), "kept": sorted(a & b),
            "delta": round(after.get("quality", 0.0) - before.get("quality", 0.0), 2)}
