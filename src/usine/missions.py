"""Scheduled and recurring missions, on top of the existing ticket loop (no second scheduler).

A mission is a request that the factory turns into an ordinary ticket at a given time, once or again and
again. Everything after that is the normal machinery: planning, the task graph, resources, retries,
resume after a restart, the dashboard, Discord when the ticket is delivered. This module only keeps the
list and the clock, in the store meta (it survives restarts, no schema migration), and is ticked by the
orchestrator loop like the Capability Engine.

Rules:
  - `at` (ISO time), `every_s` (>= 60) or `daily` ("HH:MM", local time) give the schedule; none = run at once.
  - A missed schedule (the factory was off) fires ONCE when the factory comes back, never once per missed
    period, then the next fire is computed from now.
  - No overlap: while the ticket of the previous run is still alive, the mission does not fire again.
  - `after` (a mission id): does not fire until that mission's last ticket is done.
  - A failed run is repeated up to `retries` times, `retry_delay_s` apart, as a new ticket (the engine has
    already retried the steps themselves); a repeat counts as the same run, not a new period.
  - Every state change is an event ("mission.*"), so the dashboard and Discord see them.
"""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta
from typing import Any

from .contracts import Ticket, TicketStatus, new_id, now

KEY = "missions.list"
MIN_EVERY_S = 60
ACTIVE = {TicketStatus.DRAFT, TicketStatus.ACTIVE, TicketStatus.PAUSED, TicketStatus.WAITING_DECISION, TicketStatus.INTERRUPTED}
_LOCK = threading.Lock()


def _load(store: Any) -> list[dict[str, Any]]:
    return list(store.meta_get(KEY, []) or [])


def _save(store: Any, items: list[dict[str, Any]]) -> None:
    store.meta_set(KEY, items)


def _iso(dt: datetime | None) -> str:
    return dt.isoformat() if dt else ""


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.astimezone()  # naive = local time


def _daily(value: str, after: datetime) -> datetime:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("daily attend HH:MM (heure locale), par exemple 08:30")
    local = after.astimezone()
    cand = local.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return cand if cand > local else cand + timedelta(days=1)


def next_fire(m: dict[str, Any], after: datetime) -> datetime | None:
    """The next scheduled moment strictly after `after`, None when the mission has no more run to do."""
    if m.get("daily"):
        return _daily(m["daily"], after)
    if m.get("every_s"):
        return after + timedelta(seconds=int(m["every_s"]))
    return None  # a one-shot mission has no "next"


def add(store: Any, *, text: str, name: str = "", project_id: str | None = None, at: str = "", every_s: int = 0, daily: str = "",
        priority: int = 5, after: str = "", retries: int = 1, retry_delay_s: int = 900, max_runs: int = 0) -> dict[str, Any]:
    text = str(text or "").strip()
    if not text:
        raise ValueError("une mission a besoin d'une demande (text)")
    if every_s and int(every_s) < MIN_EVERY_S:
        raise ValueError(f"répétition trop courte : {MIN_EVERY_S} s au minimum")
    if every_s and daily:
        raise ValueError("every_s et daily s'excluent")
    t = _now()
    first = _parse(at)
    if at and first is None:
        raise ValueError("at doit être une date ISO, par exemple 2026-12-26T08:30")
    if first is None:
        first = _daily(daily, t) if daily else (t + timedelta(seconds=int(every_s)) if every_s else t)
    m = {
        "id": new_id("msn"), "name": (name or text)[:80], "text": text, "project_id": project_id, "priority": int(priority),
        "at": _iso(_parse(at)), "every_s": int(every_s or 0), "daily": daily or "", "after": after or "",
        "retries": max(0, int(retries)), "retry_delay_s": max(0, int(retry_delay_s)), "max_runs": max(0, int(max_runs)),
        "enabled": True, "next_at": _iso(first), "runs": 0, "failures_in_row": 0, "last_ticket": "", "last_fired": "",
        "created": _iso(t), "history": [],
    }
    with _LOCK:
        items = _load(store)
        if after and not any(x["id"] == after for x in items):
            raise ValueError(f"mission « {after} » introuvable pour la dépendance")
        items.append(m)
        _save(store, items)
    return m


def _now() -> datetime:
    return now().astimezone()


def lst(store: Any) -> list[dict[str, Any]]:
    return _load(store)


def update(store: Any, mid: str, **fields: Any) -> dict[str, Any]:
    with _LOCK:
        items = _load(store)
        for m in items:
            if m["id"] == mid:
                m.update(fields)
                _save(store, items)
                return m
    raise KeyError(mid)


def remove(store: Any, mid: str) -> None:
    with _LOCK:
        items = _load(store)
        keep = [m for m in items if m["id"] != mid]
        if len(keep) == len(items):
            raise KeyError(mid)
        for m in keep:
            if m.get("after") == mid:
                m["after"] = ""
        _save(store, keep)


def _ticket_state(store: Any, ticket_id: str) -> str:
    if not ticket_id:
        return ""
    t = store.get(Ticket, ticket_id)
    return str(getattr(t.status, "value", t.status)) if t else "gone"


def _fire(engine: Any, store: Any, m: dict[str, Any], t: datetime, repeat: bool) -> str:
    res = engine.create_request_and_intake(m["text"], project_id=m.get("project_id"), source="api", author=f"mission:{m['id']}", force=True, priority=m.get("priority", 5))
    ticket = res["ticket"]
    m["last_ticket"] = ticket.id
    m["last_fired"] = _iso(t)
    if not repeat:
        m["runs"] += 1
        m["failures_in_row"] = 0
    m["history"] = (m.get("history") or [])[-19:] + [{"at": _iso(t), "ticket": ticket.id, "repeat": repeat}]
    engine.bus.emit("mission.fired", f"mission « {m['name']} » lancée" + (" (nouvel essai)" if repeat else ""), ticket_id=ticket.id,
                    data={"mission": m["id"], "run": m["runs"], "repeat": repeat})
    return ticket.id


def tick(host: Any, at: datetime | None = None) -> list[str]:
    """Fire what is due. Called by the orchestrator loop; never raises into it. Returns the tickets created."""
    engine = host.engine
    store = engine.store
    t = at or _now()
    created: list[str] = []
    with _LOCK:
        items = _load(store)
        changed = False
        by_id = {m["id"]: m for m in items}
        for m in items:
            if not m.get("enabled"):
                continue
            state = _ticket_state(store, m.get("last_ticket", ""))
            # the previous run is over: record its outcome once
            if m.get("last_ticket") and not m.get("settled") == m["last_ticket"] and state in ("done", "failed", "cancelled", "gone"):
                m["settled"] = m["last_ticket"]
                changed = True
                if state == "done":
                    m["failures_in_row"] = 0
                elif state in ("failed",):
                    m["failures_in_row"] = m.get("failures_in_row", 0) + 1
                    if m["failures_in_row"] <= m.get("retries", 0):
                        m["retry_at"] = _iso(t + timedelta(seconds=m.get("retry_delay_s", 0)))
                        engine.bus.emit("mission.retry_planned", f"mission « {m['name']} » : échec, nouvel essai prévu", ticket_id=m["last_ticket"], data={"mission": m["id"], "at": m["retry_at"]})
                    else:
                        engine.bus.emit("mission.failed", f"mission « {m['name']} » en échec ({m['failures_in_row']} essai(s))", ticket_id=m["last_ticket"], data={"mission": m["id"]})
            if state in {s.value for s in ACTIVE}:
                continue  # no overlap
            dep = by_id.get(m.get("after") or "")
            if dep is not None and _ticket_state(store, dep.get("last_ticket", "")) != "done":
                continue
            retry_at = _parse(m.get("retry_at"))
            due = _parse(m.get("next_at"))
            if retry_at is not None and retry_at <= t:
                m["retry_at"] = ""
                _fire(engine, store, m, t, repeat=True)
                created.append(m["last_ticket"])
                changed = True
                continue
            if due is None or due > t or (retry_at is not None):
                continue
            # a normal run
            if m.get("max_runs") and m["runs"] >= m["max_runs"]:
                m["next_at"] = ""
                changed = True
                continue
            _fire(engine, store, m, t, repeat=False)
            created.append(m["last_ticket"])
            nxt = next_fire(m, t)  # computed from NOW: a missed period fires once, not once per period
            if nxt is None or (m.get("max_runs") and m["runs"] >= m["max_runs"]):
                m["next_at"] = ""  # finished: stays enabled so that a failed last run can still be repeated
            else:
                m["next_at"] = _iso(nxt)
            changed = True
        if changed:
            _save(store, items)
    return created
