"""Assemble a 3D scene from the elements of a photo (23/12).

Each element of the scene (personnage-1, objet-1...) is modelled ALONE by the factory's 3D line (modeler, review, 3d.refine, with its
iterations): this module does not model anything. It only places the finished GLB files where the photo shows them:
  * x   = where the element stands left-right in the photo (scene width SCENE_WIDTH_M);
  * depth = its bottom edge in the photo (lower in the picture = closer to the camera), over DEPTH_M;
  * size  = every element is scaled with ONE factor, so that the tallest character is CHARACTER_M tall and the others keep their
            ratio of apparent height (the photo's perspective is not undone: said in the report).
Blender (already installed, no download) imports, scales, places and exports one GLB with a ground plane.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

SCENE_WIDTH_M = 10.0
DEPTH_M = 6.0
CHARACTER_M = 1.7

BLENDER_JOB = r'''
import bpy, json, sys
from mathutils import Vector
plan = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
dst = plan["dst"]
bpy.ops.wm.read_factory_settings(use_empty=True)
report = []
for p in plan["items"]:
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=p["glb"])
    new = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in new if o.type == "MESH"]
    if not meshes:
        report.append({"folder": p["folder"], "error": "no mesh in " + p["glb"]})
        continue
    corners = [o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box]
    lo = Vector((min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners)))
    hi = Vector((max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners)))
    h = max(hi.z - lo.z, 1e-6)
    k = p["height_m"] / h
    root = bpy.data.objects.new("el_" + p["folder"], None)
    bpy.context.scene.collection.objects.link(root)
    for o in new:
        if o.parent is None:
            o.parent = root
    root.scale = (k, k, k)
    cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
    root.location = (p["x"] - cx * k, p["y"] - cy * k, -lo.z * k)
    report.append({"folder": p["folder"], "scale": k, "x": p["x"], "y": p["y"], "height_m": p["height_m"]})
bpy.ops.mesh.primitive_plane_add(size=plan["ground"], location=(0, -plan["depth"] / 2, 0))
bpy.context.object.name = "ground"
bpy.ops.export_scene.gltf(filepath=dst, export_format="GLB")
json.dump(report, open(plan["report"], "w"))
'''


def plan(scene: dict[str, Any], glbs: dict[str, str]) -> dict[str, Any]:
    """Where and how big each GLB goes. `glbs` maps a folder name (personnage-1...) to its model file. Pure, tested without Blender."""
    pieces = {p["folder"]: p for p in scene.get("pieces", []) if p.get("bbox_1000")}
    heights = {f: pieces[f]["bbox_1000"][3] - pieces[f]["bbox_1000"][1] for f in glbs if f in pieces}
    chars = [h for f, h in heights.items() if pieces[f]["kind"] == "character"]
    ref = max(chars) if chars else (max(heights.values()) if heights else 1.0)
    k = CHARACTER_M / max(ref, 1.0)
    items, missing = [], [f for f in glbs if f not in pieces]
    for f, g in glbs.items():
        if f not in pieces:
            continue
        x0, y0, x1, y1 = pieces[f]["bbox_1000"]
        items.append({"folder": f, "glb": str(g), "height_m": round(heights[f] * k, 3),
                      "x": round(((x0 + x1) / 2 - 500) / 1000 * SCENE_WIDTH_M, 3), "y": round(-(1000 - y1) / 1000 * DEPTH_M, 3)})
    return {"items": items, "missing": missing, "ground": SCENE_WIDTH_M * 1.6, "depth": DEPTH_M,
            "note": "one scale for all elements; the photo's perspective is not undone"}


def assemble(blender: str, scene: dict[str, Any], glbs: dict[str, str], dst: str | Path, timeout: int = 600) -> dict[str, Any]:
    """Run Blender once and return the report. Raises RuntimeError with what Blender said when it fails or writes nothing."""
    p = plan(scene, glbs)
    if not p["items"]:
        raise RuntimeError("scene3d: no model matches an element of the scene")
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        rep, job, pj = Path(td, "report.json"), Path(td, "job.py"), Path(td, "plan.json")
        pj.write_text(json.dumps({**p, "dst": str(dst), "report": str(rep)}), encoding="utf-8")
        job.write_text(BLENDER_JOB, encoding="utf-8")
        r = subprocess.run([blender, "-b", "--factory-startup", "-P", str(job), "--", str(pj)], capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 or not dst.is_file() or dst.stat().st_size == 0 or not rep.is_file():
            raise RuntimeError("Blender made no scene: " + ((r.stderr or "")[-600:] + (r.stdout or "")[-600:]))
        placed = json.loads(rep.read_text(encoding="utf-8"))
    return {"glb": str(dst), "placed": placed, "missing": p["missing"], "note": p["note"]}
