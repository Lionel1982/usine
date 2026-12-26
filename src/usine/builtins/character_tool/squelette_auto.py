# -*- coding: utf-8 -*-
"""
SQUELETTE AUTOMATIQUE (sans Mixamo) : trouve les repères d'un personnage en T-pose / A-pose, comme les marqueurs
qu'on place à la main dans Mixamo (menton, poignets, coudes, genoux, aine), et en déduit un squelette aux NOMS Mixamo
(mixamorig:Hips, LeftArm, …) : les animations FBX de projets/mixamo s'y appliquent sans changement.

Module numpy pur (aucune dépendance) : utilisable dans Blender (squelette.py) et en Python normal (tests, aperçus).
Convention : coordonnées Blender, Z en haut, le personnage regarde -Y, sa GAUCHE est du côté +X.

Méthode :
  - silhouette de face (triangles échantillonnés, pas seulement les sommets : une figurine légère reste pleine)
  - mains = points les plus écartés ; on suit chaque bras vers le buste colonne par colonne : là où, sous le bras,
    la silhouette redescend jusqu'aux hanches, c'est l'aisselle -> épaule
  - aine = haut de l'espace entre les jambes (borné par les proportions, une jupe peut le cacher)
  - genoux, chevilles, menton, coudes, poignets : proportions humaines mesurées sur le personnage (épaule -> pieds),
    centrés sur la silhouette (de face) et sur l'épaisseur du corps à cette hauteur (de profil)
"""
import numpy as np

OS = ["Hips", "Spine", "Spine1", "Spine2", "Neck", "Head", "HeadTop_End",
      "LeftShoulder", "LeftArm", "LeftForeArm", "LeftHand", "LeftHandTip",
      "RightShoulder", "RightArm", "RightForeArm", "RightHand", "RightHandTip",
      "LeftUpLeg", "LeftLeg", "LeftFoot", "LeftToeBase", "LeftToe_End",
      "RightUpLeg", "RightLeg", "RightFoot", "RightToeBase", "RightToe_End"]
PARENT = {"Spine": "Hips", "Spine1": "Spine", "Spine2": "Spine1", "Neck": "Spine2", "Head": "Neck", "HeadTop_End": "Head"}
for _c in ("Left", "Right"):
    PARENT.update({_c + "Shoulder": "Spine2", _c + "Arm": _c + "Shoulder", _c + "ForeArm": _c + "Arm", _c + "Hand": _c + "ForeArm",
                   _c + "HandTip": _c + "Hand", _c + "UpLeg": "Hips", _c + "Leg": _c + "UpLeg", _c + "Foot": _c + "Leg",
                   _c + "ToeBase": _c + "Foot", _c + "Toe_End": _c + "ToeBase"})

def echantillonner(V, F, pas):
    """points sur les triangles (au moins un par cellule de taille « pas ») + les sommets"""
    if F is None or len(F) == 0: return V
    A, B, C = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    aire = np.linalg.norm(np.cross(B - A, C - A), axis=1) / 2
    n = np.minimum(200, np.ceil(aire / (pas * pas) * 3).astype(int))
    idx = np.repeat(np.arange(len(F)), n)
    if len(idx) > 6_000_000: idx = idx[np.random.default_rng(0).choice(len(idx), 6_000_000, replace=False)]
    r1, r2 = np.random.default_rng(1).random((2, len(idx)))
    s = np.sqrt(r1)
    P = A[idx] * (1 - s)[:, None] + B[idx] * (s * (1 - r2))[:, None] + C[idx] * (s * r2)[:, None]
    return np.concatenate([V, P])

def _fermer(M, r=1):
    def dil(X, r):
        Y = X.copy()
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1): Y |= np.roll(np.roll(X, dy, 0), dx, 1)
        return Y
    return ~dil(~dil(M, r), r)

def _morceaux(r, mini=1):
    r = np.concatenate([[False], r, [False]]); d = np.diff(r.astype(np.int8))
    return [(a, b - 1) for a, b in zip(np.where(d == 1)[0], np.where(d == -1)[0]) if b - a >= mini]

def reperes(V, F=None, res=400):
    """V : sommets (N, 3) ; F : triangles (M, 3) ou None. Renvoie {"os": {nom: (x, y, z)}, "marqueurs": {...}, "grille": {...}, "masque": M}"""
    V = np.asarray(V, float)
    z0, z1 = V[:, 2].min(), V[:, 2].max(); H = z1 - z0
    xa, xb = V[:, 0].min(), V[:, 0].max()
    s = max(H, xb - xa) / (res - 4)
    P = echantillonner(V, None if F is None else np.asarray(F), s * 0.7)
    W = int((xb - xa) / s) + 3; Hh = int(H / s) + 3
    i = ((P[:, 0] - xa) / s + 1).astype(int).clip(0, W - 1); j = ((P[:, 2] - z0) / s + 1).astype(int).clip(0, Hh - 1)
    M = np.zeros((Hh, W), bool); M[j, i] = True; M = _fermer(M, 1)          # M[j, i] : j = hauteur (0 = sol)
    X = lambda ii: xa + (ii - 1) * s; Z = lambda jj: z0 + (jj - 1) * s
    cx = (xa + xb) / 2; ic = int((cx - xa) / s + 1)

    # ---- mains : points les plus écartés de chaque côté, dans les 2/3 hauts du corps ----
    haut = M.copy(); haut[: int(Hh * 0.33)] = False
    cols = np.where(haut.any(0))[0]
    res_bras = {}
    for cote, sens in (("Left", 1), ("Right", -1)):
        ib = cols.max() if sens > 0 else cols.min()
        jb = int(np.mean(np.where(haut[:, ib])[0]))
        # on suit le bras vers le buste : centre du morceau de colonne qui contient le centre précédent
        ligne, epais, aisselle = [], [], None
        jc = jb
        span = abs(ib - ic)
        for ii in range(ib, ic, -sens):
            ms = _morceaux(M[:, ii])
            m = next((m for m in ms if m[0] - 2 <= jc <= m[1] + 2), None)
            if m is None: break
            e = m[1] - m[0] + 1
            # pas d'aisselle dans les 40 % extérieurs (main, doigts fins de 1 px : vu le 17/11, épaule, coude et poignet posés au bout des doigts)
            if len(epais) > 0.40 * span and e > 2.6 * np.median(epais[-12:]) and m[0] < jc - 1.5 * np.median(epais[-12:]):
                aisselle = ii; break          # la colonne descend d'un coup : on a atteint le flanc du buste
            ligne.append((ii, (m[0] + m[1]) / 2)); epais.append(e); jc = (m[0] + m[1]) / 2
        if aisselle is None: aisselle = ligne[-1][0] if ligne else ic
        e = float(np.median(epais[len(epais) // 3:])) if len(epais) > 3 else 0.05 * Hh       # épaisseur du bras, sans la main
        # garde-fou anatomique : l'aisselle est entre 7 % et 20 % de la hauteur du centre (sinon le suivi s'est perdu)
        if not (0.07 * Hh <= abs(aisselle - ic) <= 0.20 * Hh): aisselle = int(ic + sens * 0.11 * Hh)
        # épaule : un demi-bras à l'intérieur de l'aisselle, à la hauteur du centre du bras
        jj = ligne[-1][1] if ligne else jb
        epaule = np.array([X(aisselle - sens * 0.6 * e), Z(jj + 0.15 * e)])
        bout = np.array([X(ib), Z(jb)])
        res_bras[cote] = {"bout": bout, "epaule": epaule, "epais": e * s, "ligne": [(X(a), Z(b)) for a, b in ligne]}
    # le perso est redressé et symétrique (export_perso) : une épaule mal trouvée d'un côté (cheveux le long du bras) est corrigée par l'autre
    dx = (abs(res_bras["Left"]["epaule"][0] - cx) + abs(res_bras["Right"]["epaule"][0] - cx)) / 2
    for cote, sens in (("Left", 1), ("Right", -1)): res_bras[cote]["epaule"][0] = cx + sens * dx
    ze = (res_bras["Left"]["epaule"][1] + res_bras["Right"]["epaule"][1]) / 2      # hauteur des épaules
    Hs = ze - z0                                                                      # épaules -> pieds (fiable, chapeau exclu)

    # ---- bras : poignet et coude le long de la ligne du bras (proportions : bras 0,42 / avant-bras 0,33 / main 0,25) ----
    for cote, b in res_bras.items():
        L = np.linalg.norm(b["bout"] - b["epaule"])
        u = (b["bout"] - b["epaule"]) / max(L, 1e-9)
        b["poignet"] = b["epaule"] + u * L * 0.76
        b["coude"] = b["epaule"] + u * L * 0.42
        b["u"] = u

    # ---- jambes ----
    def centres(jj):
        ms = [m for m in _morceaux(M[jj]) if m[1] - m[0] >= 2]
        return ms
    # aine : en montant depuis les pieds, première rangée où il n'y a plus d'espace au centre ; bornée par les proportions
    aine_j = None
    for jj in range(int(0.08 * Hh), int((ze - z0) / s)):
        if M[jj, ic - 1: ic + 2].all():
            if all(M[k, ic] for k in range(jj, min(Hh, jj + 4))): aine_j = jj; break
    z_aine_prop = z0 + 0.60 * Hs
    z_aine = Z(aine_j) if aine_j is not None else z_aine_prop
    z_aine = float(np.clip(z_aine, z0 + 0.52 * Hs, z0 + 0.68 * Hs))
    z_genou, z_cheville = z0 + 0.33 * Hs, z0 + 0.055 * Hs
    # chaque jambe est SUIVIE depuis la cheville vers le haut (un lambeau de jupe ou de cape à côté ne la détourne pas)
    jambes = {}
    for cote, sg in (("Left", 1), ("Right", -1)):
        jj = int((z_cheville + 0.02 * Hs - z0) / s + 1)
        ms = [m for m in centres(jj) if (X((m[0] + m[1]) / 2) - cx) * sg > 0]
        if not ms: jambes[cote] = None; continue
        m = min(ms, key=lambda m: abs(X((m[0] + m[1]) / 2) - cx)); ic_ = (m[0] + m[1]) / 2; suivi = {jj: ic_}
        for k in range(jj + 1, int((z_aine - z0) / s + 1)):
            m = next((m for m in _morceaux(M[k]) if m[0] - 2 <= ic_ <= m[1] + 2), None)
            if m is None: break
            larg = m[1] - m[0]
            if larg > 0.22 * Hs / s: break                     # les deux jambes (ou la jupe) se rejoignent : on garde la dernière position
            ic_ = (m[0] + m[1]) / 2; suivi[k] = ic_
        jambes[cote] = suivi
    def x_jambe(z, cote):
        t = jambes.get(cote)
        if not t: return cx + (0.09 if cote == "Left" else -0.09) * Hs
        k = int((z - z0) / s + 1)
        if k in t: return X(t[k])
        kk = max(t) if k > max(t) else min(t)
        # au-dessus du suivi (jambes réunies) : on prolonge vers la hanche, à mi-chemin du centre
        return X(t[kk]) if k < kk else X(t[kk]) + (cx - X(t[kk])) * 0.15

    # ---- profondeur (Y) : milieu de l'épaisseur du corps près d'un point (x, z) ----
    def y_de(x, z, r):
        sel = (np.abs(V[:, 2] - z) < r) & (np.abs(V[:, 0] - x) < r)
        if sel.sum() < 5: sel = np.abs(V[:, 2] - z) < r
        if sel.sum() < 5: return float(np.median(V[:, 1]))
        y = V[sel, 1]; return float((y.min() + y.max()) / 2)
    r = 0.03 * Hs
    def p3(x, z, rr=None): return (float(x), y_de(x, z, rr or r), float(z))

    J = {}
    hx = cx
    J["Hips"] = p3(hx, z_aine + 0.06 * Hs, 0.06 * Hs)
    J["Neck"] = p3(hx, ze + 0.05 * Hs, 0.03 * Hs)
    for k, t in (("Spine", 0.22), ("Spine1", 0.48), ("Spine2", 0.74)):
        z = J["Hips"][2] + t * (J["Neck"][2] - J["Hips"][2]); J[k] = p3(hx, z, 0.05 * Hs)
    z_menton = ze + 0.13 * Hs
    J["Head"] = p3(hx, ze + 0.10 * Hs, 0.04 * Hs)
    J["HeadTop_End"] = (hx, J["Head"][1], float(min(z1, ze + 0.42 * Hs)))
    for cote in ("Left", "Right"):
        b = res_bras[cote]; sg = 1 if cote == "Left" else -1
        J[cote + "Shoulder"] = p3(hx + sg * 0.035 * Hs, b["epaule"][1] + 0.02 * Hs, 0.04 * Hs)
        J[cote + "Arm"] = p3(*b["epaule"], b["epais"])
        J[cote + "ForeArm"] = p3(*b["coude"], b["epais"])
        J[cote + "Hand"] = p3(*b["poignet"], b["epais"])
        J[cote + "HandTip"] = p3(*b["bout"], b["epais"])
        xh = x_jambe(z_aine - 0.04 * Hs, cote); xg = x_jambe(z_genou, cote); xc = x_jambe(z_cheville + 0.02 * Hs, cote)
        J[cote + "UpLeg"] = p3(xh, z_aine - 0.01 * Hs, 0.05 * Hs)
        J[cote + "Leg"] = p3(xg, z_genou, 0.035 * Hs)
        J[cote + "Foot"] = p3(xc, z_cheville, 0.03 * Hs)
        # orteils : vers l'avant (-Y) à partir de la cheville, au ras du sol
        pied = (np.abs(V[:, 0] - xc) < 0.06 * Hs) & (V[:, 2] < z0 + 0.06 * Hs)
        yav = float(V[pied, 1].min()) if pied.sum() > 5 else J[cote + "Foot"][1] - 0.1 * Hs
        J[cote + "ToeBase"] = (xc, J[cote + "Foot"][1] + 0.65 * (yav - J[cote + "Foot"][1]), z0 + 0.02 * Hs)
        J[cote + "Toe_End"] = (xc, yav, z0 + 0.02 * Hs)
    marqueurs = {"menton": (hx, z_menton), "aine": (hx, z_aine)}
    for cote, fr in (("Left", "gauche"), ("Right", "droit")):
        marqueurs["poignet_" + fr] = tuple(res_bras[cote]["poignet"]); marqueurs["coude_" + fr] = tuple(res_bras[cote]["coude"])
        marqueurs["genou_" + fr] = (J[cote + "Leg"][0], J[cote + "Leg"][2])
    info = {"aine_detectee": None if aine_j is None else round(float(Z(aine_j) - z0) / Hs, 3), "hauteur_epaules": round(float(Hs), 4),
            "epaisseur_bras": round(float(np.mean([b["epais"] for b in res_bras.values()])), 4)}
    return {"os": J, "marqueurs": marqueurs, "info": info, "grille": {"xa": float(xa), "z0": float(z0), "s": float(s)}, "masque": M}

def queue(J, nom):
    """bout (tail) de chaque os : le début de son enfant principal"""
    enfant = {"Hips": "Spine", "Spine": "Spine1", "Spine1": "Spine2", "Spine2": "Neck", "Neck": "Head", "Head": "HeadTop_End"}
    for c in ("Left", "Right"):
        enfant.update({c + "Shoulder": c + "Arm", c + "Arm": c + "ForeArm", c + "ForeArm": c + "Hand", c + "Hand": c + "HandTip",
                       c + "UpLeg": c + "Leg", c + "Leg": c + "Foot", c + "Foot": c + "ToeBase", c + "ToeBase": c + "Toe_End"})
    if nom in enfant: return J[enfant[nom]]
    p = np.array(J[nom]); q = np.array(J[PARENT[nom]]); d = p - q
    return tuple(p + d / max(np.linalg.norm(d), 1e-9) * 0.05 * np.linalg.norm(d) + (0, 0, 1e-4))

def apercu(R, chemin=None):
    """image RGB (numpy) : silhouette de face + os + marqueurs ; enregistrée en PNG si PIL est là"""
    M = R["masque"][::-1]; g = R["grille"]; Hh, W = M.shape
    im = np.where(M[..., None], np.array([150, 150, 160], np.uint8), np.array([245, 245, 245], np.uint8)).astype(np.uint8)
    def px(x, z): return int((x - g["xa"]) / g["s"] + 1), int(Hh - 1 - ((z - g["z0"]) / g["s"] + 1))
    def point(x, z, coul, r=3):
        i, j = px(x, z)
        im[max(0, j - r):j + r + 1, max(0, i - r):i + r + 1] = coul
    J = R["os"]
    for n, p in J.items():
        if n in PARENT:
            q = J[PARENT[n]]
            for t in np.linspace(0, 1, 40): point(q[0] + t * (p[0] - q[0]), q[2] + t * (p[2] - q[2]), (40, 90, 200), 0)
    for n, p in J.items(): point(p[0], p[2], (40, 90, 200), 2)
    for n, (x, z) in R["marqueurs"].items(): point(x, z, (230, 40, 40), 4)
    if chemin:
        from PIL import Image
        Image.fromarray(im).save(chemin)
    return im

def detecter_tete(V, F):
    """Calcule le centre de la tête à partir des sommets V et des triangles F."""
    V = np.asarray(V, float)
    z_min = V[:, 2].min()
    z_max = V[:, 2].max()
    height = z_max - z_min
    z_thr = z_max - 0.1 * height
    mask = V[:, 2] >= z_thr
    if not mask.any():
        raise ValueError("Aucun sommet ne dépasse le seuil de la tête")
    centre = V[mask].mean(axis=0)
    return tuple(centre.tolist())

def ajouter_rotation_tete(os, repere_tete):
    """Ajoute ou met à jour la clé 'rotation' de l'os 'Head'."""
    key = None
    if 'Head' in os:
        key = 'Head'
    elif 'head' in os:
        key = 'head'
    else:
        raise KeyError("Os 'Head' non trouvé")
    os[key]['rotation'] = repere_tete
