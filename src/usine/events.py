"""Event bus shared by the engine, the web dashboard and Discord.

Every event is first persisted (so a client that reconnects can catch up from the last id it saw),
then pushed to in-process subscribers. A subscriber that raises is logged and never breaks the engine.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable

from .contracts import Event
from .store import Store

log = logging.getLogger(__name__)


def verify_chain(store: Store) -> dict:
    """Verify the SHA-256 hash chain of the append-only event log (legacy unhashed prefix allowed)."""
    rows = store._cx.execute("SELECT id, doc FROM events ORDER BY id").fetchall()
    prev, checked, started = "", 0, False
    for row in rows:
        doc = json.loads(row["doc"])
        stored = doc.get("hash") or ""
        if not stored:
            if started:
                return {"ok": False, "checked": checked, "head": prev, "error": f"event {row['id']} has no hash after the chain started"}
            continue
        started = True
        ev = Event.model_validate({**doc, "id": row["id"]})
        if ev.prev_hash != prev:
            return {"ok": False, "checked": checked, "head": prev, "error": f"event {row['id']} prev_hash mismatch"}
        expected = hashlib.sha256(ev.model_dump_json(exclude={"id", "hash"}).encode("utf-8")).hexdigest()
        if expected != stored:
            return {"ok": False, "checked": checked, "head": prev, "error": f"event {row['id']} content hash mismatch"}
        prev, checked = stored, checked + 1
    return {"ok": True, "checked": checked, "head": prev, "error": ""}

Subscriber = Callable[[Event], None]


class EventBus:
    def __init__(self, store: Store):
        self.store = store
        self._subs: list[tuple[str, Subscriber]] = []
        self._lock = threading.Lock()
        self._cond = threading.Condition()

    def subscribe(self, fn: Subscriber, prefix: str = "") -> Callable[[], None]:
        """Call fn for every event whose type starts with prefix. Returns an unsubscribe function."""
        item = (prefix, fn)
        with self._lock:
            self._subs.append(item)

        def unsubscribe() -> None:
            with self._lock:
                if item in self._subs:
                    self._subs.remove(item)

        return unsubscribe

    def emit(self, type_: str, summary: str = "", **fields) -> Event:
        data = fields.pop("data", {})
        ev = self.store.append_event(Event(type=type_, summary=summary, data=data, **fields))
        with self._lock:
            subs = list(self._subs)
        for prefix, fn in subs:
            if ev.type.startswith(prefix):
                try:
                    fn(ev)
                except Exception:  # a broken listener must never stop the factory
                    log.exception("event subscriber failed on %s", ev.type)
        with self._cond:
            self._cond.notify_all()
        return ev

    def wait(self, after: int, timeout: float = 15.0) -> list[Event]:
        """Block until events newer than `after` exist (or timeout). Used by long-polling / SSE."""
        evs = self.store.events(after=after)
        if evs:
            return evs
        with self._cond:
            self._cond.wait(timeout)
        return self.store.events(after=after)
