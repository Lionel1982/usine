"""Learning curve of the repository factory (port of courbe.py): for each finished ticket, who finished it (factory alone or
Opus), in how many attempts, and why it failed. Reads the tickets and the journal; writes memoire/courbe.json (one line per
ticket + totals) and returns the printed lines."""

from __future__ import annotations

import collections
import json
import re

from .factory import Factory
from .retro import lire_jsonl


def ticket_num(t: dict) -> int:
    return int(re.sub(r"\D", "", t["id"]) or 0)


def qui_a_fini(t: dict) -> str | None:
    a = str(t.get("auteur_final", ""))
    if t.get("statut") in ("abandonne", "decoupe"):
        return None
    if t.get("statut") != "fait" and not (t.get("statut") == "a_valider" and t.get("integre")):
        return None
    if a.startswith("Opus"):
        return "opus"
    return "usine"


def raisons(tid: str, J: list[dict]) -> dict[str, int]:
    c: collections.Counter = collections.Counter()
    for e in J:
        if e.get("ticket") != tid:
            continue
        et = e.get("etape")
        if et == "controles" and e.get("ok") is False:
            c["tests rouges"] += 1
        elif et == "hors_perimetre":
            c["hors perimetre"] += 1
        elif et == "lint" and e.get("ok") is False:
            c["lint"] += 1
        elif et == "relecture" and e.get("ok") is False:
            c["refus du relecteur"] += 1
        elif et == "dev" and e.get("code") == 124:
            c["delai depasse"] += 1
    return dict(c)


def run(f: Factory) -> tuple[dict, list[str]]:
    T = [t for t in f.tickets() if re.match(r"U\d", t.get("id", ""))]
    J = lire_jsonl(f.journal_path)
    lignes, cumul_usine, n = [], 0, 0
    for t in sorted(T, key=ticket_num):
        q = qui_a_fini(t)
        if not q:
            continue
        n += 1
        cumul_usine += q == "usine"
        lignes.append(
            {
                "ticket": t["id"],
                "origine": t.get("origine"),
                "fini_par": q,
                "essais": t.get("essais", 0),
                "premier_essai": q == "usine" and t.get("essais", 0) <= 1,
                "raisons": raisons(t["id"], J),
                "taux_usine_cumule": round(100 * cumul_usine / n),
            }
        )
    fen = lignes[-10:]
    out = {
        "tickets": lignes,
        "taux_usine_global": round(100 * cumul_usine / max(n, 1)),
        "taux_usine_10_derniers": round(100 * sum(ln["fini_par"] == "usine" for ln in fen) / max(len(fen), 1)),
    }
    json.dump(out, open(f.mem_dir / "courbe.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    txt = [
        f"{ln['ticket']:>4} {str(ln['origine']):<5} {ln['fini_par']:<6} essais={ln['essais']} cumul={ln['taux_usine_cumule']}% {ln['raisons']}"
        for ln in lignes
    ]
    txt.append(f"usine seule : {out['taux_usine_global']} % au total, {out['taux_usine_10_derniers']} % sur les 10 derniers")
    return out, txt
