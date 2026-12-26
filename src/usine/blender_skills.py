"""Skills built on the local Blender (GPL, used as a separate process): automatic rigging and a procedural walk cycle.

Blender is already installed on the machine; these are the factory's own adapters around it (no download, no GPU: rigging
and keyframes are geometry work). The job scripts run with `blender -b --factory-startup --python job.py -- in out report`.
They are not believed: the wrapper reads the exported GLB itself (skin weights, animation channels) before saying it worked.
Limits, stated in the skill: a humanoid standing upright in T or A pose, feet on the ground; other poses or creatures give
a poor rig and need a different tool (research report of 3d.rigging lists them).
"""

from __future__ import annotations

# ------------------------------------------------------------------ shared blender helpers (executed inside Blender)

_PRELUDE = r'''
import bpy, sys, json, math
from mathutils import Vector, Quaternion
argv = sys.argv[sys.argv.index("--") + 1:]
src, dst, report_file = argv[0], argv[1], argv[2]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
def meshes():
    return [o for o in bpy.context.scene.objects if o.type == "MESH"]
def world_bbox(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    return (Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
            Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))))
def write_report(d):
    open(report_file, "w", encoding="utf-8").write(json.dumps(d))
def export(animations):
    bpy.ops.export_scene.gltf(filepath=dst, export_format="GLB", export_animations=animations, export_skins=True)
'''

RIG_JOB = _PRELUDE + r'''
objs = meshes()
assert objs, "no mesh in the input"
lo, hi = world_bbox(objs)
H, cx, cy = hi.z - lo.z, (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
W = (hi.x - lo.x) / 2
assert H > 0
def p(x, z):
    return Vector((cx + x, cy, lo.z + z * H))
sx, hx, lx = min(0.11 * H, 0.45 * W), max(0.9 * W, 0.2 * H), min(0.08 * H, 0.3 * W)
BONES = [  # name, head, tail, parent
    ("hips", p(0, .50), p(0, .60), None), ("spine", p(0, .60), p(0, .70), "hips"), ("chest", p(0, .70), p(0, .82), "spine"),
    ("neck", p(0, .82), p(0, .87), "chest"), ("head", p(0, .87), p(0, .99), "neck"),
]
for s, k in (("L", 1), ("R", -1)):
    BONES += [(f"upper_arm.{s}", p(k * sx, .80), p(k * (sx + hx) / 2, .66), "chest"), (f"forearm.{s}", p(k * (sx + hx) / 2, .66), p(k * hx, .52), f"upper_arm.{s}"),
              (f"thigh.{s}", p(k * lx, .50), p(k * lx, .27), "hips"), (f"shin.{s}", p(k * lx, .27), p(k * lx, .04), f"thigh.{s}")]
arm = bpy.data.armatures.new("rig")
rig = bpy.data.objects.new("rig", arm)
bpy.context.scene.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
made = {}
for name, head, tail, parent in BONES:
    b = arm.edit_bones.new(name)
    b.head, b.tail = head, tail
    if parent:
        b.parent = made[parent]
    made[name] = b
bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.object.select_all(action="DESELECT")
for o in objs:
    o.select_set(True)
rig.select_set(True)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.parent_set(type="ARMATURE_AUTO")
# bone heat fails on broken meshes: every vertex left without weight goes to its nearest bone
def seg_dist(q, a, b):
    ab = b - a
    t = max(0.0, min(1.0, (q - a).dot(ab) / max(ab.length_squared, 1e-9)))
    return (q - (a + ab * t)).length
filled = 0
for o in objs:
    groups = {g.name: g for g in o.vertex_groups}
    for name, *_ in BONES:
        if name not in groups:
            groups[name] = o.vertex_groups.new(name=name)
    for v in o.data.vertices:
        if any(g.weight > 1e-4 for g in v.groups):
            continue
        q = o.matrix_world @ v.co
        best = min(BONES, key=lambda bn: seg_dist(q, bn[1], bn[2]))[0]
        groups[best].add([v.index], 1.0, "REPLACE")
        filled += 1
    if not any(m.type == "ARMATURE" for m in o.modifiers):
        mod = o.modifiers.new("rig", "ARMATURE")
        mod.object = rig
verts = sum(len(o.data.vertices) for o in objs)
export(False)
write_report({"bones": len(BONES), "vertices": verts, "weights_filled_by_nearest_bone": filled, "height": round(H, 3)})
'''

WALK_JOB = _PRELUDE + r'''
rig = next((o for o in bpy.context.scene.objects if o.type == "ARMATURE"), None)
assert rig is not None, "the input has no armature: rig it first"
names = {b.name for b in rig.data.bones}
need = {"hips", "thigh.L", "thigh.R", "shin.L", "shin.R", "upper_arm.L", "upper_arm.R"}
assert need <= names, f"unknown skeleton, missing bones: {sorted(need - names)}"
lo, hi = world_bbox(meshes())
H = hi.z - lo.z
FRAMES = 24
scene = bpy.context.scene
scene.frame_start, scene.frame_end = 1, FRAMES + 1
scene.render.fps = 24
if rig.animation_data:
    rig.animation_data_clear()
bpy.context.view_layer.objects.active = rig
def local_axis(bone, world):
    return (rig.matrix_world.to_3x3() @ rig.data.bones[bone].matrix_local.to_3x3()).inverted() @ Vector(world)
def key(bone, angle, frame):
    pb = rig.pose.bones[bone]
    pb.rotation_mode = "QUATERNION"
    pb.rotation_quaternion = Quaternion(local_axis(bone, (1, 0, 0)).normalized(), angle)
    pb.keyframe_insert("rotation_quaternion", frame=frame)
def foot(side):
    bpy.context.view_layer.update()
    return (rig.matrix_world @ rig.pose.bones[f"shin.{side}"].tail).copy()
for i in range(FRAMES + 1):
    f, t = i + 1, 2 * math.pi * i / FRAMES
    for side, ph in (("L", 0.0), ("R", math.pi)):
        key(f"thigh.{side}", 0.55 * math.sin(t + ph), f)
        key(f"shin.{side}", -0.75 * max(0.0, math.cos(t + ph)), f)
        key(f"upper_arm.{side}", -0.35 * math.sin(t + ph), f)
    hips = rig.pose.bones["hips"]
    hips.location = local_axis("hips", (0, 0, 1)) * (0.015 * H * abs(math.cos(t)))
    hips.keyframe_insert("location", frame=f)
scene.frame_set(1 + FRAMES // 4)
a = foot("L")
scene.frame_set(1 + 3 * FRAMES // 4)
b = foot("L")
moved = (a - b).length
export(True)
write_report({"frames": FRAMES + 1, "fps": 24, "left_foot_travel": round(moved, 4), "height": round(H, 3), "walks": moved > 0.1 * H})
'''

# a crude humanoid (A-pose) used by the functional test, so that the test needs no file from anyone
FIXTURE_JOB = r'''
import bpy, sys, math
from mathutils import Vector
dst = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
def cyl(a, b, r):
    a, b = Vector(a), Vector(b)
    d = b - a
    bpy.ops.mesh.primitive_cylinder_add(radius=r, depth=d.length, location=(a + b) / 2, vertices=16)
    o = bpy.context.object
    o.rotation_mode = "QUATERNION"
    o.rotation_quaternion = d.to_track_quat("Z", "Y")
parts = [((0, 0, .92), (0, 0, 1.45), .16)]
for k in (1, -1):
    parts += [((.09 * k, 0, .95), (.1 * k, 0, .05), .07), ((.18 * k, 0, 1.40), (.55 * k, 0, 1.0), .05)]
parts += [((0, 0, 1.42), (0, 0, 1.55), .06)]
for a, b, r in parts:
    cyl(a, b, r)
bpy.ops.mesh.primitive_uv_sphere_add(radius=.13, location=(0, 0, 1.66))
bpy.ops.object.select_all(action="SELECT")
bpy.context.view_layer.objects.active = bpy.context.object
bpy.ops.object.join()
o = bpy.context.object
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
o.data.remesh_voxel_size = .025
bpy.ops.object.voxel_remesh()
bpy.ops.export_scene.gltf(filepath=dst, export_format="GLB")
'''

# ------------------------------------------------------------------ the adapter around them (run by the factory)


def wrapper(blender: str, job: str) -> str:
    """The `subprocess` adapter program: run the job in Blender, then check the GLB ourselves. job: 'rig' or 'walk'."""
    from .adapter_templates import HEAD

    return HEAD + f'''import struct, subprocess
BLENDER = {blender!r}
JOB = {job!r}
glb = str(args.get("glb") or args.get("path") or "")
assert glb and pathlib.Path(glb).is_file(), "no input GLB: " + repr(glb)
name = "rigged.glb" if JOB == "rig" else "walk.glb"
dst, rep = out_dir / name, out_dir.parent / "blender_report.json"
r = subprocess.run([BLENDER, "-b", "--factory-startup", "--python", str(pathlib.Path(__file__).with_name("blender_job.py")), "--", glb, str(dst), str(rep)],
                   capture_output=True, text=True, timeout=600)
if r.returncode != 0 or not dst.is_file() or not rep.is_file():
    sys.stderr.write((r.stderr or "")[-800:] + (r.stdout or "")[-800:])
    raise SystemExit(1)
report = json.loads(rep.read_text(encoding="utf-8"))
b = dst.read_bytes()
doc = json.loads(b[20:20 + struct.unpack("<I", b[12:16])[0]])
prims = [p for m in doc.get("meshes", []) for p in m.get("primitives", [])]
skinned = bool(doc.get("skins")) and all("JOINTS_0" in p.get("attributes", {{}}) for p in prims)
channels = sum(len(a.get("channels", [])) for a in doc.get("animations", []))
if not skinned:
    raise SystemExit("the exported GLB has no skin weights on every mesh")
if JOB == "walk" and (channels < 6 or not report.get("walks")):
    raise SystemExit(f"the exported GLB does not walk ({{channels}} channels)")
out_json.write_text(json.dumps({{"glb": name, "skinned": skinned, "joints": len(doc["skins"][0]["joints"]), "animation_channels": channels, "report": report}}), encoding="utf-8")
'''


def find_blender() -> str:
    import shutil
    from pathlib import Path

    exe = shutil.which("blender")
    if exe:
        return exe
    roots = [Path("C:/Program Files/Blender Foundation"), Path("/Applications/Blender.app/Contents/MacOS")]
    for root in roots:
        hits = sorted(root.glob("*/blender.exe"), reverse=True) if root.is_dir() else []
        if hits:
            return str(hits[0])
    return ""


def fixture_humanoid(blender: str, dst: str, run=None) -> None:
    import subprocess
    import tempfile
    from pathlib import Path

    run = run or subprocess.run
    with tempfile.TemporaryDirectory() as tmp:
        job = Path(tmp) / "fixture.py"
        job.write_text(FIXTURE_JOB, encoding="utf-8")
        r = run([blender, "-b", "--factory-startup", "--python", str(job), "--", dst], capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not Path(dst).is_file():
            raise RuntimeError("could not build the test humanoid: " + (r.stderr or r.stdout)[-400:])


JOBS = {"3d.rigging": ("rig", RIG_JOB), "3d.animation": ("walk", WALK_JOB)}
