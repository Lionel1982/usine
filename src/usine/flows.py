"""The four flows of the factory (16/12, owner's mission).

app_live   an application needs a result now ("direct"): goes before everything, gets "free / busy, about N min"
app_code   bugs and improvements sent by an application ("evolution"): its own backlog, background work
project    what is typed into the factory itself: the order of priorities
factory    the factory improving itself

A flow is a field of the ticket (default "project"). Only app_live changes the order of work: it goes first,
and what holds the card is cut mid-generation unless it ends in a moment (preempt.py).

Waiting times are estimates from the runs already measured (component stats), with a fixed guess per capability
when nothing was measured yet.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .contracts import Run, RunStatus, Task, TaskStatus, Ticket, TicketStatus, now
from .preempt import GRACE_S
from .store import Store

LIVE = "app_live"

# first guesses, in seconds, replaced by the measured mean as soon as a capability has run once
DEFAULT_SECONDS = {
    "plan.request": 60,
    "deliver.package": 5,
    "content.structured": 90,
    "media.image": 150,
    "media.video": 900,
    "media.workflow": 600,
    "software.generate": 600,
    "software.change": 600,
}
FALLBACK_SECONDS = 180
SHOT_SECONDS = 240  # one video shot (image + 5 s animation) before any video was measured
_OPEN_STEP = (TaskStatus.PENDING, TaskStatus.READY, TaskStatus.RUNNING)
_LOCK = threading.Lock()


def order_rank(flow: str) -> int:
    """First key of the queue: a direct request of an application goes before any priority."""
    return 0 if flow == LIVE else 1


# ------------------------------------------------------------------ the nature of a request (17/12)

KINDS = ("bug", "modification", "nouveaute")
_KIND_BRIEF = {
    "bug": "Request type: BUG. Fix the defect described, find its cause, change nothing else.",
    "modification": "Request type: MODIFICATION of what exists. Change what is described without redoing the rest.",
}


def clean_kind(kind: Any) -> str:
    k = str(kind or "").strip().lower().replace("\u00e9", "e")
    if k and k not in KINDS:
        raise ValueError(f"unknown request type {kind!r} (bug, modification or nouveaute)")
    return k


def route_of_kind(kind: str, has_code_factory: bool, flow: str) -> str:
    """A bug or a modification of an application that has a code factory goes to the application evolution flow."""
    return "app_code" if kind in ("bug", "modification") and has_code_factory and flow == "project" else flow


def brief_of_kind(kind: str, text: str) -> str:
    """The planner reads the type of the request in the text itself, as the first line."""
    return f"{_KIND_BRIEF[kind]}\n\n{text}" if kind in _KIND_BRIEF and text else text


# ------------------------------------------------------------------ waiting time


def measured_seconds(store: Store) -> dict[str, float]:
    total: dict[str, list[float]] = {}
    for s in store.all_stats():
        if s.runs and s.total_duration_s:
            t = total.setdefault(s.capability, [0.0, 0.0])
            t[0] += s.total_duration_s
            t[1] += s.runs
    return {cap: d / n for cap, (d, n) in total.items()}


def _cost(capability: str, known: dict[str, float]) -> float:
    return known.get(capability) or DEFAULT_SECONDS.get(capability, FALLBACK_SECONDS)


def request_seconds(text: str, attachments: list[dict[str, Any]], known: dict[str, float]) -> float:
    """Expected work of a request that is not planned yet, from the line the rules choose for it."""
    from . import lines
    from .builtins.video import duration_from_text, plan_scenes

    line = lines.choose(text, attachments).line
    if line == "kit":
        work = _cost("content.structured", known) + _cost("media.image", known) + SHOT_SECONDS
    elif line in ("video", "animate-image"):
        shots = plan_scenes(duration_from_text(text, default=5.0 if line == "animate-image" else 30.0))
        work = max(shots * SHOT_SECONDS, _cost("media.video", known)) if "media.video" not in known else known["media.video"]
    elif line in ("image", "image-edit"):
        work = _cost("media.image", known)
    elif line == "model-3d":
        work = _cost("media.image", known) + _cost("media.workflow", known)
    elif line == "workflow":
        work = _cost("media.workflow", known)
    else:
        work = _cost("software.generate", known)
    return _cost("plan.request", known) + work


def _step_left(store: Store, task: Task, known: dict[str, float]) -> float:
    full = _cost(task.capability, known)
    if task.status != TaskStatus.RUNNING:
        return full
    runs = store.find(Run, task_id=task.id, status=RunStatus.RUNNING)
    spent = (now() - runs[-1].started_at).total_seconds() if runs else 0.0
    return max(30.0, full - spent)


def ticket_seconds(store: Store, ticket: Ticket, known: dict[str, float]) -> float:
    """What is left of a ticket: its open steps, or the estimate of its request while it is not planned."""
    tasks = store.find(Task, ticket_id=ticket.id)
    planned = any(t.capability != "plan.request" for t in tasks)
    if not planned and any(t.status in _OPEN_STEP for t in tasks):
        return request_seconds(ticket.goal or ticket.title, [], known)
    return sum(_step_left(store, t, known) for t in tasks if t.status in _OPEN_STEP)


def workload(store: Store, ticket_id: str = "", code_on_card: bool = False) -> dict[str, Any]:
    """What a direct request would wait for: the other direct requests before it, and, for the step or the code
    call on the card, at most the grace time (past it, they are cut)."""
    known = measured_seconds(store)
    active = {t.id: t for t in store.find(Ticket, status=TicketStatus.ACTIVE)}
    mine = active.get(ticket_id)
    live = [t for t in active.values() if t.flow == LIVE and t.id != ticket_id]
    ahead = [t for t in live if mine is None or (t.priority, t.created_at) <= (mine.priority, mine.created_at)]
    wait = sum(ticket_seconds(store, t, known) for t in ahead)
    counted = {t.id for t in ahead} | {ticket_id}
    running = [t for t in store.find(Task, status=TaskStatus.RUNNING) if t.ticket_id not in counted]
    held = max((_step_left(store, t, known) for t in running), default=0.0)
    if code_on_card:
        held = max(held, GRACE_S)
    wait += min(held, GRACE_S)
    reason = ""
    if ahead:
        reason = f"{len(ahead)} direct request(s) ahead"
    elif running or code_on_card:
        reason = "the card is in use: it is freed in a moment or cut"
    return {"busy": wait > 0, "reason": reason, "ahead": len(ahead), "wait_s": int(wait)}


def estimate(store: Store, ticket_id: str, code_on_card: bool = False) -> dict[str, Any]:
    """busy / wait / own work / total, in whole minutes (at least 1 when there is anything to do)."""
    load = workload(store, ticket_id, code_on_card)
    ticket = store.get(Ticket, ticket_id) if ticket_id else None
    own = ticket_seconds(store, ticket, measured_seconds(store)) if ticket else 0.0

    def minutes(seconds: float) -> int:
        return 0 if seconds <= 0 else max(1, round(seconds / 60))

    wait = load["wait_s"]
    return {
        "busy": load["busy"],
        "reason": load["reason"],
        "ahead": load["ahead"],
        "wait_minutes": minutes(wait),
        "run_minutes": minutes(own),
        "eta_minutes": minutes(wait + own),
    }


# ------------------------------------------------------------------ what applications send to their backlog


def platform_home(code_home: str | Path) -> Path | None:
    """<home>/repos/<project> -> <home>."""
    p = Path(code_home)
    return p.parent.parent if p.parent.name == "repos" else None


def _box(home: str | Path, app: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", app or ""):
        raise ValueError(f"invalid application name {app!r}")
    return Path(home) / "app_backlog" / f"{app}.json"


def app_items(home: str | Path, app: str) -> list[dict[str, Any]]:
    try:
        return list(json.loads(_box(home, app).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


def add_app_item(home: str | Path, app: str, title: str, detail: str = "", kind: str = "bug", priority: str = "") -> dict[str, Any]:
    """A bug or an improvement sent by an application. Kept in the factory's own folder (the shared backlog file
    is never written); the key names are the ones the code loop already reads."""
    from .backlog_map import new_item

    title = " ".join(str(title or "").split())[:160]
    if not title:
        raise ValueError("a title is required")
    if kind not in ("bug", "improvement"):
        raise ValueError("kind is bug or improvement")
    with _LOCK:
        box = _box(home, app)
        box.parent.mkdir(parents=True, exist_ok=True)
        numbers = [int(str(i.get("id", "A0"))[1:] or 0) for f in box.parent.glob("*.json") for i in app_items(home, f.stem)]
        item = new_item(f"A{max(numbers, default=0) + 1:03d}", app, title, str(detail or "")[:8000], kind, priority)
        items = [*app_items(home, app), item]
        tmp = box.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, box)
    return item


# ------------------------------------------------------------------ the gauge of a backlog

GAUGE_STEPS = (0, 2, 5, 12, 25)  # open items above each step light one more bar (0 to 5)


def gauge_level(open_count: int) -> int:
    return sum(open_count > s for s in GAUGE_STEPS)


def living_gauge(living: int, blocked: int) -> dict[str, int]:
    """17/12: one bar per living request of an application (to do, running or blocked), the blocked ones shown first and in
    red. Five bars at most. The caller counts: the status names are the legacy ones of the code board (web.py)."""
    return {"level": min(5, living), "open": living, "blocked": min(5, blocked)}


def open_items(items: Iterable[dict[str, Any]], app: str, excluded: Iterable[str], delivered: Iterable[str]) -> list[dict[str, Any]]:
    """Backlog items of an application that still have to be done."""
    from .backlog_map import is_open

    skip = {*excluded, *delivered}
    return [i for i in items if is_open(i, app) and i.get("id") not in skip]
