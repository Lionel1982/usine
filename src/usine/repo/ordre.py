"""14/12: the owner's order of the queue, set from the dashboard (« Demandes et tickets », button « Ordre de la file »).

The order is a list of ticket ids kept in <home>/repos/<projet>/ordre.json, NOT in the tickets: the dashboard never writes
a ticket file the loop may be saving at the same moment. The loop re-reads it before choosing each ticket.

How the next ticket is chosen (cle):
  1. repair tickets (priorite 0: the integration's tests are red) always first, whatever the order says;
  2. then the tickets the owner placed, in his order; a ticket inherits the place of the tickets that wait for it (its
     « apres » followers, and the sub-tickets of a split ticket inherit the place of the split one), so placing U224 first
     also brings forward U223 that it waits for;
  3. then the others, by priorite then ticket number (U99 before U100).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

FICHIER = "ordre.json"
LOIN = 10**9


def lire(home: str | Path) -> list[str]:
    try:
        d = json.loads((Path(home) / FICHIER).read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    ids = d.get("ordre") if isinstance(d, dict) else d
    return [x for x in ids or [] if isinstance(x, str)]


def ecrire(home: str | Path, ids: list[str], par: str = "the owner") -> None:
    f = Path(home) / FICHIER
    vus: list[str] = []
    for x in ids:
        if isinstance(x, str) and re.fullmatch(r"[\w.-]+", x) and x not in vus:
            vus.append(x)
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"ordre": vus, "par": par, "t": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    os.replace(tmp, f)


def _num(tid: str) -> tuple[str, int, str]:
    m = re.fullmatch(r"([A-Za-z_-]*)(\d+)(.*)", tid or "")
    return (m.group(1), int(m.group(2)), m.group(3)) if m else (tid or "", LOIN, "")


def _prio(t: dict) -> float:
    try:
        return float(t.get("priorite", 5))
    except (TypeError, ValueError):
        return 5.0


def rangs(L: list[dict], ordre: list[str]) -> dict[str, int]:
    """place of each ticket in the owner's order, passed on to what it waits for (apres, and sub-tickets of a split one)"""
    eff = {tid: i for i, tid in enumerate(ordre)}
    par_id = {t["id"]: t for t in L if t.get("id")}
    for _ in range(len(par_id) + 1):
        change = False
        for tid, r in list(eff.items()):
            t = par_id.get(tid) or {}
            for d in list(t.get("apres") or []) + list(t.get("redecoupe") or []):
                if isinstance(d, str) and eff.get(d, LOIN) > r:
                    eff[d] = r
                    change = True
        if not change:
            break
    return eff


def urgence(t: dict) -> tuple:
    """between two projects of the shared loop: repairs first, then the lower priorite; equal = the projects take turns"""
    p = _prio(t)
    return (0 if p == 0 else 1, p)


def cle(L: list[dict], ordre: list[str]) -> Callable[[dict], Any]:
    eff = rangs(L, ordre)

    def k(t: dict) -> tuple:
        p = _prio(t)
        return (0 if p == 0 else 1, eff.get(t["id"], LOIN), p, _num(t["id"]))

    return k


def trier(L: list[dict], cand: list[dict], home: str | Path) -> list[dict]:
    """the candidates in the order the loop takes them"""
    return sorted(cand, key=cle(L, lire(home)))
