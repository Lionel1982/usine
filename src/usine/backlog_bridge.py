"""Backlog bridge: hands items of the shared backlog file to the platform, and copies the platform status back.

See docs/spec-backlog-bridge.md. Rules implemented here:

- one circuit per item: an imported item gets `circuit = "platform"` and `platform_ticket` in the same file write,
  and the legacy writer skips platform items (`repo/writer.py: _eligible`);
- nothing is written unless `dry_run=False` is passed explicitly; `all_approved` is refused without `max_items`;
- the file is rewritten once per call, through a temporary file in the same folder, fsync, atomic rename, and the
  previous content is kept as `<file>.bak`; if that write fails, the tickets created by the call are cancelled;
- idempotent: an item already on the platform is skipped, and a live ticket whose `origin` is the item id is reused.

Legacy key names are never used here: they live in `backlog_map`.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from . import backlog_map as BM
from .backlog_map import BacklogItem
from .contracts import Decision, DecisionStatus, Project, RequestStatus, Task, Ticket, TicketStatus, now

DEFAULT_MAX_ITEMS = 5
LOCK_TIMEOUT_S = 10.0
LOCK_STALE_S = 60.0  # a lock file older than this is left by a crashed run and is removed
LEGACY_TMP_SUFFIX = ".tmp"  # old tools (entreprise/commun.py ecrire_backlog) write <file>.tmp then os.replace
COPIED_STATUSES = ("active", "waiting_decision", "done", "failed", "cancelled")
PRIORITY_RANK = {"high": 1, "medium": 2, "low": 3}
ACCEPTED_STATES = ("connected", "degraded", "unmanaged")  # unmanaged = project without a contract block


# ------------------------------------------------------------------ file safety


_SYNCING = threading.local()  # set while this thread holds the backlog lock (the subscriber then does nothing)


class BacklogLock:
    """Exclusive lock file next to the backlog (`<file>.lock`). The old tools take no lock (they write a temporary file
    and rename it), so this only serialises bridge runs; the read-modify-write window is kept as short as possible."""

    def __init__(self, path: str | Path, timeout_s: float = LOCK_TIMEOUT_S):
        self.lock_path = str(path) + ".lock"
        self.timeout_s = timeout_s
        self.held = False
        self.outer = True

    def __enter__(self) -> BacklogLock:
        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)  # exclusive creation
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.lock_path) > LOCK_STALE_S:
                        os.remove(self.lock_path)  # left by a crashed run
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"backlog lock {self.lock_path} not acquired within {self.timeout_s:.0f} s") from None
                time.sleep(0.1)
                continue
            self.held = True  # from here on, __exit__ removes the file whatever happens
            self.outer = not getattr(_SYNCING, "active", False)
            _SYNCING.active = True
            try:
                os.write(fd, f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S')}".encode())
            except OSError:
                pass  # the content is informative only
            finally:
                os.close(fd)
            return self

    def __exit__(self, *exc: Any) -> bool:
        if self.held:
            self.held = False
            if self.outer:
                _SYNCING.active = False
            try:
                os.remove(self.lock_path)
            except OSError:
                pass
        return False


class ConcurrentWriteError(RuntimeError):
    """The backlog file changed on disk between our read and our write (another writer, e.g. an old tool)."""


class ReadBackError(RuntimeError):
    """The file read back after the write does not hold what was written; the previous content was restored."""


def _digest(path: str | Path) -> str | None:
    import hashlib

    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except FileNotFoundError:
        return None


def _wait_legacy_tmp(path: str | Path, timeout_s: float = 5.0) -> None:
    """Best effort: while an old tool's `<file>.tmp` exists, a legacy write is in progress; wait a little for it."""
    deadline = time.monotonic() + timeout_s
    while os.path.exists(str(path) + LEGACY_TMP_SUFFIX) and time.monotonic() < deadline:
        time.sleep(0.1)


def _verify_written(path: str | Path, doc: dict[str, Any], imported: dict[str, str] | None = None) -> None:
    """Read-after-write check: same item count, and every imported id is on the platform with its ticket.
    On mismatch the `.bak` (previous content) is restored and ReadBackError is raised."""
    problem = ""
    try:
        back = BM.load_document(path)
        rows = BM.rows_by_id(back)
        if len(back.get("items") or []) != len(doc.get("items") or []):
            problem = f"item count {len(back.get('items') or [])} != {len(doc.get('items') or [])}"
        for iid, tid in (imported or {}).items():
            row = rows.get(iid)
            if problem:
                break
            if row is None:
                problem = f"item {iid} missing"
            elif BM.to_item(row).circuit != BM.PLATFORM or BM.to_item(row).platform_ticket != tid:
                problem = f"item {iid} not marked with ticket {tid}"
    except Exception as exc:  # unreadable file
        problem = f"file unreadable after write: {exc}"
    if problem:
        bak = str(path) + ".bak"
        if os.path.exists(bak):
            shutil.copy2(bak, str(path))
        raise ReadBackError(f"backlog read-back check failed ({problem}); previous content restored")


def _atomic_write(path: str | Path, doc: dict[str, Any], expected_digest: str | None = None) -> None:
    """Temporary file in the same folder, fsync, keep the previous file as `.bak`, atomic rename.
    Same JSON layout as the old tools (UTF-8, non-ASCII kept, indent 1). With `expected_digest` (sha256 of the file
    as it was read), the write is refused with ConcurrentWriteError if the file changed on disk meanwhile."""
    path = str(path)
    folder, name = os.path.split(os.path.abspath(path))
    tmp = os.path.join(folder, f".{name}.bridge.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        if expected_digest is not None:
            _wait_legacy_tmp(path)
            if _digest(path) != expected_digest:
                raise ConcurrentWriteError(f"{path} changed on disk since it was read; nothing written")
        if os.path.exists(path):
            shutil.copy2(path, path + ".bak")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


# ------------------------------------------------------------------ project connection


def _check_project(u: Any, project: Project) -> tuple[bool, str]:
    """(importable, reason). Uses `usine.connection.check_project` when available (application contract),
    otherwise a minimal local check of the declared MCP servers."""
    try:
        from .connection import check_project  # type: ignore[attr-defined]
    except ImportError:
        check_project = None
    if check_project is not None:
        st = check_project(u, project)
        state = str(getattr(st, "state", "connected"))
        if state in ACCEPTED_STATES:
            return True, state
        failed = [c for c in getattr(st, "checks", []) if not c.ok]
        if failed:
            return False, f"project {project.id} is {state}: {failed[0].name}: {failed[0].detail}"
        return False, f"project {project.id} is {state}"
    # fallback: no connection module yet
    if getattr(project, "contract", None) is None:
        return True, "unmanaged"
    reg = getattr(u, "registry", None)
    comps = getattr(reg, "components", {}) if reg is not None else {}
    for cid in project.mcp_servers:
        if cid not in comps:
            return False, f"project {project.id} is not_connected: component.installed: component {cid} not found in the registry"
        if not reg.is_enabled(cid):
            return False, f"project {project.id} is not_connected: component.enabled: component {cid} is disabled"
    return True, "connected"


# ------------------------------------------------------------------ selection


def _done(dep: str, rows: dict[str, dict[str, Any]]) -> bool:
    row = rows.get(dep)
    if row is None:
        return False
    it = BM.to_item(row)
    return it.status == "done" or it.platform_status == "done"


def _reason_not_importable(it: BacklogItem, app: str, excluded: set[str], rows: dict[str, dict[str, Any]]) -> str | None:
    if it.app != app:
        return f"belongs to application {it.app or '(none)'}"
    if it.circuit == BM.PLATFORM or it.platform_ticket:
        return "already on platform"
    if it.id in excluded:
        return "excluded"
    if it.status != "approved":
        return f"status is {it.status or '(none)'}, not approved"
    waiting = [d for d in it.after if not _done(d, rows)]
    if waiting:
        return "waiting for " + ", ".join(waiting)
    return None


def _mode(select: Any) -> tuple[str, list[str]]:
    if isinstance(select, dict):
        if "ids" in select:
            return "ids", [str(x) for x in select["ids"] or []]
        mode = str(select.get("mode", "next"))
    elif isinstance(select, (list, tuple)):
        return "ids", [str(x) for x in select]
    else:
        mode = str(select or "next")
    if mode not in ("next", "all_approved"):
        raise ValueError(f"unknown select mode {mode!r} (ids, next, all_approved)")
    return mode, []


def request_text(it: BacklogItem) -> str:
    """The item text imported whole, nothing summarised."""
    parts = [f"[{it.id}] {it.title}".rstrip(), it.summary, it.detail]
    return "\n\n".join(p for p in parts if p).strip() or f"[{it.id}]"


# ------------------------------------------------------------------ import


def import_items(
    u: Any,
    path: str | Path,
    app: str,
    select: Any = "next",
    dry_run: bool = True,
    max_items: int | None = None,
    excluded: list[str] | None = None,
    plan: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Capability `backlog.import`. Returns {"created": [...], "skipped": [...], "would_create": [...]}.

    `plan=True` also adds the first planning task (`plan.request`), as `engine.intake` does; by default the ticket is
    created active and empty, so the caller (or a recipe) decides how it is planned."""
    mode, ids = _mode(select)
    if mode == "all_approved" and not max_items:
        raise ValueError("select all_approved needs max_items (bulk import is refused)")
    if max_items is not None and max_items < 1:
        raise ValueError("max_items must be at least 1")
    limit = max_items or DEFAULT_MAX_ITEMS
    out: dict[str, list[dict[str, Any]]] = {"created": [], "skipped": [], "would_create": []}

    if dry_run:
        _import_locked(u, path, app, mode, ids, limit, excluded, plan, True, out)
    else:
        with BacklogLock(path):
            _import_locked(u, path, app, mode, ids, limit, excluded, plan, False, out)
    return out


def _import_locked(u, path, app, mode, ids, limit, excluded, plan, dry_run, out) -> None:
    read_digest = None if dry_run else _digest(path)
    doc = BM.load_document(path)
    rows = BM.rows_by_id(doc)
    project = u.store.get(Project, app)
    excl = set(excluded or []) | set(BM.excluded_ids(project.settings if project else None))

    chosen: list[BacklogItem] = []
    if mode == "ids":
        for iid in ids:
            if iid not in rows:
                out["skipped"].append({"item": iid, "reason": "not found in the backlog"})
                continue
            it = BM.to_item(rows[iid])
            why = _reason_not_importable(it, app, excl, rows)
            if why:
                out["skipped"].append({"item": iid, "reason": why})
            elif len(chosen) >= limit:
                out["skipped"].append({"item": iid, "reason": f"max_items {limit} reached"})
            else:
                chosen.append(it)
    else:
        pool = [BM.to_item(r) for r in rows.values()]
        pool = [it for it in pool if _reason_not_importable(it, app, excl, rows) is None]
        pool.sort(key=lambda it: (PRIORITY_RANK.get(it.priority, 3), it.id))
        chosen = pool[:limit]

    if chosen:
        if project is None:
            reason = f"project {app} not found"
            ok = False
        else:
            ok, reason = _check_project(u, project)
        if not ok:
            out["skipped"] += [{"item": it.id, "reason": reason} for it in chosen]
            chosen = []

    if dry_run:
        out["would_create"] = [{"item": it.id, "title": it.title, "text": request_text(it)} for it in chosen]
        return

    created_now: list[tuple[str, str | None]] = []  # (ticket id, request id) created by this call
    try:
        for it in chosen:
            ticket = _live_ticket(u, it.id, app)
            if ticket is None:
                ticket, req_id = _create(u, it, app, plan)
                created_now.append((ticket.id, req_id))
            BM.mark_platform(rows[it.id], ticket.id)
            out["created"].append({"item": it.id, "ticket": ticket.id})
        if out["created"]:
            _atomic_write(path, doc, expected_digest=read_digest)
            _verify_written(path, doc, {c["item"]: c["ticket"] for c in out["created"]})
    except BaseException:
        for tid, rid in created_now:
            _rollback(u, tid, rid)
        out["created"] = []
        raise
    for c in out["created"]:
        u.engine.bus.emit("backlog.imported", f"backlog item {c['item']} -> {c['ticket']}", ticket_id=c["ticket"], project_id=app, source="backlog-bridge", data=dict(c))


def _live_ticket(u: Any, item_id: str, app: str) -> Ticket | None:
    live = [t for t in u.store.find(Ticket, origin=item_id) if t.project_id == app and t.status not in (TicketStatus.CANCELLED,)]
    return live[0] if live else None


def _create(u: Any, it: BacklogItem, app: str, plan: bool) -> tuple[Ticket, str]:
    eng = u.engine
    text = request_text(it)
    req = eng.create_request(text, project_id=app, source="api", author="backlog-bridge")
    t = eng.create_ticket(f"[{it.id}] {it.title}"[:200], request_id=req.id, project_id=app, goal=text, origin=it.id)
    eng.activate(t.id)
    if plan:
        task = Task(
            ticket_id=t.id,
            title="Understand the request and plan the work",
            capability="plan.request",
            inputs={"request": text, "project_id": app, "attachments": []},
            priority=0,
        )
        eng.add_tasks(t.id, [task], created_by="backlog-bridge", reason=f"imported from backlog item {it.id}")
    return u.store.require(Ticket, t.id), req.id


def _rollback(u: Any, ticket_id: str, request_id: str | None) -> None:
    try:
        u.engine.cancel_ticket(ticket_id, reason="backlog write failed, import rolled back", by="backlog-bridge")
    except Exception:
        pass
    if request_id:
        try:
            u.engine.set_request_status(request_id, RequestStatus.CANCELLED)
        except Exception:
            pass


# ------------------------------------------------------------------ status flowing back


def sync_status(u: Any, path: str | Path, app: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Copy the status of each platform ticket back to its backlog item (one file write, only if something changed).
    Root `done` -> legacy status done. `failed` / `cancelled` -> a Decision is opened once; the circuit is NOT handed
    back automatically (see `hand_back`)."""
    out: dict[str, list[dict[str, Any]]] = {"updated": [], "decisions": []}
    with BacklogLock(path):
        doc = BM.load_document(path)
        changed = False
        stamp = now().isoformat()
        for row in BM.rows_by_id(doc).values():
            it = BM.to_item(row)
            if it.circuit != BM.PLATFORM or not it.platform_ticket or (app and it.app != app):
                continue
            t = u.store.get(Ticket, it.platform_ticket)
            if t is None:
                continue
            status = str(t.status.value if hasattr(t.status, "value") else t.status)
            if status not in COPIED_STATUSES:
                continue
            if status != it.platform_status:
                BM.set_platform_status(row, status, stamp)
                changed = True
                out["updated"].append({"item": it.id, "ticket": t.id, "status": status})
            if status == "done" and it.status != "done":
                BM.mark_delivered(row)
                changed = True
            if status in ("failed", "cancelled") and not row.get(BM.K_PLATFORM_FLAGGED):
                d = _open_failure_decision(u, it, t, status)
                row[BM.K_PLATFORM_FLAGGED] = d.id
                changed = True
                out["decisions"].append({"item": it.id, "decision": d.id})
            if status not in ("failed", "cancelled") and row.get(BM.K_PLATFORM_FLAGGED):
                row.pop(BM.K_PLATFORM_FLAGGED, None)  # retried and recovered
                changed = True
        if changed:
            _atomic_write(path, doc)
    return out


def _open_failure_decision(u: Any, it: BacklogItem, t: Ticket, status: str):
    for d in u.store.find(Decision, ticket_id=t.id, status=DecisionStatus.OPEN):
        if d.question.startswith(f"Backlog item {it.id} "):
            return d
    return u.engine.open_decision(
        t.id,
        f"Backlog item {it.id} ({it.title}): platform ticket {status}. What next?",
        [
            "Retry on the platform",
            "Hand the item back to the legacy circuit",
            "Close the item",
        ],
        recommended=0,
    )


def hand_back(path: str | Path, item_id: str) -> bool:
    """Explicit return of an item to the legacy circuit (never automatic). The platform ticket id is kept in
    `platform_history`. Returns False when the item is not on the platform."""
    with BacklogLock(path):
        doc = BM.load_document(path)
        row = BM.rows_by_id(doc).get(item_id)
        if row is None or BM.to_item(row).circuit != BM.PLATFORM:
            return False
        tid = row.pop(BM.K_PLATFORM_TICKET, None)
        if tid:
            row.setdefault("platform_history", []).append(tid)
        row[BM.K_CIRCUIT] = BM.LEGACY
        row.pop(BM.K_PLATFORM_FLAGGED, None)
        _atomic_write(path, doc)
    return True


# ------------------------------------------------------------------ event bus subscriber (opt-in)



def subscribe(u: Any, path: str | Path, app: str | None = None):
    """Run `sync_status` on every `ticket.status` event of a ticket imported from the backlog (`origin` set).
    Not wired by default: the caller decides (for example `usine serve` once the bridge is enabled). Returns the
    unsubscribe function. Re-entrant events (a decision opened by the sync itself) are ignored; the next event or the
    next explicit `sync_status` call picks them up."""

    def on_event(ev: Any) -> None:
        if getattr(_SYNCING, "active", False) or not ev.ticket_id:
            return
        t = u.store.get(Ticket, ev.ticket_id)
        if t is None or not t.origin:
            return
        sync_status(u, path, app=app)

    return u.bus.subscribe(on_event, prefix="ticket.status")
