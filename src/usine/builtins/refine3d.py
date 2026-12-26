"""3d.refine: repair an EXISTING 3D model in place with Blender, and keep the repair only if the model really got better.

23/12 (the owner): « l'usine doit améliorer le modèle avec plusieurs itérations, pas le refaire entièrement si ce n'est pas utile ».
Until now a refused 3D model could only be made again (retouched reference, another workflow, the source remade). A model with
a stray copy of itself, floating fragments, flipped normals or small holes is not irrecoverable: this step repairs those
defects on the file itself. It is an iteration of the loop, so it is judged like one: the repaired file replaces the model only
when it scores better than the one it came from (same scale as the judge's file facts) and loses neither colour, texture nor
UV map. Otherwise the original is returned untouched and the result says so, so the loop knows this path is exhausted.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from .. import modeler
from ..adapters.base import AdapterError, Result, RunContext
from .render3d import _glb_resolution

ALL_OPS = ("fragments", "normals", "holes", "smooth", "chin", "proportions", "ground")

# What the judge's words (French or English) say a repair can fix; the file itself is read as well (see ops_for).
_WORDS = {
    "fragments": re.compile(r"fragment|flottant|floating|stray|d[ée]tach|copie|copies|several (?:separate )?(?:objects|models)|plusieurs objets|dupli|parasite", re.I),
    "normals": re.compile(r"normal|invers|inside.?out|noir|dark patches|shading|ombrage", re.I),
    "holes": re.compile(r"\btrou|\bhole|ouvert|open mesh|non.?manifold|manquant dans le maillage", re.I),
    "chin": re.compile(r"dark chin|sous le menton|under the chin|menton sombre|dark (?:patch|zone) (?:under|on) the (?:chin|throat)|gorge sombre", re.I),
    "smooth": re.compile(r"liss|bruit|rugueu|bossel|irr[ée]gulier|lumpy|bumpy|noisy|rough surface|jagged|crénel|cren[ée]l|facett|angulaire|faceted", re.I),
}

# Proportion complaints the geometry can fix, as (regex, region, factor). Regions: head (top of the model, scaled about the neck), width
# (the whole body across), height (the whole body up). A complaint outside this list is not retouchable here (see the report).
_PROPORTIONS = [
    (re.compile(r"t[êe]te (?:est |semble )?(?:trop |beaucoup trop )?(?:gros|grand|large|volumineu)\w*|head (?:is )?(?:too )?(?:big|large|huge|oversized)|oversized head", re.I), "head", 0.88),
    (re.compile(r"t[êe]te (?:est |semble )?(?:trop |beaucoup trop )?(?:petit|minuscule|r[ée]duit)\w*|head (?:is )?(?:too )?(?:small|tiny)", re.I), "head", 1.12),
    (re.compile(r"trop (?:large|gros|trapu|[ée]pais|massif)|too (?:wide|fat|bulky|stocky|thick)", re.I), "width", 0.88),
    (re.compile(r"trop (?:fin|mince|[ée]troit|maigre|filiforme)|too (?:thin|narrow|skinny|slim)", re.I), "width", 1.12),
    (re.compile(r"trop (?:grand|haut|long|[ée]lanc)|too (?:tall|long|elongated)", re.I), "height", 0.9),
    (re.compile(r"trop (?:petit|bas|court|ramass)|too (?:short|squat|small)", re.I), "height", 1.1),
]


def proportion_factors(asked: str) -> dict[str, float]:
    """What the judge's words ask to change in the body proportions, as {region: factor}; empty when nothing here is expressible."""
    out: dict[str, float] = {}
    text = asked or ""
    for rx, region, factor in _PROPORTIONS:
        if region not in out and rx.search(text):
            out[region] = factor
            text = rx.sub(" ", text)  # the words are spent: « tête trop grosse » must not also say « trop gros » for the whole body
    return out

_JOB = r'''
import bpy, sys, json
from mathutils import Vector
argv = sys.argv[sys.argv.index("--") + 1:]
src, dst, report_file, ops = argv[0], argv[1], argv[2], set(filter(None, argv[3].split(",")))
factors = json.loads(argv[4]) if len(argv) > 4 else {}
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
scene = bpy.context.scene
meshes = [o for o in scene.objects if o.type == "MESH"]
assert meshes, "no mesh in the input"
report = {"ops": sorted(ops), "dropped_parts": 0, "dropped_vertices": 0}

def select_only(objs):
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]

select_only(meshes)
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
if len(meshes) > 1:
    bpy.ops.object.join()
body = bpy.context.view_layer.objects.active
select_only([body])

def bbox(o):
    pts = [o.matrix_world @ Vector(c) for c in o.bound_box]
    return (Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
            Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))))

if "fragments" in ops:
    # glTF stores one vertex per normal/UV seam: weld by position first, or every face island looks like a separate object
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=1e-5, use_sharp_edge_from_normals=False)
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in scene.objects if o.type == "MESH"]
    main = max(parts, key=lambda o: len(o.data.vertices))
    lo, hi = bbox(main)
    diag = (hi - lo).length or 1.0
    diag_main = diag
    pad = Vector((0.10 * diag,) * 3)
    lo, hi = lo - pad, hi + pad
    doomed = []
    for o in parts:
        if o is main:
            continue
        plo, phi = bbox(o)
        touches = all(plo[i] <= hi[i] and phi[i] >= lo[i] for i in range(3))
        dust = (phi - plo).length < 0.03 * diag
        # a part nearly as big as the main one is another COPY of the subject (the 2x2 multi-view sheet case), not an attached part
        copy = (phi - plo).length >= 0.62 * diag_main
        if dust or copy or not touches:
            doomed.append(o)
    report["parts_before"] = len(parts)
    report["dropped_parts"] = len(doomed)
    report["dropped_vertices"] = sum(len(o.data.vertices) for o in doomed)
    if doomed:
        select_only(doomed)
        bpy.ops.object.delete()
    keep = [o for o in scene.objects if o.type == "MESH"]
    select_only(keep)
    if len(keep) > 1:
        bpy.ops.object.join()
    body = bpy.context.view_layer.objects.active

select_only([body])
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
if "normals" in ops:
    bpy.ops.mesh.remove_doubles(threshold=1e-6)
    bpy.ops.mesh.normals_make_consistent(inside=False)
if "holes" in ops:
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.fill_holes(sides=8)
bpy.ops.object.mode_set(mode="OBJECT")
if "normals" in ops:
    bpy.ops.object.shade_smooth()
if "smooth" in ops:
    # volume-preserving smoothing of the surface noise; vertex positions only, so the UV map and the texture stay valid
    mod = body.modifiers.new("refine_smooth", "CORRECTIVE_SMOOTH")
    mod.factor, mod.iterations, mod.smooth_type, mod.rest_source = 0.6, 12, "LENGTH_WEIGHTED", "ORCO"
    bpy.ops.object.modifier_apply(modifier=mod.name)
    report["smoothed"] = True
if "proportions" in ops and factors:
    lo, hi = bbox(body)
    H = hi.z - lo.z
    cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
    def smooth(t):
        t = max(0.0, min(1.0, t))
        return t * t * (3 - 2 * t)
    mesh = body.data
    for v in mesh.vertices:
        p = body.matrix_world @ v.co
        f = (p.z - lo.z) / H
        x, y, z = p.x - cx, p.y - cy, p.z - lo.z
        if "width" in factors:
            x, y = x * factors["width"], y * factors["width"]
        if "head" in factors:
            w = smooth((f - 0.72) / 0.10)  # blends in over the neck, full on the head
            base = 0.80 * H
            k = 1 + (factors["head"] - 1) * w
            x, y, z = x * k, y * k, base + (z - base) * k if z > base else z
        if "height" in factors:
            z *= factors["height"]
        v.co = body.matrix_world.inverted() @ Vector((x + cx, y + cy, z + lo.z))
    mesh.update()
    report["proportions"] = factors
if "ground" in ops:
    lo, hi = bbox(body)
    body.location -= Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
    bpy.ops.object.transform_apply(location=True)
if "chin" in ops:
    # 26/12 (the owner): the underside of the chin was never seen by any picture, so the texture there took the HAIR colour.
    # Repaint, in the texture only, the dark downward-facing triangles under the chin with the skin colour read on the face.
    try:
        import numpy as np
        me = body.data
        mw = body.matrix_world
        rot = mw.to_3x3()
        zs = [(mw @ v.co).z for v in me.vertices]
        xs = [(mw @ v.co).x for v in me.vertices]
        ys = [(mw @ v.co).y for v in me.vertices]
        zlo, Hh_ = min(zs), (max(zs) - min(zs)) or 1.0
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        img = next(n.image for n in body.material_slots[0].material.node_tree.nodes if n.type == "TEX_IMAGE")
        W, Ht = img.size
        px = np.empty(W * Ht * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(Ht, W, 4)
        uv = me.uv_layers.active.data
        def tex(u, v):
            return px[min(Ht - 1, max(0, int(v * Ht))), min(W - 1, max(0, int(u * W))), :3]
        def luma(c):
            return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
        tris = []
        for poly in me.polygons:
            if len(poly.loop_indices) != 3:
                continue
            c = mw @ poly.center
            n = (rot @ poly.normal).normalized()
            t3 = [uv[i].uv.copy() for i in poly.loop_indices]
            tris.append((c, n, (c.z - zlo) / Hh_, t3, (sum(a.x for a in t3) / 3, sum(a.y for a in t3) / 3)))
        skin = []
        for c, n, f, t3, uc in tris:
            if n.y < -0.5 and 0.82 <= f <= 0.90 and abs(c.x - cx) < 0.05 * Hh_:
                col = tex(*uc)
                if col[0] > 0.55 and col[0] > col[1] > col[2] and col[0] - col[2] > 0.08:
                    skin.append(col)
        report["chin_repaint"] = 0
        if len(skin) >= 20:
            skin = np.median(np.array(skin), axis=0)
            sl = luma(skin)
            for c, n, f, t3, uc in tris:
                if n.z < -0.45 and 0.78 <= f <= 0.87 and c.y < cy + 0.01 * Hh_ and abs(c.x - cx) < 0.045 * Hh_ and luma(tex(*uc)) < 0.62 * sl:
                    a, b, cc = (np.array([q.x * W, q.y * Ht]) for q in t3)
                    lo_ = np.floor(np.minimum(np.minimum(a, b), cc)).astype(int)
                    hi_ = np.ceil(np.maximum(np.maximum(a, b), cc)).astype(int)
                    xx, yy = np.meshgrid(np.arange(max(0, lo_[0] - 1), min(W, hi_[0] + 2)), np.arange(max(0, lo_[1] - 1), min(Ht, hi_[1] + 2)))
                    d = (b[1] - cc[1]) * (a[0] - cc[0]) + (cc[0] - b[0]) * (a[1] - cc[1])
                    if abs(d) < 1e-9:
                        continue
                    l1 = ((b[1] - cc[1]) * (xx + 0.5 - cc[0]) + (cc[0] - b[0]) * (yy + 0.5 - cc[1])) / d
                    l2 = ((cc[1] - a[1]) * (xx + 0.5 - cc[0]) + (a[0] - cc[0]) * (yy + 0.5 - cc[1])) / d
                    m = (l1 > -0.15) & (l2 > -0.15) & (1 - l1 - l2 > -0.15)
                    px[yy[m], xx[m], :3] = skin * 0.93
                    report["chin_repaint"] += 1
            if report["chin_repaint"]:
                img.pixels.foreach_set(px.reshape(-1))
                img.update()
    except Exception as e:
        report["chin_error"] = str(e)[:200]
report["triangles"] = sum(len(p.vertices) - 2 for p in body.data.polygons)
bpy.ops.export_scene.gltf(filepath=dst, export_format="GLB", export_animations=False)
open(report_file, "w", encoding="utf-8").write(json.dumps(report))
'''


def model_score(facts: dict[str, Any], groups: list[dict[str, Any]] | None = None) -> float:
    """One number for 'how good is this file': what it contains (modeler's scale) minus one point per extra large object."""
    if not facts:
        return -9.0
    base = modeler.measured_score({"tex": facts.get("base_colour_texture"), "uv": facts.get("uv"), "col": facts.get("vertex_colours"),
                                   "nor": facts.get("normals")})
    return base - min(4.0, float(max(0, len(groups or []) - 1)))


def ops_for(facts: dict[str, Any], groups: list[dict[str, Any]], asked: str = "") -> list[str]:
    """The repairs that apply to this file and this complaint; empty when nothing here is repairable in place (then the loop
    goes on with a retouched reference or another workflow). A file with no colour or no UV cannot be repaired by geometry work."""
    if not facts or not (facts.get("base_colour_texture") or facts.get("vertex_colours")) or not facts.get("uv") and not facts.get("vertex_colours"):
        return []
    ops: list[str] = []
    if len(groups) > 1 or _WORDS["fragments"].search(asked or ""):
        ops.append("fragments")
    if not facts.get("normals") or _WORDS["normals"].search(asked or ""):
        ops.append("normals")
    if _WORDS["holes"].search(asked or ""):
        ops.append("holes")
    if _WORDS["smooth"].search(asked or ""):
        ops.append("smooth")
    if _WORDS["chin"].search(asked or ""):
        ops.append("chin")
    if proportion_factors(asked):
        ops.append("proportions")
    if ops:
        ops.append("ground")
    return ops


def accept(before: dict[str, Any], after: dict[str, Any], groups_before: list, groups_after: list, report: dict[str, Any]) -> tuple[bool, str]:
    """Keep the repaired file only if it is really better and lost nothing the first one had."""
    if not after:
        return False, "the repaired file cannot be read"
    for key, label in (("base_colour_texture", "texture"), ("uv", "UV map"), ("vertex_colours", "vertex colours")):
        if before.get(key) and not after.get(key):
            return False, f"the repair lost the {label}"
    tb, ta = int(before.get("triangles") or 0), int(after.get("triangles") or 0)
    if tb and ta < 0.5 * tb and not report.get("dropped_vertices"):
        return False, f"the repair lost too much geometry ({tb} -> {ta} triangles)"
    sb, sa = model_score(before, groups_before), model_score(after, groups_after)
    changed = bool(report.get("dropped_parts")) or bool(report.get("smoothed")) or bool(report.get("proportions")) or bool(report.get("chin_repaint")) or (not before.get("normals") and after.get("normals")) or len(groups_after) < len(groups_before)
    if sa > sb + 1e-9 or (sa >= sb - 1e-9 and changed):
        return True, f"score {sb:.1f} -> {sa:.1f}"
    return False, f"no improvement (score {sb:.1f} -> {sa:.1f})"


def refine(ctx: RunContext) -> Result:
    src, art = _glb_resolution(ctx, ctx.inputs.get("glb") if ctx.inputs.get("glb") is not None else ctx.params.get("glb"))
    exe = modeler.blender_exe()
    if not exe:
        raise AdapterError("3d.refine: Blender was not found (BLENDER env var, or an install under Program Files)")
    before, gb = modeler.glb_facts(src), modeler.glb_object_groups(src)
    ops = [o for o in (ctx.params.get("ops") or ops_for(before, gb, str(ctx.params.get("feedback") or ""))) if o in ALL_OPS]
    if not ops:
        return Result(outputs={"files": [art.id] if art else [], "improved": False, "reason": "nothing repairable in place", "ops": []},
                      log="3d.refine: nothing here can be repaired in place; the model is unchanged")
    dst, rep = ctx.workdir / "refined.glb", ctx.workdir / "refine_report.json"
    job = ctx.workdir / "refine_job.py"
    job.write_text(_JOB, encoding="utf-8")
    try:
        r = subprocess.run([exe, "-b", "--factory-startup", "--python", str(job), "--", str(src), str(dst), str(rep), ",".join(ops),
                            json.dumps(ctx.params.get("factors") or proportion_factors(str(ctx.params.get("feedback") or "")))],
                           capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise AdapterError(f"3d.refine: Blender could not run: {e}") from e
    if r.returncode != 0 or not dst.is_file() or not rep.is_file():
        return Result(outputs={"files": [art.id] if art else [], "improved": False, "reason": "Blender failed: " + ((r.stderr or r.stdout) or "")[-300:], "ops": ops},
                      log="3d.refine: the repair failed, the model is unchanged")
    report = json.loads(rep.read_text(encoding="utf-8"))
    after, ga = modeler.glb_facts(dst), modeler.glb_object_groups(dst)
    ok, why = accept(before, after, gb, ga, report)
    if not ok:
        return Result(outputs={"files": [art.id] if art else [], "improved": False, "reason": why, "ops": ops, "report": report},
                      log=f"3d.refine: repair kept out ({why}); the model is unchanged")
    name = art.name if art else "result/model.glb"
    new = ctx.save_file(name, dst, kind="file", mime="model/gltf-binary")
    return Result(outputs={"files": [new.id], "improved": True, "reason": why, "ops": ops, "report": report,
                           "score_before": model_score(before, gb), "score_after": model_score(after, ga)},
                  log=f"3d.refine: {', '.join(ops)} applied ({why}); {report.get('dropped_parts', 0)} fragment(s) removed")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    if not modeler.blender_exe():
        return False, "Blender is not installed, or not found (BLENDER env var / Program Files)"
    return True, "Blender"
