# -*- coding: utf-8 -*-
"""
mesures_audio.py - mesures de l'agent 'analyste-audio' (v0.2). numpy uniquement.

Domaine exclusif : MESURER. Fonctions pures, testables sur des signaux synthetiques.

Conventions (toutes ecrites dans le JSON pour etre auditables) :
- Bandes : graves < 250 Hz | mediums 250-4000 Hz | aigus >= 4000 Hz  (frontieres de DEPART, a calibrer).
- Activite : fenetres de 50 ms ; une fenetre est ACTIVE si son RMS depasse
      seuil = max(SEUIL_RELATIF * pic_des_RMS_fenetres_du_stem, PLANCHER_ABSOLU)
  SEUIL_RELATIF = 0.02 (soit -34 dB sous le pic du stem), PLANCHER_ABSOLU = 10**(-60/20) (-60 dBFS).
  Le seuil est relatif AU STEM LUI-MEME (ne depend pas des autres stems).
- Silence : intervalle continu de fenetres inactives, duree >= 0.3 s. Aucun plafond sur le nombre.
- Classification prudente : 'unknown' par defaut.
"""
import numpy as np

FENETRE_S = 0.05
SEUIL_RELATIF = 0.02
PLANCHER_ABSOLU = 10 ** (-60 / 20)
SILENCE_MIN_S = 0.3
BANDES_HZ = {"graves": (0.0, 250.0), "mediums": (250.0, 4000.0), "aigus": (4000.0, None)}
# Classification : taux d'activite (part des fenetres actives)
ACTIF_MIN = 0.60     # >= : 'present'
ABSENT_MAX = 0.05    # <= : 'absent'
DUREE_MIN_CLASSER_S = 5.0   # en dessous, on ne conclut pas


def vers_mono(a):
    a = np.asarray(a, dtype=np.float64)
    return a if a.ndim == 1 else a.mean(axis=1)


def rms_fenetres(x, sr, fenetre_s=FENETRE_S):
    n = max(1, int(round(sr * fenetre_s)))
    nb = len(x) // n
    if nb == 0:
        return np.zeros(0), n
    blocs = x[: nb * n].reshape(nb, n)
    return np.sqrt((blocs ** 2).mean(axis=1)), n


def seuil_activite(rms_f):
    pic = float(rms_f.max()) if rms_f.size else 0.0
    return max(SEUIL_RELATIF * pic, PLANCHER_ABSOLU), pic


def energie_par_bandes(x, sr):
    """Part de puissance dans chaque bande (somme = 1.0), par FFT globale par blocs de 1 s (memoire bornee)."""
    n = int(sr)
    tot = {k: 0.0 for k in BANDES_HZ}
    nb = len(x) // n
    if nb == 0:
        return {k: None for k in BANDES_HZ}
    fr = np.fft.rfftfreq(n, 1.0 / sr)
    fen = np.hanning(n)
    for i in range(nb):
        sp = np.abs(np.fft.rfft(x[i * n:(i + 1) * n] * fen)) ** 2
        for k, (a, b) in BANDES_HZ.items():
            sel = (fr >= a) if b is None else ((fr >= a) & (fr < b))
            tot[k] += float(sp[sel].sum())
    s = sum(tot.values())
    if s <= 0:
        return {k: 0.0 for k in BANDES_HZ}
    return {k: round(v / s, 4) for k, v in tot.items()}


def activite_et_silences(x, sr):
    rf, n = rms_fenetres(x, sr)
    if rf.size == 0:
        return {"taux_activite": None, "seuil_rms": None, "pic_rms_fenetre": None, "nb_silences": 0,
                "duree_silences_s": 0.0, "silences": [], "duree_s": round(len(x) / sr, 3)}
    seuil, pic = seuil_activite(rf)
    actif = rf > seuil
    pas = n / sr
    silences, debut = [], None
    for i, a in enumerate(actif):
        if not a and debut is None:
            debut = i
        if a and debut is not None:
            if (i - debut) * pas >= SILENCE_MIN_S:
                silences.append([round(debut * pas, 2), round(i * pas, 2)])
            debut = None
    if debut is not None and (len(actif) - debut) * pas >= SILENCE_MIN_S:
        silences.append([round(debut * pas, 2), round(len(actif) * pas, 2)])
    return {"taux_activite": round(float(actif.mean()), 4), "seuil_rms": round(float(seuil), 6),
            "pic_rms_fenetre": round(pic, 6), "nb_silences": len(silences),
            "duree_silences_s": round(sum(b - a for a, b in silences), 2), "silences": silences,
            "duree_s": round(len(x) / sr, 3)}


def classer(taux, duree_s):
    """'present' | 'partiel' | 'absent' | 'unknown'. Prudent : unknown si donnees insuffisantes."""
    if taux is None or duree_s is None or duree_s < DUREE_MIN_CLASSER_S:
        return "unknown"
    if taux >= ACTIF_MIN:
        return "present"
    if taux <= ABSENT_MAX:
        return "absent"
    return "partiel"


def mesurer(a, sr):
    """Mesures completes d'un signal (mono ou stereo)."""
    x = vers_mono(a)
    r = activite_et_silences(x, sr)
    r["bandes"] = energie_par_bandes(x, sr)
    r["classification"] = classer(r["taux_activite"], r["duree_s"])
    return r


def convention():
    return {"fenetre_s": FENETRE_S, "seuil_relatif": SEUIL_RELATIF, "plancher_dbfs": -60,
            "silence_min_s": SILENCE_MIN_S,
            "bandes_hz": {k: [a, b] for k, (a, b) in BANDES_HZ.items()},
            "classification": {"present_si_taux_>=": ACTIF_MIN, "absent_si_taux_<=": ABSENT_MAX,
                               "duree_min_pour_classer_s": DUREE_MIN_CLASSER_S, "defaut": "unknown"}}
