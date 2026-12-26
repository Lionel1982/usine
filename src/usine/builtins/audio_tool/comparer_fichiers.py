# -*- coding: utf-8 -*-
r"""
comparer_fichiers.py - COMPARAISON TECHNIQUE de deux (ou plusieurs) fichiers audio, a partir de leurs analyses MESUREES.

Pourquoi : un musicien qui retravaille une version doit savoir CE QUI A CHANGE entre la version A et la version B, avec des chiffres
(niveau, spectre, energie, tempo, tonalite, silences), pas avec des impressions. Ce module ne decide rien d'artistique : il constate
des ecarts, dit si chacun est significatif (seuils documentes), et rend `null` + `raison` quand une comparaison n'a pas de sens.

Reutilise analyse_fichier.py (aucune mesure dupliquee). Entrees : chemins de fichiers audio OU analyses deja calculees (dict).
Sortie : JSON `schema_version 1.0`, avec `ecarts` (valeur A, valeur B, difference, unite, significatif, lecture technique), `constats`
(phrases construites uniquement a partir des ecarts significatifs) et `limites`.

Usage : python comparer_fichiers.py <A> <B> [sortie.json]
"""
import os
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
import sys, json, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyse_fichier as AF

SCHEMA_VERSION = "1.0"
# Seuils de DEPART (ecrits dans le JSON ; non calibres sur un large corpus). Un ecart sous le seuil est rendu `significatif: false`.
SEUILS = {
    "niveau_db": 1.5,            # pic / RMS : un ecart de moins de 1,5 dB est a peine perceptible
    "dynamique_db": 3.0,
    "bande_part": 0.05,          # 5 points de pourcentage de la repartition spectrale
    "centroide_rel": 0.15,       # 15 % d'ecart relatif sur le centroide
    "tempo_rel": 0.03,           # 3 %
    "energie_db": 3.0,           # moyenne par tiers du morceau
    "duree_rel": 0.05,
    "activite": 0.10,
    "correlation_lr": 0.15,
    "silence_s": 1.0,
}


def _ecart(nom, a, b, unite, seuil, absolu=True, lecture=None):
    """Un ecart mesure. `a` et `b` peuvent etre None : alors pas de difference, `raison` explicite."""
    if a is None or b is None:
        return {"mesure": nom, "A": a, "B": b, "difference": None, "unite": unite, "significatif": None,
                "raison": "valeur indisponible pour %s" % ("A et B" if a is None and b is None else ("A" if a is None else "B"))}
    d = b - a
    if absolu:
        sig = abs(d) >= seuil
    else:
        ref = max(abs(a), abs(b), 1e-12)
        sig = abs(d) / ref >= seuil
    r = {"mesure": nom, "A": round(float(a), 4), "B": round(float(b), 4), "difference": round(float(d), 4), "unite": unite,
         "seuil": seuil, "seuil_type": "absolu" if absolu else "relatif", "significatif": bool(sig)}
    if lecture and sig:
        r["lecture"] = lecture(d)
    return r


def _g(d, *chemin, defaut=None):
    for c in chemin:
        if not isinstance(d, dict) or c not in d:
            return defaut
        d = d[c]
    return d


def charger(x):
    """Un chemin -> analyse complete ; un dict deja analyse -> tel quel."""
    if isinstance(x, dict):
        return x
    r = AF.analyser_fichier(x)
    return r


def comparer_tempos(ta, tb):
    """Compare deux tempos en tenant compte des octaves (x2, /2, x3, /3 : memes pulsations comptees autrement)."""
    ba, bb = ta.get("bpm"), tb.get("bpm")
    if ba is None or bb is None:
        return {"mesure": "tempo", "A": ba, "B": bb, "difference": None, "unite": "BPM", "significatif": None,
                "raison": "tempo indetermine pour %s" % ("A et B" if ba is None and bb is None else ("A" if ba is None else "B"))}
    rapport = bb / ba
    # Equivalences testees d'abord sur les valeurs LUES (ce que l'analyseur a reellement mesure).
    equiv = {"identique": 1.0, "octave (x2)": 2.0, "octave (/2)": 0.5, "octave (x4)": 4.0, "octave (/4)": 0.25,
             "ternaire (x1,5)": 1.5, "ternaire (/1,5)": 2 / 3, "x3": 3.0, "/3": 1 / 3}
    nom_rel, ref = min(equiv.items(), key=lambda kv: abs(rapport / kv[1] - 1))
    ecart_rel = abs(rapport / ref - 1)
    r = {"mesure": "tempo", "A": ba, "B": bb, "rapport_B_sur_A": round(rapport, 4), "unite": "BPM", "seuil": SEUILS["tempo_rel"], "seuil_type": "relatif"}
    if ecart_rel > SEUILS["tempo_rel"]:
        # Aucun rapport simple sur les valeurs lues. On tente UNIQUEMENT un rapprochement d'octave (puissances de 2) via `octaves_possibles` :
        # l'analyseur peut lire une pulsation une octave plus bas (150 BPM lus 75). On n'essaie PAS le ternaire apres avoir elargi les candidats
        # (mesure : 100 contre 130 BPM devenait 'ternaire' a tort, une fausse equivalence).
        cands_a = sorted({float(ba)} | {float(v) for v in (ta.get("octaves_possibles") or [])})
        cands_b = sorted({float(bb)} | {float(v) for v in (tb.get("octaves_possibles") or [])})
        retenu = None
        for xa in cands_a:
            for xb in cands_b:
                if abs(xb / xa - 1) <= SEUILS["tempo_rel"]:
                    retenu = (xa, xb)
                    break
            if retenu:
                break
        r["octaves_A"], r["octaves_B"] = cands_a, cands_b
        if retenu:
            r["relation"] = "identique"
            r["significatif"] = False
            r["rapprochement"] = {"A_retenu": retenu[0], "B_retenu": retenu[1]}
            r["lecture"] = "meme tempo apres rapprochement d'octave (%.1f et %.1f BPM) : l'un des deux a ete lu a l'octave" % retenu
        else:
            r["relation"] = "differents"
            r["significatif"] = True
            r["lecture"] = "tempos differents (rapport %.2f ; aucune octave commune)" % rapport
            r["avertissement"] = "un tempo est mesure a une octave pres : verifier a l'oreille avant de conclure a un changement de tempo"
    else:
        r["relation"] = nom_rel
        r["significatif"] = False        # une equivalence d'octave ou de ternaire est la MEME pulsation lue autrement : jamais un changement de tempo
        r["lecture"] = "meme tempo" if nom_rel == "identique" else "meme pulsation lue a une autre echelle (%s) : pas un vrai changement de tempo" % nom_rel
    r["z_A"], r["z_B"] = ta.get("z_score"), tb.get("z_score")
    return r


def comparer_tonalites(ka, kb):
    a, b = ka.get("tonalite"), kb.get("tonalite")
    if a is None or b is None:
        return {"mesure": "tonalite", "A": a, "B": b, "significatif": None,
                "raison": "tonalite indeterminee pour %s" % ("A et B" if a is None and b is None else ("A" if a is None else "B"))}
    r = {"mesure": "tonalite", "A": a, "B": b, "correlation_A": ka.get("correlation"), "correlation_B": kb.get("correlation")}
    if a == b:
        r.update(significatif=False, relation="identique", lecture="meme tonalite")
        return r
    ta, tb = ka.get("tonique_en"), kb.get("tonique_en")
    notes = AF.NOTES_EN
    if ta in notes and tb in notes:
        demi_tons = (notes.index(tb) - notes.index(ta)) % 12
        relatif = ka.get("mode") != kb.get("mode") and demi_tons in (3, 9)
        r["decalage_demi_tons"] = demi_tons
        if relatif:
            r.update(significatif=False, relation="relatif majeur/mineur", lecture="tonalites relatives (memes notes) : difference de mode, pas de hauteur")
            return r
    r.update(significatif=True, relation="differentes", lecture="tonalites differentes")
    return r


def comparer(A, B):
    t0 = time.time()
    res = {"schema_version": SCHEMA_VERSION, "ok": True, "erreurs": [], "avertissements": [], "seuils": SEUILS}
    a, b = charger(A), charger(B)
    res["fichiers"] = {"A": a.get("fichier") if isinstance(a, dict) else str(A), "B": b.get("fichier") if isinstance(b, dict) else str(B)}
    for nom, x in (("A", a), ("B", b)):
        if not x.get("ok", False) and x.get("erreur"):
            res["ok"] = False
            res["erreurs"].append({"fichier": nom, "code": x["erreur"].get("code"), "detail": x["erreur"].get("detail")})
        elif not x.get("ok", False):
            res["avertissements"].append("analyse de %s incomplete : %s" % (nom, [e.get("mesure") for e in x.get("erreurs", [])]))
    if not res["ok"]:
        return res
    e = []
    e.append(_ecart("duree", _g(a, "duree", "secondes"), _g(b, "duree", "secondes"), "s", SEUILS["duree_rel"], absolu=False,
                    lecture=lambda d: "B est plus long de %.1f s" % d if d > 0 else "B est plus court de %.1f s" % -d))
    e.append(_ecart("pic", _g(a, "niveau", "pic_dbfs"), _g(b, "niveau", "pic_dbfs"), "dBFS", SEUILS["niveau_db"],
                    lecture=lambda d: "B culmine %.1f dB %s" % (abs(d), "plus haut" if d > 0 else "plus bas")))
    e.append(_ecart("niveau_rms", _g(a, "niveau", "rms_dbfs"), _g(b, "niveau", "rms_dbfs"), "dBFS", SEUILS["niveau_db"],
                    lecture=lambda d: "B est %.1f dB %s fort en moyenne" % (abs(d), "plus" if d > 0 else "moins")))
    e.append(_ecart("plage_dynamique", _g(a, "niveau", "plage_dynamique_db", "valeur"), _g(b, "niveau", "plage_dynamique_db", "valeur"), "dB", SEUILS["dynamique_db"],
                    lecture=lambda d: "B est %s dynamique de %.1f dB" % ("plus" if d > 0 else "moins", abs(d))))
    e.append(_ecart("correlation_stereo", _g(a, "stereo", "correlation_lr"), _g(b, "stereo", "correlation_lr"), "correlation (-1..1)", SEUILS["correlation_lr"],
                    lecture=lambda d: "B est %s large en stereo" % ("moins" if d > 0 else "plus")))
    e.append(_ecart("centroide_spectral", _g(a, "spectre", "centroide_hz", "valeur"), _g(b, "spectre", "centroide_hz", "valeur"), "Hz", SEUILS["centroide_rel"], absolu=False,
                    lecture=lambda d: "B est plus %s (centroide %s)" % ("brillant" if d > 0 else "sombre", "monte" if d > 0 else "descend")))
    for bande in ("sub", "basses", "bas-mediums", "mediums", "haut-mediums", "presence", "aigus"):
        e.append(_ecart("spectre_" + bande, _g(a, "spectre", "bandes_fines", bande), _g(b, "spectre", "bandes_fines", bande), "part de la puissance (0..1)", SEUILS["bande_part"],
                        lecture=lambda d, bd=bande: "B a %s d'energie dans la bande '%s' (%+.0f points)" % ("plus" if d > 0 else "moins", bd, 100 * d)))
    for tiers, cle in (("debut", "debut_moyen_dbfs"), ("milieu", "milieu_moyen_dbfs"), ("fin", "fin_moyenne_dbfs")):
        e.append(_ecart("energie_" + tiers, _g(a, "energie", cle), _g(b, "energie", cle), "dBFS", SEUILS["energie_db"],
                        lecture=lambda d, t=tiers: "au %s du morceau, B est %.1f dB %s fort" % (t, abs(d), "plus" if d > 0 else "moins")))
    e.append(_ecart("taux_activite", _g(a, "silences", "taux_activite"), _g(b, "silences", "taux_activite"), "part du temps actif (0..1)", SEUILS["activite"],
                    lecture=lambda d: "B est %s rempli (%+.0f points d'activite)" % ("plus" if d > 0 else "moins", 100 * d)))
    e.append(_ecart("silences_duree_totale", _g(a, "silences", "duree_silences_s"), _g(b, "silences", "duree_silences_s"), "s", SEUILS["silence_s"],
                    lecture=lambda d: "B contient %.1f s de silence en %s" % (abs(d), "plus" if d > 0 else "moins")))
    e.append(_ecart("nombre_transitions", _g(a, "silences", "transitions", "nb"), _g(b, "silences", "transitions", "nb"), "transitions", 2, lecture=lambda d: "B a %d transition(s) de %s" % (abs(d), "plus" if d > 0 else "moins")))
    e.append(comparer_tempos(a.get("tempo") or {}, b.get("tempo") or {}))
    e.append(comparer_tonalites(a.get("tonalite") or {}, b.get("tonalite") or {}))
    res["ecarts"] = e
    sig = [x for x in e if x.get("significatif") is True]
    indet = [x for x in e if x.get("significatif") is None]
    res["constats"] = [x["lecture"] for x in sig if x.get("lecture")]
    res["synthese"] = {"nb_mesures": len(e), "nb_ecarts_significatifs": len(sig), "nb_indeterminees": len(indet),
                       "identiques_au_dela_des_seuils": len(sig) == 0 and len(indet) < len(e)}
    if indet:
        res["avertissements"].append("%d mesure(s) non comparables : %s" % (len(indet), ", ".join(x["mesure"] for x in indet)))
    res["limites"] = ["Constat technique : un ecart significatif n'est ni une amelioration ni une degradation.",
                      "Seuils de depart non calibres : un ecart sous le seuil peut tout de meme s'entendre.",
                      "Un tempo est compare a l'octave pres ; une tonalite indeterminee n'est jamais devinee."]
    res["duree_comparaison_s"] = round(time.time() - t0, 2)
    return res


def main(argv):
    if len(argv) < 3:
        print(json.dumps({"ok": False, "erreur": {"code": "REQUETE_INVALIDE", "detail": "usage : comparer_fichiers.py <A> <B> [sortie.json]"}}))
        return 1
    try:
        res = comparer(argv[1], argv[2])
    except AF.ErreurAudio as e:
        res = {"schema_version": SCHEMA_VERSION, "ok": False, "erreur": {"code": e.code, "detail": e.detail}}
    except Exception:
        import traceback
        res = {"schema_version": SCHEMA_VERSION, "ok": False, "erreur": {"code": "ERREUR_INTERNE", "detail": traceback.format_exc()[-800:]}}
    txt = json.dumps(res, ensure_ascii=False, indent=1, default=lambda o: float(o) if isinstance(o, (np.floating, np.integer)) else str(o))
    if len(argv) > 3:
        os.makedirs(os.path.dirname(os.path.abspath(argv[3])), exist_ok=True)
        with open(argv[3] + ".tmp", "w", encoding="utf-8") as f:
            f.write(txt)
        os.replace(argv[3] + ".tmp", argv[3])
        print(json.dumps({"ok": res.get("ok"), "sortie": os.path.abspath(argv[3]), "constats": res.get("constats"), "synthese": res.get("synthese"), "erreur": res.get("erreur"), "erreurs": res.get("erreurs")}, ensure_ascii=False))
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(txt)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
