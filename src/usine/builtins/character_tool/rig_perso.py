# -*- coding: utf-8 -*-
"""
ÉTAPE 3 — SQUELETTE (Blender) : on pose le squelette sur la FIGURINE PEINTE et on vérifie qu'elle se déforme bien.
  - squelette : AUTOMATIQUE par défaut (squelette_auto.py : menton, poignets, coudes, genoux, aine trouvés sur la figurine,
    os aux noms Mixamo) ; celui de Mixamo (<perso>_rig.fbx, recalé sur la figurine) seulement avec RIG=mixamo
    -> 3d/squelette/reperes.png : la figurine de face avec les os et les marqueurs, pour vérifier d'un coup d'œil
  - réglages itérables (squelette.json) : position des genoux / coudes / hanches / épaules, en % de la hauteur
  - poids de peau calculés automatiquement par Blender (« Automatic Weights ») sur la figurine
  - poses de test : accroupi, coup de pied haut, bras levés, torsion, fente, garde -> rendus + MESURES de déformation
    (étirement des arêtes, faces retournées, écrasement du genou / de l'épaule)
  blender -b --factory-startup -P rig_perso.py -- <nom> [reglages.json]   (env : FIGURINE_GLB, OUT_DIR, MIXAMO_DIR)
Sortie : <OUT_DIR>/<nom>_rigge.blend + <OUT_DIR>/squelette/test_<pose>.png + mesures.json
Reprise de Creation Studio (26/12) : seuls les chemins changent, le calcul est celui du Studio.
"""
import bpy, os, sys, json, math, time
import numpy as np
from mathutils import Vector, Matrix
argv = sys.argv[sys.argv.index("--") + 1:]; PERSO = argv[0]
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
D3 = os.environ["OUT_DIR"]; SQ = os.path.join(D3, "squelette"); os.makedirs(SQ, exist_ok=True)
MIX = os.environ.get("MIXAMO_DIR", "")
REG = json.load(open(argv[1], encoding="utf-8")) if len(argv) > 1 and os.path.exists(argv[1]) else {}
def log(m): print("[squelette] " + m, flush=True)
import retarget as RT
t0 = time.time()

# ---------- figurine peinte (couleurs de sommets) ----------
bpy.ops.wm.read_factory_settings(use_empty=True)
# FIGURINE_GLB : figurine imposée (la chaîne directe donne <perso>_rig_source.glb : légère, redressée de face, couleurs par sommet)
fig_f = os.environ.get("FIGURINE_GLB")
if not fig_f: sys.exit("[ERREUR] FIGURINE_GLB manquant")
bpy.ops.import_scene.gltf(filepath=fig_f)
fig = max([o for o in bpy.context.scene.objects if o.type == "MESH"], key=lambda o: len(o.data.vertices)); fig.name = "figurine"; fig.parent = None
for o in bpy.context.scene.objects: o.select_set(o is fig)
bpy.context.view_layer.objects.active = fig; bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
log(f"figurine : {os.path.basename(fig_f)}, {len(fig.data.polygons)} faces")

def bb(o):
    P = [o.matrix_world @ v.co for v in o.data.vertices]
    return Vector((min(p.x for p in P), min(p.y for p in P), min(p.z for p in P))), Vector((max(p.x for p in P), max(p.y for p in P), max(p.z for p in P)))
f0, f1 = bb(fig); Hf = f1.z - f0.z
RIG = os.environ.get("RIG", "auto").lower()
if RIG == "mixamo" and not os.path.exists(os.path.join(D3, PERSO + "_rig.fbx")): log("pas de squelette Mixamo : squelette automatique"); RIG = "auto"

def armature_auto(fig):
    """squelette posé par squelette_auto (repères trouvés sur la figurine), noms Mixamo"""
    import squelette_auto as SA
    me = fig.data; V = np.zeros(len(me.vertices) * 3); me.vertices.foreach_get("co", V); V = V.reshape(-1, 3)
    me.calc_loop_triangles(); T = np.zeros(len(me.loop_triangles) * 3, dtype=np.int64); me.loop_triangles.foreach_get("vertices", T)
    R = SA.reperes(V, T.reshape(-1, 3)); J = R["os"]
    ad = bpy.data.armatures.new("rig"); arm = bpy.data.objects.new("rig", ad); bpy.context.scene.collection.objects.link(arm)
    for o in bpy.context.scene.objects: o.select_set(o is arm)
    bpy.context.view_layer.objects.active = arm; bpy.ops.object.mode_set(mode="EDIT")
    EB = {}
    for n in SA.OS:
        if n.endswith("HandTip"): continue
        b = ad.edit_bones.new("mixamorig:" + n); b.head = Vector(J[n])
        t = Vector(J[n.replace("Hand", "HandTip")]) if n.endswith("Hand") else Vector(SA.queue(J, n))
        if (t - b.head).length < 0.01 * Hf: t = b.head + Vector((0, 0, 0.03 * Hf))
        b.tail = t; EB[n] = b
    for n, b in EB.items():
        if n in SA.PARENT and SA.PARENT[n] in EB: b.parent = EB[SA.PARENT[n]]
    bpy.ops.object.mode_set(mode="OBJECT")
    # aperçu : silhouette + os + marqueurs (PNG écrit par Blender, sans PIL)
    im = SA.apercu(R); h, w, _ = im.shape
    bi = bpy.data.images.new("reperes", w, h); px = np.ones((h, w, 4), np.float32); px[..., :3] = im[::-1] / 255.0
    bi.pixels.foreach_set(px.ravel()); bi.filepath_raw = os.path.join(SQ, "reperes.png"); bi.file_format = "PNG"; bi.save()
    json.dump({"marqueurs": {k: [round(float(c), 4) for c in v] for k, v in R["marqueurs"].items()}, "os": {k: [round(float(c), 4) for c in v] for k, v in J.items()},
               "info": {k: (float(v) if v is not None else None) for k, v in R["info"].items()}}, open(os.path.join(SQ, "reperes.json"), "w"), indent=1)
    log(f"squelette automatique : {len(EB)} os, aine à {R['info']['aine_detectee']} de la hauteur des épaules (détectée), aperçu squelette/reperes.png")
    return arm

if RIG == "auto":
    arm = armature_auto(fig)
else:
  # ---------- squelette Mixamo, recalé sur la figurine ----------
  objs = RT.importer(os.path.join(D3, PERSO + "_rig.fbx"))
  arm = next(o for o in objs if o.type == "ARMATURE")
  for o in objs:
    if o.type == "MESH": bpy.data.objects.remove(o, do_unlink=True)
  # squelette au repos : boîte des os
  bpy.context.view_layer.objects.active = arm; arm.data.pose_position = "REST"; bpy.context.view_layer.update()
  heads = [arm.matrix_world @ b.head_local for b in arm.data.bones] + [arm.matrix_world @ b.tail_local for b in arm.data.bones]
  a0 = Vector((min(p.x for p in heads), min(p.y for p in heads), min(p.z for p in heads))); a1 = Vector((max(p.x for p in heads), max(p.y for p in heads), max(p.z for p in heads)))
  k = Hf / max(1e-6, (a1.z - a0.z)); arm.scale = arm.scale * k; bpy.context.view_layer.update()
  # recalage : pieds du squelette sur le sol de la figurine, centre horizontal sur celui de la figurine
  heads = [arm.matrix_world @ b.head_local for b in arm.data.bones] + [arm.matrix_world @ b.tail_local for b in arm.data.bones]
  cx = (min(p.x for p in heads) + max(p.x for p in heads)) / 2; cy = (min(p.y for p in heads) + max(p.y for p in heads)) / 2; z0 = min(p.z for p in heads)
  arm.location += Vector(((f0.x + f1.x) / 2 - cx, (f0.y + f1.y) / 2 - cy, f0.z - z0)); bpy.context.view_layer.update()
  log(f"squelette recalé : échelle ×{k:.3f}")
  bpy.ops.object.select_all(action="DESELECT"); arm.select_set(True); bpy.context.view_layer.objects.active = arm
  bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# ---------- réglages des articulations (itérés par l'atelier) ----------
# REG = {"genou_z": 0.0, "genou_x": 0.0, "coude_x": 0.0, "hanche_z": 0.0, "epaule_z": 0.0}  en fraction de la hauteur
bpy.ops.object.mode_set(mode="EDIT"); E = arm.data.edit_bones
def deplacer(nom, dv):
    for c in ("Left", "Right"):
        b = next((x for x in E if RT.court(x.name) == c + nom), None)
        if not b: continue
        s_ = -1 if c == "Left" else 1
        d = Vector((dv[0] * s_ * Hf, dv[1] * Hf, dv[2] * Hf)); b.head += d
        par = b.parent
        if par and (par.tail - b.head).length < 0.05 * Hf: par.tail = b.head.copy()
for nom, cle in (("Leg", "genou"), ("ForeArm", "coude"), ("UpLeg", "hanche"), ("Arm", "epaule")):
    dv = (REG.get(cle + "_x", 0.0), REG.get(cle + "_y", 0.0), REG.get(cle + "_z", 0.0))
    if any(dv): deplacer(nom, dv); log(f"réglage {cle} : {dv}")
bpy.ops.object.mode_set(mode="OBJECT"); arm.data.pose_position = "POSE"

# ---------- peau : poids automatiques ----------
bpy.ops.object.select_all(action="DESELECT"); fig.select_set(True); arm.select_set(True); bpy.context.view_layer.objects.active = arm
try:
    bpy.ops.object.parent_set(type="ARMATURE_AUTO"); log("poids automatiques calculés")
except Exception as e:
    log(f"poids automatiques en échec ({e}) → enveloppes"); bpy.ops.object.parent_set(type="ARMATURE_ENVELOPE")
vides = sum(1 for v in fig.data.vertices if not v.groups)
if vides > 0.02 * len(fig.data.vertices):
    # Blender échoue SANS le dire (« Bone Heat Weighting: failed ») sur une figurine en plusieurs morceaux (chapeau, mèches,
    # lambeaux) : on calcule les poids sur une copie REMAILLÉE d'un seul tenant, puis on les transfère sur la figurine
    log(f"poids automatiques incomplets ({vides / len(fig.data.vertices) * 100:.0f} % de sommets sans os) → copie remaillée + transfert")
    px = fig.copy(); px.data = fig.data.copy(); px.name = "proxy"; bpy.context.scene.collection.objects.link(px)
    for m in list(px.modifiers): px.modifiers.remove(m)
    px.vertex_groups.clear(); px.parent = None
    for o in bpy.context.scene.objects: o.select_set(o is px)
    bpy.context.view_layer.objects.active = px
    rm = px.modifiers.new("remaille", "REMESH"); rm.mode = "VOXEL"; rm.voxel_size = Hf / 160; bpy.ops.object.modifier_apply(modifier=rm.name)
    bpy.ops.object.select_all(action="DESELECT"); px.select_set(True); arm.select_set(True); bpy.context.view_layer.objects.active = arm
    bpy.ops.object.parent_set(type="ARMATURE_AUTO")
    pv = sum(1 for v in px.data.vertices if not v.groups); log(f"copie remaillée : {len(px.data.vertices)} sommets, {pv / max(1, len(px.data.vertices)) * 100:.1f} % sans os")
    for g in px.vertex_groups:
        if g.name not in fig.vertex_groups: fig.vertex_groups.new(name=g.name)
    for o in bpy.context.scene.objects: o.select_set(o is fig)
    bpy.context.view_layer.objects.active = fig
    dt = fig.modifiers.new("transfert", "DATA_TRANSFER"); dt.object = px; dt.use_vert_data = True; dt.data_types_verts = {"VGROUP_WEIGHTS"}
    dt.vert_mapping = "POLYINTERP_NEAREST"; dt.layers_vgroup_select_src = "ALL"; dt.layers_vgroup_select_dst = "NAME"
    bpy.ops.object.modifier_move_to_index(modifier=dt.name, index=0); bpy.ops.object.modifier_apply(modifier=dt.name)
    bpy.data.objects.remove(px, do_unlink=True)
    if not any(m.type == "ARMATURE" for m in fig.modifiers):
        am = fig.modifiers.new("squelette", "ARMATURE"); am.object = arm
    fig.parent = arm
    vides = sum(1 for v in fig.data.vertices if not v.groups)
log(f"sommets sans os : {vides} ({vides / len(fig.data.vertices) * 100:.1f} %)")

# ---------- rendu ----------
sc = bpy.context.scene
sc.render.engine = "BLENDER_WORKBENCH"; sc.display.shading.light = "STUDIO"; sc.display.shading.color_type = "VERTEX"
wd = bpy.data.worlds.new("w"); sc.world = wd; wd.color = (0.27, 0.27, 0.31); sc.view_settings.view_transform = "Standard"
sc.render.resolution_x = sc.render.resolution_y = 640; sc.render.image_settings.file_format = "PNG"
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam")); sc.collection.objects.link(cam); sc.camera = cam
ed = np.zeros(len(fig.data.edges) * 2, dtype=np.int64); fig.data.edges.foreach_get("vertices", ed); ed = ed.reshape(-1, 2)
def coords():
    dg = bpy.context.evaluated_depsgraph_get(); ev = fig.evaluated_get(dg); m = ev.to_mesh()
    c = np.zeros(len(m.vertices) * 3); m.vertices.foreach_get("co", c); ev.to_mesh_clear(); return c.reshape(-1, 3)
repos = coords(); L0 = np.linalg.norm(repos[ed[:, 0]] - repos[ed[:, 1]], axis=1)
# arêtes de longueur nulle (sommets doublés aux coutures du .glb) : exclues, sinon elles comptent « écrasées » sans aucun mouvement
ed = ed[L0 > 1e-5 * Hf]; L0 = L0[L0 > 1e-5 * Hf]
def mesurer():
    c = coords(); L = np.linalg.norm(c[ed[:, 0]] - c[ed[:, 1]], axis=1); r = L / L0
    return {"etire_max": round(float(np.percentile(r, 99.9)), 2), "ecrase": round(float((r < 0.35).mean() * 100), 2), "etire": round(float((r > 2.5).mean() * 100), 2)}

# poses de test : (nom, FBX, image) — image = sommet du mouvement (choisie automatiquement)
TESTS = [("garde", "boxing_stance_footwork"), ("accroupi", "crouch_idle"), ("coup_pied_haut", "tkd_roundhouse_high"),
         ("bras_leves", "cheer_arms_raised"), ("torsion", "spin_attack_360"), ("fente", "leap_attack_overhead"), ("genou", "knee_strike")]
res = {}
for nom, fbx in (TESTS if os.path.isdir(MIX) else []):
    try: a2, src = RT.charger_source(MIX, fbx)
    except FileNotFoundError: log(f"{nom} : FBX {fbx} absent, sauté"); continue
    P_ = RT.preparer(arm, a2); fa, fb = RT.plage(a2)
    _, ext, amp = RT.images_cles(sc, a2, P_, 1, fa, fb)
    RT.poser(sc, arm, a2, P_, ext)
    m = mesurer(); pts = RT.points([fig])
    imgs = []
    for k_, yaw in enumerate((30, 90)):
        RT.cadrer(cam, pts, yaw); sc.render.filepath = os.path.join(SQ, f"test_{nom}_{k_}.png"); bpy.ops.render.render(write_still=True); imgs.append(os.path.basename(sc.render.filepath))
    res[nom] = {**m, "fbx": fbx, "image": ext, "images": imgs}
    log(f"{nom} ({fbx}, image {ext}) : arêtes étirées {m['etire']} %, écrasées {m['ecrase']} %, étirement max ×{m['etire_max']}")
    RT.supprimer(src)
for b in arm.pose.bones: b.matrix_basis = Matrix()
bpy.context.view_layer.update()
score = max(0.0, 10 - sum(r["etire"] * 2 + r["ecrase"] * 3 + max(0, r["etire_max"] - 3) for r in res.values()) / max(1, len(res)))
json.dump({"le": time.strftime("%Y-%m-%d %H:%M"), "squelette": RIG, "reglages": REG, "sans_os_pct": round(vides / len(fig.data.vertices) * 100, 2), "tests": res, "score_mesure": round(score, 1)},
          open(os.path.join(SQ, "mesures.json"), "w"), indent=1)
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(D3, PERSO + "_rigge.blend"))
log(f"SCORE MESURÉ {score:.1f}/10 — {PERSO}_rigge.blend — {round(time.time() - t0)} s")
log("TERMINE")
