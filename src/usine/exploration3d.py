"""Night exploration of the 3D workflows (18/12, the owner).

the owner: « il faut que l'usine choisisse parce qu'elle s'en rend compte, pas parce qu'on la force ; je préférerais qu'elle bosse toute
une nuit sur des modèles pour dire : c'est celui-ci le meilleur workflow pour ce genre de tâches ; car si dans 3 mois un nouveau
workflow ou modèle arrive, elle ne saura pas faire le switch progressif. »

Nothing here names a workflow or prefers one. While the factory is idle at night it takes a real past 3D request (its text and its
picture) and makes a NEW request asking for the workflow that has the fewest verdicts on this kind of request (a brand new one first,
then the under-tested, then those whose last verdict is old: modeler.trials_needed). The request goes through the usual line, so the
usual experts and the judge give their verdict, and the verdict, with what the .glb really contains, is written into the journal
(review._learn_model). The choice made for the next real request (modeler.rank) rests on that journal, newest verdicts first: a
workflow that appears in 3 months is tried by the next nights, and takes over as soon as the evidence says so.

The same real request is replayed with every candidate, so they are compared on the same inputs.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import modeler, skills
from .contracts import Artifact, Request, Task, Ticket, TicketStatus

log = logging.getLogger(__name__)

FILE = "exploration3d.json"
TITLE = "Essai 3D (nuit)"
NIGHT = (23, 7)  # local hours: from 23:00 to 07:00
MAX_PER_NIGHT = 8
CASES = 3  # the last real 3D requests that have a picture are replayed


def load(home: str | Path) -> dict[str, Any]:
    try:
        d = json.loads((Path(home) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"active": d.get("active", True), "done": list(d.get("done", [])), "log": list(d.get("log", []))[-200:]}


def save(home: str | Path, d: dict[str, Any]) -> None:
    try:
        (Path(home) / FILE).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        log.warning("exploration3d: state not saved")


def in_window(hour: int, window: tuple[int, int] = NIGHT) -> bool:
    start, end = window
    return hour >= start or hour < end if start > end else start <= hour < end


def cases(store: Any, workflows: list[dict[str, Any]], limit: int = CASES) -> list[dict[str, Any]]:
    """The real 3D requests of the past that came with a picture, newest first."""
    names = {w["name"] for w in workflows if (w.get("profile") or {}).get("gives") == "3d"}
    out: list[dict[str, Any]] = []
    for t in store.find(Ticket, order="id DESC", limit=300):
        if t.title.startswith(TITLE) or not t.request_id:
            continue
        r = store.get(Request, t.request_id)
        pics = [i for i in (r.attachments if r else []) if (a := store.get(Artifact, i)) and str(a.mime or "").startswith("image/")]
        if not pics or not any(x.capability == "media.workflow" and x.params.get("workflow") in names for x in store.find(Task, ticket_id=t.id)):
            continue
        out.append({"ticket": t.id, "title": t.title, "goal": t.goal or t.title, "attachments": pics[:1], "project_id": t.project_id})
        if len(out) >= limit:
            break
    return out


def next_trial(
    case_list: list[dict[str, Any]], workflows: list[dict[str, Any]], rows: list[dict[str, Any]], done: set[str], now: datetime | None = None
) -> dict[str, Any] | None:
    """(case, workflow) not replayed yet that the journal needs most; None when the evidence is sufficient everywhere."""
    for c in case_list:
        tags = modeler.request_tags(c["goal"], True)
        for need in modeler.trials_needed(workflows, rows, tags, now=now):
            if f"{c['ticket']}|{need['workflow']['name']}" not in done:
                return {"case": c, "workflow": need["workflow"], "reason": need["reason"]}
    return None


def tick(u: Any, now: datetime | None = None) -> str | None:
    """One look: if the factory is idle during the night, start ONE comparison. Returns what it started (for the log)."""
    from .builtins import comfy
    from .builtins.studio_media import list_workflows

    home = u.settings.home
    st = load(home)
    now = now or datetime.now()
    if not st["active"] or not in_window(now.hour):
        return None
    tonight = [x for x in st["log"] if x.get("night") == _night(now)]
    if len(tonight) >= MAX_PER_NIGHT:
        return None
    if u.store.find(Ticket, status=TicketStatus.ACTIVE, limit=1) or comfy.busy() or _paused(home):
        return None  # the factory works for someone: never interrupt it
    workflows = list_workflows()
    pick = next_trial(cases(u.store, workflows), workflows, modeler.history(skills.journal(home, 3000)), set(st["done"]))
    if not pick:
        return None
    c, w = pick["case"], pick["workflow"]
    text = f"{c['goal']}\n\nEssai comparatif de nuit : utilise le workflow {w['name']}."
    req = u.engine.create_request(text, project_id=c["project_id"], source="api", author="exploration de nuit", attachments=c["attachments"])
    t = u.engine.intake(req.id, priority=9, title=f"{TITLE} : {w['name']} sur « {c['title'][:40]} »", flow="project")
    st["done"].append(f"{c['ticket']}|{w['name']}")
    st["log"].append({"at": now.isoformat(timespec="seconds"), "night": _night(now), "workflow": w["name"], "case": c["ticket"], "ticket": t.id, "reason": pick["reason"]})
    save(home, st)
    log.warning("exploration 3D: %s on %s (%s)", w["name"], c["ticket"], pick["reason"])
    return f"{w['name']} ({pick['reason']})"


def _night(now: datetime) -> str:
    """The night a moment belongs to: the date it started (00:30 on the 19th is the night of the 18th)."""
    d = now.date() if now.hour >= NIGHT[0] else (now - timedelta(days=1)).date()
    return d.isoformat()


def _paused(home: Path) -> bool:
    from . import overview_board

    try:
        return bool(overview_board.bench_pause(Path(home)))
    except Exception:  # noqa: BLE001
        return False


def forever(u: Any, stop: Any, every_s: float = 600.0) -> None:
    while not stop.wait(every_s):
        try:
            tick(u)
        except Exception:  # noqa: BLE001
            log.exception("exploration 3d")


def status(home: str | Path, workflows: list[dict[str, Any]], store: Any | None = None) -> dict[str, Any]:
    """For the page: is it on, what was tried, what the journal concludes, what is still to be tried."""
    st = load(home)
    rows = modeler.history(skills.journal(home, 3000))
    tags = ["photo", "character"]
    return {
        "active": st["active"], "window": f"{NIGHT[0]} h - {NIGHT[1]} h", "recent": st["log"][-8:],
        "standings": modeler.standings([w for w in workflows if first_image(w)], rows, tags),
        "to_try": [{"workflow": n["workflow"]["name"], "reason": n["reason"]} for n in modeler.trials_needed(workflows, rows, tags)],
    }


def first_image(w: dict[str, Any]) -> bool:
    return any(f.get("node") == "LoadImage" and str(f.get("key", "")).endswith(".image") for f in w.get("fields") or [])
