"""Deliberate regressions (lot 1, the owner's adjustment A): does the non-regression suite really catch a broken feature?
Port of the old mutations.py as a generic engine. In a throw-away copy of the integration branch, break ONE thing at a
time, run the suite, put it back. An "expected" mutation not detected = the suite proves nothing on that point. A "trou"
(hole) mutation documents a known missing test.

Mutations are listed per project in <repo home>/mutations.json:
  [{"id": "M1", "fichier": "src/Mobile.jsx", "ancre": "", "avant": "...", "apres": "...", "quoi": "...", "attendu": "detecte" | "trou"}]
The Studio's M1-M6 are in defaults/mutations_creation_studio.json.
"""

from __future__ import annotations

import json
import os
import time

from ..quality import checks as FB
from .factory import Factory
from .workspace import link_node_modules


def muter(d: str, f: str, ancre: str, avant: str, apres: str) -> bool:
    p = os.path.join(d, f)
    if not os.path.isfile(p):
        return False
    s = open(p, encoding="utf-8").read()
    i = s.find(ancre) if ancre else 0
    if i < 0 or s.find(avant, i) < 0:
        return False
    j = s.find(avant, i)
    open(p, "w", encoding="utf-8", newline="").write(s[:j] + apres + s[j + len(avant) :])
    return True


def run(f: Factory, mutations: list[dict] | None = None) -> tuple[bool, str]:
    """(all expected mutations detected, markdown report). The report is also written to memoire/_lot1/mutations.md."""
    if mutations is None:
        mf = f.home / "mutations.json"
        mutations = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else []
    D = str(f.work_dir / "_mutations")
    if not os.path.isdir(D):
        f.sh(f'git worktree add --detach "{D}" {f.INTEG}', f.root)
    f.sh(f"git checkout -q --detach {f.INTEG}", D)
    f.sh("git checkout -- .", D)
    link_node_modules(f, D)
    suite = FB.regression_suite(f.tickets(), None, f.root)
    t0 = time.time()
    base = FB.run_suite(suite, D, f.sh)
    bt = round(time.time() - t0)
    L = [
        f"# Régressions volontaires ({time.strftime('%d/%m %H:%M')})",
        "",
        f"Suite : {len(suite)} commande(s), {bt} s sur l'intégration intacte.",
        "",
        "| Commande | Sur l'intégration intacte |",
        "|---|---|",
    ]
    L += [f"| `{c}` | {st} |" for c, st, _ in base]
    ok_base = [c for c, st, _ in base if st == "ok"]
    L += ["", "| Mutation | Ce qui est cassé | Attendu | Résultat | Tests en échec |", "|---|---|---|---|---|"]
    rate = []
    for m in mutations:
        mid, fi, quoi, att = m["id"], m["fichier"], m.get("quoi", ""), m.get("attendu", "detecte")
        if not muter(D, fi, m.get("ancre", ""), m["avant"], m["apres"]):
            L.append(f"| {mid} | {quoi} | {att} | MUTATION NON APPLIQUÉE (texte introuvable) | |")
            rate.append(mid)
            continue
        R = FB.run_suite(ok_base, D, f.sh)
        rouges = [c for c, st, _ in R if st != "ok"]
        f.sh(f'git checkout -- "{fi}"', D)
        if att == "detecte" and not rouges:
            rate.append(mid)
        L.append(
            f"| {mid} | {quoi} | {'détectée' if att == 'detecte' else 'trou connu'} | {'détectée' if rouges else 'NON détectée'} | {', '.join(f'`{c[-45:]}`' for c in rouges)} |"
        )
    L += ["", f"Mutations attendues non détectées : {', '.join(rate) or 'aucune'}."]
    out = f.mem_dir / "_lot1"
    out.mkdir(parents=True, exist_ok=True)
    (out / "mutations.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return not rate, "\n".join(L)
