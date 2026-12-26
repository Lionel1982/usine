"""Real validation of the factory on the benches (23/12, mission phase 5), read-only.

For each scenario of the mission it takes the most recent production of the bench case, measures it with the real outcome
(outcome.py + quality_loop.measure) and adds the check that the delivered files are what the scenario asks. A scenario passes only
when its production `succeeded` AND its deliverable check holds: an executed ticket, an empty file, a video of the wrong thing never
pass. The recurring-character scenario reads the creative memory: the identity is stable when two productions used the same
validated reference.

    python -m usine.validation            # prints the table, exit code 0 only if every scenario passes
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import continuity, outcome, quality_loop

# id -> (bench case in the ticket title, label, file extensions that make the deliverable, minimum count of such files)
SCENARIOS: dict[str, tuple[str, str, tuple[str, ...], int]] = {
    "meduse": ("B02A01", "méduse bioluminescente : animation livrée et exploitable", (".svg", ".html", ".gif", ".mp4", ".webm"), 1),
    "bd_muette": ("B07T02", "bande dessinée muette : contenu et cases produits", (".png", ".jpg", ".jpeg", ".webp", ".svg"), 4),
    "nautilus": ("B10M04", "Nautilus : vidéo ou démonstration fidèle à la mécanique demandée", (".html", ".mp4", ".webm", ".js", ".glb"), 1),
    "image_video": ("B05V02", "image vers vidéo : du brief au livrable final", (".mp4", ".webm", ".gif"), 1),
}


def _latest(store: Any, case: str) -> Any | None:
    from .contracts import Ticket

    rows = [t for t in store.find(Ticket) if not t.parent_id and case in (t.title or "")]
    return max(rows, key=lambda t: str(getattr(t, "updated_at", "") or t.id), default=None)


def _files(store: Any, ticket_id: str, exts: tuple[str, ...]) -> int:
    from .contracts import Artifact

    return sum(1 for a in store.find(Artifact, ticket_id=ticket_id)
               if outcome.is_deliverable(a.name) and int(a.size_bytes or 0) > 0 and a.name.lower().endswith(exts))


def check(store: Any, key: str) -> dict[str, Any]:
    case, label, exts, need = SCENARIOS[key]
    t = _latest(store, case)
    if t is None:
        return {"scenario": key, "label": label, "passed": False, "outcome": "absent", "why": "aucune production de ce cas"}
    res = outcome.for_ticket(store, t.id)
    n = _files(store, t.id, exts)
    m = quality_loop.measure(store, t.id) or {}
    ok = res["outcome"] == outcome.SUCCEEDED and n >= need
    why = "ok" if ok else (f"{res['outcome']} : {res.get('reason')}" if res["outcome"] != outcome.SUCCEEDED else f"{n} fichier(s) livrable(s) sur {need} requis")
    return {"scenario": key, "label": label, "ticket": t.id, "passed": ok, "outcome": res["outcome"], "score": m.get("score"),
            "files": n, "needed": need, "defects": m.get("defects", []), "why": why}


def check_recurring(home: str | Path, project_id: str, entity: str) -> dict[str, Any]:
    """Recurring character: two productions saw the same description and the same validated reference."""
    label = "personnage récurrent : identité stable entre deux productions"
    try:
        s = continuity.Memory(home, project_id).stable(entity)
    except continuity.Refused as e:
        return {"scenario": "personnage", "label": label, "passed": False, "outcome": "absent", "why": str(e)}
    return {"scenario": "personnage", "label": label, "passed": s["stable"], "outcome": "stable" if s["stable"] else "instable",
            "productions": s["productions"], "why": "ok" if s["stable"] else f"{s['productions']} production(s) avec référence validée constante"}


def run(store: Any, home: str | Path, recurring: tuple[str, str] | None = None) -> list[dict[str, Any]]:
    rows = [check(store, k) for k in SCENARIOS]
    if recurring:
        rows.append(check_recurring(home, *recurring))
    return rows


def render(rows: list[dict[str, Any]]) -> str:
    out = ["| scénario | résultat | détail |", "|---|---|---|"]
    for r in rows:
        out.append(f"| {r['label']} | {'RÉUSSI' if r['passed'] else 'NON'} ({r['outcome']}) | {r['why']} |")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    from .app import build
    from .config import load

    argv = argv if argv is not None else sys.argv[1:]
    u = build(load())
    try:
        rec = (argv[0], argv[1]) if len(argv) >= 2 else None
        rows = run(u.store, u.settings.home, rec)
    finally:
        u.close()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(render(rows))
    print(json.dumps(rows, ensure_ascii=False))
    return 0 if all(r["passed"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
