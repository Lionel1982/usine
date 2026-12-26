
"""24/12 (FIG01 v3b): les gros plans cadraient sur des fractions de la boîte englobante (genoux, hanches, poitrine) au lieu des
pieds, de la taille et de la tête. Ce qui est testé : les repères lus sur le profil du maillage."""

from __future__ import annotations

from usine import figure_landmarks as FL


def _profile():
    # un personnage debout : pieds 0-0,07 · cheville 0,07-0,13 · jambes · hanches · taille 0,56-0,72 · poitrine · épaules
    # 0,86-0,93 · cou 0,93-0,96 · tête 0,96-1,0 (étendue horizontale de chaque pièce)
    pieces = [(0.0, 0.07, 0.26), (0.07, 0.13, 0.11), (0.13, 0.46, 0.20), (0.46, 0.56, 0.33), (0.56, 0.72, 0.20),
              (0.72, 0.86, 0.31), (0.86, 0.93, 0.42), (0.93, 0.96, 0.08), (0.96, 1.0, 0.17)]
    pts = []
    for z0, z1, e in pieces:
        for i in range(20):
            z = z0 + (z1 - z0) * i / 19
            pts += [(e / 2, 0.0, z), (-e / 2, 0.0, z)]
    return FL.slices(pts, 72)


def test_the_landmarks_are_the_ankle_the_waist_and_the_neck():
    lm = FL.body_landmarks(_profile())
    assert lm is not None
    assert 0.07 <= lm["ankle"] <= 0.15
    assert 0.56 <= lm["waist"] <= 0.72
    assert 0.91 <= lm["neck"] <= 0.98
    assert lm["bottom"] <= 0.02 and abs(lm["top"] - 1.0) <= 0.02


def test_an_empty_or_flat_profile_gives_no_landmark():
    assert FL.slices([]) == []
    assert FL.body_landmarks([]) is None
    assert FL.body_landmarks([(0.5, 0.0), (0.5, 1.0)]) is None


def test_a_profile_without_a_band_has_no_landmark():
    prof = [(0.01 * i, 0.2) for i in range(50)]  # cylindre : pas de minimum local identifiable
    lm = FL.body_landmarks(prof)
    assert lm is None or lm["ankle"] <= 0.12


def test_closeup_rows_are_fractions_of_the_height_wherever_the_model_stands():
    """24/12 : un modele pose entre z = -0,98 et 0,98 (glTF de Hunyuan) donnait un rang du bas blanc : cadrage en z absolus."""
    from usine.figure_landmarks import closeup_rows

    for z0, h in ((0.0, 1.0), (-0.979, 1.964), (12.0, 200.0)):
        lm = {"bottom": z0, "ankle": z0 + 0.06 * h, "waist": z0 + 0.58 * h, "neck": z0 + 0.84 * h, "top": z0 + h}
        rows = {n: (c, s) for n, c, s in closeup_rows(lm, z0, h)}
        assert 0.0 < rows["low"][0] < 0.12 and 0.40 < rows["mid"][0] < 0.80 and 0.85 < rows["head"][0] < 1.0
        assert all(0.1 < s < 0.7 for _, s in rows.values())
