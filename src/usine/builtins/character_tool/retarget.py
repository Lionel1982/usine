# -*- coding: utf-8 -*-
"""Module Blender partagé : reprise de mouvement Mixamo -> squelette du perso, choix des images clés, cadrage.
Méthode validée le 16/11 : chaque os prend la ROTATION MONDIALE de son os source, relative aux repos des deux squelettes."""
import bpy, os, math
from mathutils import Matrix, Vector

def court(n): return n.split(":")[-1].split("|")[-1]

def importer(fbx):
    avant = set(bpy.data.objects); bpy.ops.import_scene.fbx(filepath=fbx, automatic_bone_orientation=False)
    return [o for o in bpy.data.objects if o not in avant]

def charger_source(mix, nom):
    f = os.path.join(mix, nom.replace("_", " ") + ".fbx")
    if not os.path.exists(f): f = os.path.join(mix, nom + ".fbx")
    if not os.path.exists(f): raise FileNotFoundError("FBX introuvable : " + nom)
    new = importer(f); a2 = next(o for o in new if o.type == "ARMATURE")
    for o in new:
        if o.type == "MESH": o.hide_render = True; o.hide_viewport = True
    return a2, new

def supprimer(objs):
    for o in objs:
        try: bpy.data.objects.remove(o, do_unlink=True)
        except Exception: pass

def correspondances(TGT, a2):
    S = {court(b.name): b for b in a2.pose.bones}
    shin = "RightShin" in S or "LeftShin" in S
    regle = {"Hips": ["Hips", "Pelvis"], "Spine": ["Spine"], "Spine1": ["Spine1"], "Spine2": ["Spine2"], "Neck": ["Neck", "Neck1"], "Head": ["Head"]}
    for c in ("Left", "Right"):
        regle.update({c + "Shoulder": [c + "Shoulder", c + "Clavicle"], c + "Arm": [c + "Arm", c + "UpperArm"], c + "ForeArm": [c + "ForeArm", c + "LowerArm"],
                      c + "Hand": [c + "Hand"], c + "UpLeg": ([c + "Leg"] if shin else [c + "UpLeg"]) + [c + "Thigh"],
                      c + "Leg": ([c + "Shin"] if shin else [c + "Leg"]) + [c + "Calf"], c + "Foot": [c + "Foot"], c + "ToeBase": [c + "ToeBase", c + "Toe"]})
    m = {}
    for t, cands in regle.items():
        if t in TGT:
            s_ = next((S[x] for x in cands if x in S), None)
            if s_: m[t] = s_
    return m

def preparer(arm, a2):
    TGT = {court(b.name): b for b in arm.pose.bones}
    M = correspondances(TGT, a2)
    W1, W2 = arm.matrix_world, a2.matrix_world
    rest_t = {k: (W1 @ b.bone.matrix_local).to_quaternion() for k, b in TGT.items()}
    rest_s = {k: (W2 @ sb.bone.matrix_local).to_quaternion() for k, sb in M.items()}
    hb_t, hb_s = TGT.get("Hips"), M.get("Hips")
    h_t = (W1 @ hb_t.bone.head_local).z if hb_t else 1; h_s = (W2 @ hb_s.bone.head_local).z if hb_s else 1
    ordre = []
    def _o(b):
        ordre.append(b)
        for c in b.children: _o(c)
    for b in arm.pose.bones:
        if b.parent is None: _o(b)
    return {"M": M, "rest_t": rest_t, "rest_s": rest_s, "k": h_t / max(1e-6, h_s), "TGT": TGT, "ORDRE": ordre}

def poser(sc, arm, a2, P, f):
    sc.frame_set(f)
    W1, W2 = arm.matrix_world, a2.matrix_world
    W1r = W1.to_quaternion(); W1i = W1.inverted()
    pose = {}
    for b in P["ORDRE"]:
        k = court(b.name); rl = b.bone.matrix_local
        base = pose[b.parent.name] @ (b.parent.bone.matrix_local.inverted() @ rl) if b.parent else rl.copy()
        if k in P["M"]:
            sb = P["M"][k]
            q_now = (W2 @ sb.matrix).to_quaternion()
            q = W1r.inverted() @ (q_now @ P["rest_s"][k].inverted() @ P["rest_t"][k])
            pos = base.to_translation()
            if k == "Hips":   # sur place : seul le mouvement vertical des hanches, à l'échelle du perso
                dz = (W2 @ sb.head).z - (W2 @ sb.bone.head_local).z
                pos = W1i @ ((W1 @ pos) + Vector((0, 0, dz * P["k"])))
            Pm = Matrix.LocRotScale(pos, q, Vector((1, 1, 1)))
        else: Pm = base
        pose[b.name] = Pm
        par = pose[b.parent.name] @ (b.parent.bone.matrix_local.inverted() @ rl) if b.parent else rl
        b.matrix_basis = par.inverted() @ Pm
    bpy.context.view_layer.update()

def plage(a2):
    act = a2.animation_data.action; return int(act.frame_range[0]), int(act.frame_range[1])

def images_cles(sc, a2, P, n, f0, f1, pas=1):
    """l'image la plus éloignée du départ (impact / sommet) + les images les plus différentes entre elles"""
    cles = [k for k in ("LeftHand", "RightHand", "LeftFoot", "RightFoot", "Head") if k in P["M"]]
    W2 = a2.matrix_world; traj = {}
    for f in range(f0, f1 + 1, pas):     # pas > 1 : images tenues (une image sur `pas`)
        sc.frame_set(f); traj[f] = [W2 @ P["M"][k].head for k in cles]
    dist = lambda a, b: sum((x - y).length for x, y in zip(traj[a], traj[b]))
    ext = max(traj, key=lambda f: dist(f, f0))
    if n == 1: return [ext], ext, dist(ext, f0)
    sel = [f0, ext]
    while len(sel) < n: sel.append(max((f for f in traj if f not in sel), key=lambda f: min(dist(f, g) for g in sel)))
    return sorted(sel), ext, dist(ext, f0)

def points(objs, dg=None, pas=3000):
    dg = dg or bpy.context.evaluated_depsgraph_get(); pts = []
    for o in objs:
        ev = o.evaluated_get(dg); M_ = ev.matrix_world; vs = ev.data.vertices
        pts += [M_ @ vs[i].co for i in range(0, len(vs), max(1, len(vs) // pas))]
    return pts

def cadrer(cam, pts, yaw, marge=1.15, tilt=0.0):
    """caméra orthographique de trois-quarts (yaw°) autour du perso Mixamo (qui regarde -Y), tournée vers la droite de l'image"""
    zmin = min(p.z for p in pts); zmax = max(p.z for p in pts)
    xc = (min(p.x for p in pts) + max(p.x for p in pts)) / 2; yc = (min(p.y for p in pts) + max(p.y for p in pts)) / 2
    taille = max(zmax - zmin, max(p.x for p in pts) - min(p.x for p in pts), max(p.y for p in pts) - min(p.y for p in pts)) * marge
    cam.data.type = "ORTHO"; cam.data.ortho_scale = taille; d = taille * 10; th = math.radians(yaw)
    cam.location = (xc - d * math.cos(th), yc - d * math.sin(th), (zmin + zmax) / 2 + d * math.sin(math.radians(tilt)))
    cam.rotation_euler = (math.radians(90 - tilt), 0, math.radians(yaw - 90)); cam.data.clip_end = d * 3
    return zmax - zmin, taille
