"""24/12 (the owner, « Lot borné entre deux images »): the plans and reviews of OTHER tickets that need Ollama waited, one by one,
behind the ticket that holds the card (hours for 46 figurine plans). A bounded batch lets them through BETWEEN two image
steps of that ticket: ComfyUI is freed once, then the ready plans run one at a time, at most `planning.batch_max` of them
and for at most `planning.batch_seconds`. No image run is ever cut: the batch opens only when no ComfyUI/media run is going, and the
head's own next ComfyUI step simply waits until the batch is over. `planning.batch_lane` = false restores the old behaviour exactly."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from .contracts import Task, Ticket
from .contracts import now as _now

log = logging.getLogger("usine.plan_batch")

BATCH_MAX = 8  # plans (or reviews) per batch, meta `planning.batch_max`
BATCH_SECONDS = 480.0  # 8 minutes from the opening, meta `planning.batch_seconds`
BATCH_AGING_S = 45 * 60.0  # inside a card class, a task that waited this long goes first
BATCH_STARVED_S = 3 * 3600.0  # past this, a task goes before the classes (an old bench request is never left behind for ever)
BATCH_COOLDOWN_S = 600.0  # after a batch, no new one until the head has run an image step again (or this long)
BATCH_MAX_REFUSALS = 3  # plans admitted but refused by the resource manager / the card, before the batch gives up
BATCH_IDLE_S = 90.0  # a batch in which nothing could start (card refused) is closed after this


class PlanBatch:
    def __init__(self, orch: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self.o = orch
        self.clock = clock
        self.state: dict[str, Any] | None = None
        self.pick: str | None = None
        self.cooling: tuple[str | None, float] | None = None  # (head at the end of the last batch, when)

    # ------------------------------------------------------------------ settings
    def _meta(self, key: str, default: Any) -> Any:
        try:
            v = self.o.engine.store.meta_get(key, default)
        except Exception:
            return default
        return default if v is None else v

    def enabled(self) -> bool:
        return bool(self._meta("planning.batch_lane", True))

    # ------------------------------------------------------------------ what is going on the card
    def _comfy_running(self) -> bool:
        """A ComfyUI / media run is going (or its lock is held): the card is not between two image steps."""
        o = self.o
        try:
            _, _, locks = o.resources._used()
            if "comfyui" in locks:
                return True
        except Exception:
            pass
        for tid in list(o.inflight):
            t = o.engine.store.get(Task, tid)
            if t is not None and (str(t.capability).startswith(("media.", "content.video")) or o._uses_comfy(t)):
                return True
        return False

    def _ollama_busy(self) -> bool:
        """A text-model run (the head's own planning or review, or a batch plan) holds the ollama lock: no admission now."""
        try:
            _, _, locks = self.o.resources._used()
            return "ollama" in locks
        except Exception:
            return False

    def _eligible(self, t: Task, head: Any) -> bool:
        o = self.o
        if head is None or t.ticket_id == head.id:
            return False
        if not (t.capability == "plan.request" or str(t.capability).startswith("review.")):
            return False
        if o._fast_probe.get(t.id) is True:  # a plan with no model goes the processor way (fast lane), not through here
            return False
        if t.ticket_id in o._deferred:
            return False  # put aside by the reliability rule
        try:
            return bool(o._needs_gpu(t)) and not o._uses_comfy(t)
        except Exception:
            return False

    def _order(self, tasks: list[Task]) -> list[Task]:
        store = self.o.engine.store
        now = _now()

        def key(t: Task) -> tuple:
            ticket = store.get(Ticket, t.ticket_id)
            prio = getattr(ticket, "priority", 5)
            try:
                cls = self.o._card_class(ticket) if ticket is not None else 9  # the card class of the head's own queue (24/12)
            except Exception:
                cls = 9
            age = (now - t.created_at).total_seconds()
            # (starved, card class, aged, ticket priority, age): a person's request (class 0: direct, CLI, priority 0) goes before
            # automatic benches; waiting more than 45 min comes first inside a class; more than 3 h goes before the classes.
            return (0 if age > BATCH_STARVED_S else 1, cls, 0 if age > BATCH_AGING_S else 1, prio, t.created_at)

        return sorted(tasks, key=key)

    def _batch_running(self) -> bool:
        return bool(self.state) and any(i in self.o.inflight for i in self.state["ids"])

    # ------------------------------------------------------------------ the tick hook
    def tick(self, ready: list[Task]) -> None:
        """Called once per tick, right after the head is chosen. Never raises: a fault here gives the card back to the head."""
        try:
            self._tick(ready)
        except Exception:
            log.warning("plan batch failed, card given back to the head", exc_info=True)
            self.pick = None
            if self.state is not None:
                self._finish("erreur")

    def _tick(self, ready: list[Task]) -> None:
        o = self.o
        self.pick = None
        if not self.enabled():
            if self.state is not None:
                self._finish("désactivé")
            return
        head = o._head
        direct = head is not None and (o._direct(head) or o._card_class(head) < 0)
        st = self.state
        if st is not None:
            self._resolve_pending(st)  # what was admitted last tick and did not start was refused
        refused = st["refused"] if st else set()
        cands = [] if direct or head is None else self._order([t for t in ready if t.id not in refused and self._eligible(t, head)])
        if st is None:
            if self.cooling is not None:  # the head gets its image steps back before another batch opens
                if self._comfy_running() or (head is not None and head.id != self.cooling[0]) or self.clock() - self.cooling[1] > BATCH_COOLDOWN_S:
                    self.cooling = None
                else:
                    return
            if not cands or self._comfy_running() or self._ollama_busy() or o.gate is None:
                return
            self._open(head)
            st = self.state
            if st is None:
                return
        stop = st.get("stop")
        if not stop:
            if head is None:
                stop = "plus de tête"
            elif direct:
                stop = "demande directe"
            elif st["count"] >= int(self._meta("planning.batch_max", BATCH_MAX)):
                stop = "plafond de plans"
            elif st["refusals"] >= BATCH_MAX_REFUSALS and not self._batch_running():
                stop = "carte refusée aux plans"
            elif self.clock() - st["opened"] >= float(self._meta("planning.batch_seconds", BATCH_SECONDS)):
                stop = "plafond de temps"
            elif not cands and not self._batch_running():
                stop = "plus de plan prêt"
            if stop:
                st["stop"] = stop
        if st.get("stop"):
            if not self._batch_running():
                self._finish(st["stop"])  # a plan already started is never interrupted: the batch ends after it
            return
        if not self._batch_running() and self.clock() - st["activity"] > BATCH_IDLE_S:
            self._finish("carte refusée aux plans")
            return
        self.pick = None if self._ollama_busy() else (cands[0].id if cands else None)  # never beside a running text model

    def _open(self, head: Any) -> None:
        o = self.o
        try:
            o.gate.free_comfy()  # ComfyUI gives its memory back, once for the whole batch
        except Exception:
            log.warning("free_comfy failed: no batch", exc_info=True)
            return
        t = self.clock()
        self.state = {"opened": t, "activity": t, "count": 0, "ids": set(), "stop": None, "head": head.id,
                      "pending": None, "refused": set(), "refusals": 0}
        o.engine.bus.emit("plan.batch_started", f"lot de plans entre deux images (tête : {head.title[:60]})", ticket_id=head.id,
                          data={"head": head.id})

    def _finish(self, reason: str) -> None:
        st, self.state, self.pick = self.state, None, None
        if st is None:
            return
        self.cooling = (st.get("head"), self.clock())
        dur = self.clock() - st["opened"]
        if st["count"] == 0:  # nothing really started: not a batch, not counted as one
            try:
                self.o.engine.bus.emit("plan.batch_empty", f"lot sans plan ({reason}, {st['refusals']} refus)", ticket_id=st.get("head"),
                                       data={"plans": 0, "seconds": round(dur), "reason": reason, "refusals": st["refusals"]})
            except Exception:
                log.debug("batch empty event failed", exc_info=True)
            return
        store = self.o.engine.store
        store.meta_set("planning.batch_count", int(store.meta_get("planning.batch_count", 0) or 0) + 1)
        try:
            self.o.engine.bus.emit("plan.batch_finished", f"lot de plans terminé : {st['count']} plan(s) en {dur:.0f} s ({reason})",
                                   ticket_id=st.get("head"), data={"plans": st["count"], "seconds": round(dur), "reason": reason})
        except Exception:
            log.debug("batch finished event failed", exc_info=True)

    # ------------------------------------------------------------------ the _try_start hooks
    def admits(self, task: Task, req: Any = None) -> bool:
        """True when this plan/review may be tried although another ticket holds the card (it is the one picked for this tick). It is
        only counted when its run really starts (see `started`): a refusal by the resource manager or the card does not use up the cap."""
        st = self.state
        if st is None or st.get("stop") or self.pick != task.id or self._batch_running() or self._ollama_busy():
            return False
        if st["count"] >= int(self._meta("planning.batch_max", BATCH_MAX)):
            return False
        if req is not None:
            try:
                if self.o.resources.why_not(req):  # no room for the model now: wait, nothing consumed
                    return False
            except Exception:
                pass
        st["pending"] = task.id
        self.pick = None
        return True

    def started(self, task: Task) -> None:
        """Called once the run of `task` has really started (orchestrator, right after start_run)."""
        st = self.state
        if st is None or st.get("pending") != task.id:
            return
        st["pending"] = None
        st["count"] += 1
        st["ids"].add(task.id)
        st["activity"] = self.clock()
        store = self.o.engine.store
        store.meta_set("planning.batch_plans", int(store.meta_get("planning.batch_plans", 0) or 0) + 1)

    def _resolve_pending(self, st: dict[str, Any]) -> None:
        """A plan admitted last tick that did not start was refused further down (resource manager, card): never re-admit it in this
        batch, and give up after a few such refusals."""
        pid = st.get("pending")
        if pid and pid not in st["ids"]:
            st["refused"].add(pid)
            st["refusals"] += 1
        st["pending"] = None

    def holds_head(self, task: Task) -> str | None:
        """While a batch is open the head's own ComfyUI step waits (the card is on the text models): the reason, else None."""
        st = self.state
        if st is None:
            return None
        return f"lot de plans en cours ({st['count']}/{int(self._meta('planning.batch_max', BATCH_MAX))})"
