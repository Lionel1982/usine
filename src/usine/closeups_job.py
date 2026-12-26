"""Run by Blender (blender -b -P closeups_job.py -- model.glb out_prefix): close-ups of a figure, never imported by the factory.

Rows: lower body (feet, ankles, legs) from 5 angles, torso and arms (hands) from 4, head from 3. 24/12 (FIG01 v2): a figurine
with THREE shoes looked fine on a reduced four-angle sheet; only close-ups from the side show an extra foot.
"""
import math
import os
import sys

import bpy
from mathutils import Vector

_args = sys.argv[sys.argv.index("--") + 1:]
src, out = _args[:2]
clay = "clay" in _args[2:]  # 26/12 : version « argile » (gris uni) pour juger la FORME sans la peinture
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
sc = bpy.context.scene
objs = [o for o in sc.objects if o.type == "MESH"]
pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
h = hi.z - lo.z
cam = bpy.data.cameras.new("c")
cam.type = "ORTHO"
co = bpy.data.objects.new("c", cam)
sc.collection.objects.link(co)
sc.camera = co
sc.render.engine = "BLENDER_WORKBENCH"
sc.render.resolution_x = sc.render.resolution_y = 360
sc.display.shading.light = "STUDIO"
sc.display.shading.color_type = "SINGLE" if clay else "TEXTURE"
if clay:
    sc.display.shading.single_color = (0.78, 0.78, 0.78)
sc.view_settings.view_transform = "Standard"
sc.world = bpy.data.worlds.new("w")
sc.world.color = (0.93, 0.93, 0.94)
# 24/12: cadrage PAR REPÈRES DU CORPS (pieds en bas, taille au milieu, tête en haut) lus dans le maillage — pas des fractions
# fixes de la boîte englobante : sur FIG01 v3b (tête et pieds perdus) 0,16/0,55/0,93 tombaient sur genoux, hanches, poitrine.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from figure_landmarks import body_landmarks, slices

    pts_all = []
    for o in objs:
        mw = o.matrix_world
        pts_all.extend((mw @ v.co).to_tuple() for v in o.data.vertices)
    lm = body_landmarks(slices(pts_all))
except Exception:  # jamais bloquer un rendu sur l'analyse du maillage
    lm = None
if lm:
    from figure_landmarks import closeup_rows

    fr = {n: (c, s) for n, c, s in closeup_rows(lm, lo.z, h)}
    rows = (("low", *fr["low"], (0, 60, 90, 180, 270)), ("mid", *fr["mid"], (0, 90, 180, 270)), ("head", *fr["head"], (0, 90, 180)))
else:
    rows = (("low", 0.16, 0.34, (0, 60, 90, 180, 270)), ("mid", 0.55, 0.5, (0, 90, 180, 270)), ("head", 0.93, 0.22, (0, 90, 180)))
for name, centre, scale, azimuths in rows:
    c = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z + centre * h))
    cam.ortho_scale = scale * h
    for i, az in enumerate(azimuths):
        th = math.radians(az)
        co.location = c + Vector((3 * h * math.sin(th), -3 * h * math.cos(th), 0))
        co.rotation_euler = (math.pi / 2, 0, th)
        sc.render.filepath = f"{out}_{name}_{i}.png"
        bpy.ops.render.render(write_still=True)
# 26/12 (the owner): zone sombre sous le menton, jamais vue des quatre vues horizontales. Rangee "chin" : la tete vue d'en bas (contre-plongee).
hc, hs = next(((c, s) for n, c, s, _ in rows if n == "head"), (0.93, 0.22))
c = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z + hc * h))
cam.ortho_scale = hs * h
for i, (az, el) in enumerate(((0, -45), (40, -45), (0, -65))):
    th, e = math.radians(az), math.radians(el)
    d = 3 * h
    co.location = c + Vector((d * math.cos(e) * math.sin(th), -d * math.cos(e) * math.cos(th), d * math.sin(-e) * -1))
    co.rotation_euler = (math.pi / 2 - e, 0, th)
    sc.render.filepath = f"{out}_chin_{i}.png"
    bpy.ops.render.render(write_still=True)
