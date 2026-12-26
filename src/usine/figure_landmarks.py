"""Body landmarks of a figure, read from its mesh (24 décembre 2026).

Les gros plans du contrôle de l'Usine doivent cadrer sur ce que le maillage montre vraiment : les pieds en bas, la tête en
haut, la taille au milieu — pas sur des fractions fixes de la boîte englobante. Le 24/12, FIG01 v3b avait perdu sa tête et ses
pieds : 0,16 / 0,55 / 0,93 de sa boîte tombaient sur les genoux, les hanches et la poitrine.

Fonctions pures (aucune dépendance à Blender) : les tranches horizontales du maillage donnent un profil (z, largeur), et les
minima locaux de ce profil donnent la cheville, la taille et le cou.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

_MIN_BINS = 8


def slices(points: Iterable[tuple[float, float, float]], bins: int = 64) -> list[tuple[float, float]]:
    """(z du centre de la tranche, étendue horizontale max(largeur, profondeur)) pour chaque tranche du maillage."""
    pts = list(points)
    if not pts:
        return []
    zs = [p[2] for p in pts]
    z0, z1 = min(zs), max(zs)
    if z1 <= z0:
        return []
    h = z1 - z0
    inf = float("inf")
    boxes = [[inf, -inf, inf, -inf] for _ in range(bins)]
    for x, y, z in pts:
        i = min(bins - 1, max(0, int((z - z0) / h * bins)))
        b = boxes[i]
        if x < b[0]:
            b[0] = x
        if x > b[1]:
            b[1] = x
        if y < b[2]:
            b[2] = y
        if y > b[3]:
            b[3] = y
    out: list[tuple[float, float]] = []
    for i, b in enumerate(boxes):
        if b[0] == inf:
            continue
        out.append((z0 + (i + 0.5) * h / bins, max(b[1] - b[0], b[3] - b[2])))
    return out


def _lowest(profile: Sequence[tuple[float, float]], lo: float, hi: float) -> float | None:
    cand = [(e, z) for z, e in profile if lo <= z <= hi]
    if not cand:
        return None
    return min(cand)[1]


def body_landmarks(profile: Sequence[tuple[float, float]]) -> dict[str, float] | None:
    """Repères z d'une figurine debout : bottom, ankle (cheville), waist (taille), neck (cou), top.

    Le minimum d'étendue horizontale dans la bande basse donne la cheville, dans la bande médiane la taille, dans la bande
    haute le cou. None si le profil est trop plat pour dire quoi que ce soit (on garde alors le cadrage par fractions)."""
    prof = [(float(z), float(e)) for z, e in profile if e and e > 0]
    if len(prof) < _MIN_BINS:
        return None
    z0 = min(z for z, _ in prof)
    z1 = max(z for z, _ in prof)
    h = z1 - z0
    if h <= 0:
        return None
    ankle = _lowest(prof, z0 + 0.02 * h, z0 + 0.20 * h)
    waist = _lowest(prof, z0 + 0.50 * h, z0 + 0.75 * h)
    # 24/12 : le cou est le plus etroit des niveaux qui ont AU-DESSUS un niveau au moins aussi large (la tete) ; le sommet du
    # crane, plus etroit que le cou, n'en a pas (character : cou trouve a 0,97 h au lieu de 0,84 h, gros plans de tete coupes).
    band = [(e, z) for z, e in prof if z1 - 0.22 * h <= z <= z1 - 0.02 * h]
    neck_c = [(e, z) for e, z in band if max((e2 for z2, e2 in prof if z2 > z), default=0.0) >= e]
    neck = min(neck_c)[1] if neck_c else None
    if ankle is None or waist is None or neck is None:
        return None
    return {"bottom": z0, "ankle": ankle, "waist": waist, "neck": neck, "top": z1}


def closeup_rows(lm: dict[str, float], z0: float, h: float) -> list[tuple[str, float, float]]:
    """Cadrage des gros plans en FRACTIONS de la hauteur du maillage : (rang, centre, taille), mesur?s depuis z0 (le bas).

    24/12 (character, Hunyuan et Trellis2) : closeups_job.py rendait lo.z + centre * h avec des z ABSOLUS, donc des gros
    plans dans le vide (rang du bas blanc) des que le modele n'etait pas pose a z = 0 sur une hauteur de 1."""
    if h <= 0:
        raise ValueError("hauteur nulle")
    low_c = (lm["bottom"] + lm["ankle"]) / 2
    low_s = max(lm["ankle"] - lm["bottom"], 0.10 * h) * 2.2
    mid_c = lm["waist"] + 0.25 * (lm["neck"] - lm["waist"])
    mid_s = max(lm["neck"] - lm["waist"], 0.30 * h) * 1.9
    head_c = (lm["neck"] + lm["top"]) / 2
    head_s = max(lm["top"] - lm["neck"], 0.12 * h) * 1.7
    return [("low", (low_c - z0) / h, low_s / h), ("mid", (mid_c - z0) / h, mid_s / h), ("head", (head_c - z0) / h, head_s / h)]
