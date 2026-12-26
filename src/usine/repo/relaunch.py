"""RELAUNCH when the queue is empty (port of relance.py, 08/12 and 11/12: "une usine qui ne travaille pas, c'est du temps
perdu", "l'usine ne doit pas s'arrêter aussi longtemps, je ne pourrai pas agir la nuit").

Called when the queue is empty. Watchdog first (chien_de_garde), then:
 1. second chance of the planner with another model (`planificateur_secours`) for a validated item whose plan failed twice;
 2. at most once every `relance_min` minutes (30): the arbiter moves up to 2 proposals of the app to "valide"
    (haute, then moyenne, oldest first; basse too after the watchdog widened it);
 3. if nothing was validated: a tour of the PM analysts. The old code ran <WORKDIR>\\tour.py; it is now the
    setting `analystes_cmd` (list, "{app}" replaced) run in `analystes_cwd`, skipped when unset.
Returns True when work may have appeared (the loop goes round again at once).

Deviation: the watchdog's last action (restart) raises SystemExit(0) instead of os._exit(0), so the launcher restarts
the process and the tests can catch it.
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import time

from . import writer as W
from .factory import Factory

GARDE_ACTIONS = ["secours_planificateur", "rearmer_redacteur", "analystes_et_arbitre_large", "relancer_un_bloque", "redemarrer_usine"]
RELAUNCH_DEFAULTS = {
    "relance": True,
    "chien_de_garde": True,
    "garde_min": 60,
    "garde_pas_min": 20,
    "relance_min": 30,
    "planificateur_secours": "qwen3-coder:30b",
    "analystes_cmd": None,  # e.g. ["<COMFYUI_DIR>\\venv\\Scripts\\python.exe", "tour.py", "--pm", "{app}", "--sans-business"]
    "analystes_cwd": None,  # e.g. "<WORKDIR>"
}


def C(f: Factory, k: str):
    return f.conf.get(k, RELAUNCH_DEFAULTS.get(k, W.WRITER_DEFAULTS.get(k)))


def _dump(etat: dict, fe: str) -> None:
    json.dump(etat, open(fe, "w", encoding="utf-8"))


def _activite(f: Factory) -> float:
    """time of the last ticket activity (any attempt, creation or delivery rewrites the ticket file)"""
    fs = glob.glob(str(f.tk_dir / f"{f.conf.get('prefixe_ticket') or 'U'}*.json"))
    return max([os.path.getmtime(x) for x in fs] + [0])


def chien_de_garde(f: Factory, etat: dict, fe: str) -> bool:
    """When no ticket moved for `garde_min` minutes (60), one repair action every `garde_pas_min` minutes (20), in the order
    of GARDE_ACTIONS, then round again. Each action is logged and announced (a report, not a request). True if an action ran."""
    inactif = (time.time() - _activite(f)) / 60
    if inactif < C(f, "garde_min"):
        if etat.get("garde_niveau"):
            etat["garde_niveau"] = 0
            _dump(etat, fe)
        return False
    if time.time() - etat.get("garde_ts", 0) < 60 * C(f, "garde_pas_min"):
        return False
    n = etat.get("garde_niveau", 0)
    action = GARDE_ACTIONS[n % len(GARDE_ACTIONS)]
    etat["garde_niveau"] = n + 1
    etat["garde_ts"] = time.time()
    _dump(etat, fe)
    fait = ""
    try:
        if action == "secours_planificateur":  # forget who had a second chance, reset plan failures: retry at once
            E = W.echecs_red(f)
            k = [x for x in E if x.startswith("plan_")]
            for x in k:
                E.pop(x)
            W.save_echecs(f, E)
            for x in [x for x in etat if x.startswith("secours_")]:
                etat.pop(x)
            etat["dernier"] = 0
            _dump(etat, fe)
            fait = f"échecs du planificateur remis à zéro ({len(k)} élément(s)), seconde chance rouverte"
        elif action == "rearmer_redacteur":  # the writer skips an item after 2 failures: clear the counters
            E = W.echecs_red(f)
            k = [x for x in E if not x.startswith("plan_")]
            for x in k:
                E.pop(x)
            W.save_echecs(f, E)
            fait = f"échecs du rédacteur effacés ({len(k)} élément(s)) : les éléments sautés sont retentés"
        elif action == "analystes_et_arbitre_large":  # lift the analysts' 3 h wait; the arbiter also validates low priority
            etat["analystes_vides"] = 0
            etat["analystes_ts"] = 0
            etat["dernier"] = 0
            etat["arbitre_large"] = True
            _dump(etat, fe)
            fait = "attente des analystes levée, arbitre élargi aux priorités basses"
        elif action == "relancer_un_bloque":  # one blocked ticket (latest, never relaunched by the watchdog) restarts, whole-file edit
            B = sorted(
                [
                    t
                    for t in f.tickets()
                    if t.get("statut") == "bloque" and not t.get("relance_garde") and t.get("etat_final") != "TEST_IMPOSSIBLE"
                ],
                key=lambda t: os.path.getmtime(t["_f"]),
                reverse=True,
            )
            if B:
                t = B[0]
                fp = t.pop("_f")
                for k_ in ("etat_final", "raison_blocage", "test_juge", "relances_mecaniques"):
                    t.pop(k_, None)
                t.update(
                    statut="a_faire",
                    essais=0,
                    duree_active_s=0,
                    relance_garde=time.strftime("%d/%m %H:%M"),
                    _edit_format_suivant="whole",
                )
                json.dump(t, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
                ft = str(f.mem_dir / t["id"] / "tentatives.jsonl")
                if os.path.exists(ft):
                    os.replace(ft, ft.replace(".jsonl", time.strftime("_garde%d%H%M.jsonl")))
                fait = f"{t['id']} ({t.get('titre', '')[:50]}) relancé depuis zéro, en édition fichier entier"
            else:
                fait = "aucun ticket bloqué à relancer"
        elif action == "redemarrer_usine":
            fait = "redémarrage complet de l'usine (lancer.cmd la relance dans 60 s)"
    except Exception as e:
        fait = f"échec de l'action : {e}"
    f.j(etape="chien_de_garde", action=action, inactif_min=round(inactif), resultat=fait)
    f.discord(
        f"🐕 Chien de garde : aucun ticket n'a avancé depuis {round(inactif)} min. Action {n % len(GARDE_ACTIONS) + 1}/{len(GARDE_ACTIONS)} : {fait}. (compte rendu, rien à faire)"
    )
    if action == "redemarrer_usine":
        f.phase("arrêt (chien de garde)", ticket=None)
        raise SystemExit(0)
    return True


def relancer(f: Factory) -> bool:
    d = str(f.mem_dir / "_relance")
    os.makedirs(d, exist_ok=True)
    fe = os.path.join(d, "etat.json")
    etat = json.load(open(fe, encoding="utf-8")) if os.path.exists(fe) else {}
    if C(f, "chien_de_garde") and chien_de_garde(f, etat, fe):
        return True
    app = C(f, "app")
    L = f.tickets()
    # 1. planner's second chance: right after the failure (11/12, no more 30 min wait)
    E = W.echecs_red(f)
    mod2 = C(f, "planificateur_secours")
    for i in W.backlog(f):
        if i.get("app") != app or i.get("statut") not in ("valide", "en_cours") or i["id"] in C(f, "exclus"):
            continue
        if (
            os.path.exists(os.path.join(W.plans_dir(f), i["id"] + ".md"))
            or E.get("plan_" + i["id"], 0) < 2
            or etat.get("secours_" + i["id"])
        ):
            continue
        if not W.deps_ok(i, L):
            continue
        etat["secours_" + i["id"]] = True
        _dump(etat, fe)
        f.j(etape="relance_planificateur_secours", item=i["id"], modele=mod2)
        if W.planifier(f, i, mod=mod2):
            E = W.echecs_red(f)
            E.pop("plan_" + i["id"], None)
            E.pop(i["id"], None)
            W.save_echecs(f, E)
            return True
        return True  # failure: back through the loop (another item may get its second chance)
    if time.time() - etat.get("dernier", 0) < 60 * C(f, "relance_min"):
        return False
    etat["dernier"] = time.time()
    _dump(etat, fe)
    # 2. arbiter: validates proposals of the app
    fb = C(f, "backlog")
    try:
        b = json.load(open(fb, encoding="utf-8-sig"))
        items = b["items"] if isinstance(b, dict) else b
        prios = ("haute", "moyenne", "basse") if etat.pop("arbitre_large", False) else ("haute", "moyenne")
        P = sorted(
            [x for x in items if x.get("app") == app and x.get("statut") == "propose" and x.get("priorite") in prios],
            key=lambda x: ({"haute": 0, "moyenne": 1, "basse": 2}[x["priorite"]], x.get("cree", "")),
        )[:2]
        for x in P:
            x["statut"] = "valide"
            x["valide_par"] = "arbitre de l'usine (relance auto, " + time.strftime("%d/%m %H:%M") + ")"
        if P:
            json.dump(b, open(fb + ".tmp", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            os.replace(fb + ".tmp", fb)
            f.j(etape="relance_arbitre", valides=[x["id"] for x in P])
            f.discord("🔁 Usine au repos : l'arbitre valide " + ", ".join(f"{x['id']} {x['titre'][:50]}" for x in P))
            return True
    except Exception as e:
        f.j(etape="relance_arbitre_erreur", erreur=str(e)[:200])
    # 3. PM analysts' tour (09/12: 13 tours in a row added only duplicates -> after 2 empty tours, 1 tour every 3 h)
    cmd = C(f, "analystes_cmd")
    if not cmd:
        return False
    if etat.get("analystes_vides", 0) >= 2 and time.time() - etat.get("analystes_ts", 0) < 3 * 3600:
        return False
    etat["analystes_ts"] = time.time()
    _dump(etat, fe)
    f.phase("relance : analystes PM", ticket=None)
    try:
        r = subprocess.run(
            [str(a).replace("{app}", app) for a in cmd],
            cwd=C(f, "analystes_cwd") or None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3600,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        f.j(etape="relance_analystes", code=r.returncode, sortie=r.stdout[-400:])
        etat["analystes_vides"] = 0 if "ajoutee=True" in r.stdout else etat.get("analystes_vides", 0) + 1
        _dump(etat, fe)
    except Exception as e:
        f.j(etape="relance_analystes_erreur", erreur=str(e)[:200])
    return True


def when_empty(f: Factory, L: list[dict]) -> bool:
    """The old main loop's empty-queue branch: writer, then planner, then relaunch. True when work may have appeared."""
    if not C(f, "redacteur"):
        return False
    f.attendre_studio()
    if W.rediger(f, L):
        return True
    P = W.a_planifier(f, L) if C(f, "planificateur") else []
    if P:
        W.planifier(f, P[0])
        return True
    if C(f, "relance"):
        return relancer(f)
    return False
