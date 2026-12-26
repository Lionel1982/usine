"""Orchestrator: the loop that turns READY tasks into runs on components.

Each tick: take READY tasks by priority, pick the best component, check permissions and resources,
start the run in a worker thread, and report the outcome to the engine. Nothing domain-specific
lives here: software, images, audio or data are all "a capability executed by a component".
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import degraded, drain, health, preempt, review, skills
from . import pause as PM
from .adapters.base import AdapterError, CardBusy, ModelUnavailable, PlanTooLargeError, Result, RunContext, TransientError
from .artifacts import ArtifactStore
from .contracts import Artifact, PermissionLevel, Request, ResourceRequirements, Run, RunStatus, Task, TaskStatus, Ticket, TicketStatus
from .engine import Engine, GraphError
from .flows import LIVE, order_rank
from .host import CardStopped, card_holder, card_info, clear_cut, pause_requested, request_cut, stop_card, usual_hold, want_card
from .host import job as card_job
from .overview_board import bench_pause
from .registry import Candidate, Registry
from .resources import ResourceManager

log = logging.getLogger(__name__)

WATCHDOG_GRACE_S = 5.0  # extra wall clock the watchdog grants beyond a component's own timeout_s


def failure_kind_of(error: AdapterError) -> str:
    """How a component failure is recorded: "size" (the work is too big for one ticket: the engine may re-split a
    child), "environment" (a server or tool is not there: not a quality failure of the component), else "component"."""
    from .connection import is_connection_error

    if isinstance(error, PlanTooLargeError):
        return "size"
    if isinstance(error, ModelUnavailable):
        return "environment"
    return "environment" if is_connection_error(str(error)) else "component"


def ensure_task_agent(store: Any, home: str | Path | None, task: Task) -> Task:
    """Attribue la tâche au rôle de métier qui porte sa capacité, sans jamais remplacer un agent_id présent.

    Jamais bloquant : toute erreur laisse la tâche inchangée.
    """
    params = task.params if isinstance(task.params, dict) else {}
    if str(params.get("agent_id") or "").strip():
        return task
    if not home:
        return task
    try:
        from . import agent_roster

        profile = agent_roster.agent_for_task(home, task)
        if not isinstance(profile, dict):
            return task
        agent_id = str(profile.get("agent_id") or "").strip()
        if not agent_id:
            return task
        updated = task.model_copy(update={"params": {**params, "agent_id": agent_id}})
        store.put(updated)
        return updated
    except Exception:
        log.warning("attribution d'agent impossible pour la tâche %s", getattr(task, "id", "?"), exc_info=True)
        return task


FAST_LANE_PROBES_PER_TICK = 3  # a probe takes a second or two: a few per tick, never the whole queue at once
MANUAL_ORDER_KEY = "manual_order"  # list of ticket ids, first = next to get the card (set from the dashboard, #/ordre)


class Orchestrator:
    def __init__(
        self,
        engine: Engine,
        registry: Registry,
        resources: ResourceManager,
        artifacts: ArtifactStore,
        workdir: str | Path,
        max_parallel: int = 3,
        settings=None,
        gate=None,
        home: str | Path | None = None,
    ):
        self.engine = engine
        self.registry = registry
        self.resources = resources
        self.artifacts = artifacts
        self.workdir = Path(workdir)
        self.transient_pause_s = 10.0  # pause before retrying after a backend failure
        self.card_busy_pause_s = 30.0  # pause before asking again for a card someone else holds
        self.card_busy_max_pause_s = 600.0  # the pause doubles at each refusal in a row, up to this
        self._card_busy_streak: dict[str, int] = {}
        self.model_wait_s = 30.0  # pause before retrying a step whose Ollama model is absent (no attempt counted)
        self.settings = settings
        self.gate = gate  # host.GpuGate: the Studio has priority on the GPU
        self.home = Path(home) if home else None
        self.paused = False
        self._gpu_block: tuple[str, str] | None = None
        self._gpu_checked = False
        self._head: Ticket | None = None
        self._deferred: dict[str, str] = {}  # ticket id -> why it waits (reliability rule), refreshed at each tick
        self._deferred_logged: dict[str, str] = {}
        self._records: list[dict[str, Any]] = []
        self._records_at = -1e9
        self._fast_probe: dict[str, bool] = {}  # task id -> can this planning be done without any model (probed once)
        self._fast_tasks: set[str] = set()  # the plannings started in the fast lane
        self._probes_left = 0
        from .plan_batch import PlanBatch

        self.batch = PlanBatch(self)  # 24/12: bounded batch of plans between two image steps
        self._install_failed: set[str] = set()
        try:  # the Capability Engine reaches the registry and the bus of this factory through this binding
            from . import capability_engine

            capability_engine.bind(self)
            degraded.recovered("capability_engine.bind")
        except Exception as e:  # never blocks the factory, but says so (and is retried by tick)
            degraded.failed("capability_engine.bind", e)
            degraded.register_retry("capability_engine.bind", lambda: __import__("usine.capability_engine", fromlist=["bind"]).bind(self))
        self._preempted: dict[str, float] = {}  # occupant -> when to cut it if it is still there (0 = already cut)
        self.last_preempt: dict | None = None  # shown on the dashboard
        self.last_machine: dict | None = None  # RAM/commit guard state shown on the dashboard
        self._machine_state = "ok"
        self._cuts: dict[str, list[float]] = {}  # head ticket -> when it cut an occupant (breaker against cut loops)
        self.pool = ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix="run")
        self.max_parallel = max_parallel
        self.inflight: dict[str, Future] = {}  # task_id -> future
        self._run_deadlines: dict[str, tuple[str, float]] = {}
        self._waiting_reason: dict[str, str] = {}  # task_id -> last reason it could not start (dedup events)
        self._stop = threading.Event()
        self._wake = threading.Event()
        engine.bus.subscribe(lambda ev: self._wake.set(), prefix="")

    # ------------------------------------------------------------------ loop

    def tick(self) -> int:
        """Start as many runs as possible now. Returns the number started."""
        self._watchdog()
        self.inflight = {k: f for k, f in self.inflight.items() if not f.done()}
        if self._machine_guard():
            return 0
        if self._check_pause():
            return 0
        self._gpu_block = None
        self._gpu_checked = False
        self._probes_left = FAST_LANE_PROBES_PER_TICK
        self._autonomy_tick()
        try:  # Capability Engine: queued acquisitions, degraded skills, evidence cards (never blocks the loop)
            from . import capability_engine

            capability_engine.tick(self)
            degraded.recovered("capability_engine.tick")
        except Exception as e:
            degraded.failed("capability_engine.tick", e)
        degraded.retry_due()
        try:  # scheduled / recurring missions become ordinary tickets (never blocks the loop)
            from . import missions

            missions.tick(self)
        except Exception:
            import logging

            logging.getLogger("usine.missions").warning("missions tick failed", exc_info=True)
        self._meta_tick()
        self._nonconforming_tick()
        from . import stale_plans

        stale_plans.tick(self)  # 25/12: a queued ticket planned before the factory learned is planned again before it starts
        started = 0
        ready = self.engine.ready_tasks()
        self._head = self._card_head(ready)
        if self._head is not None:  # the card stays with it between its steps: the code factory waits too
            want_card(90)
        self.batch.tick(ready)
        for task in ready:
            if len(self.inflight) >= self.max_parallel:
                break
            if task.id in self.inflight:
                continue
            if self._try_start(task):
                started += 1
                try:
                    from . import arbitration
                    from .events import EventBus

                    ticket = self.engine.store.get(Ticket, task.ticket_id)
                    if ticket is not None:
                        info = arbitration.describe(task, self.engine.store.find(Task, ticket_id=task.ticket_id), ticket)
                        EventBus(self.engine.store).emit(
                            "task.arbitrated", f"arbitrage : {info['why']}",
                            ticket_id=task.ticket_id, task_id=task.id, data=info,
                        )
                except Exception:
                    logging.getLogger("usine.arbitration").warning("arbitration decision not emitted", exc_info=True)
        return started

    def _autonomy_tick(self) -> None:
        """Zéro attente: the factory never blocks on a question; after the delay the recommendation is taken."""
        cfg = getattr(self.settings, "autonomy", None)
        if cfg is None or not cfg.enabled:
            return
        try:
            self.engine.auto_answer_stale_decisions(cfg.decision_delay_s)
        except Exception:
            import logging

            logging.getLogger("usine.autonomy").warning("autonomy tick failed", exc_info=True)

    def _meta_tick(self) -> None:
        """Evaluate product goals only between real waves (never while a task is running)."""
        try:
            from . import meta

            meta.after_wave(self)
        except Exception:
            import logging

            logging.getLogger("usine.meta").warning("meta tick failed", exc_info=True)
        try:  # PLAN-004: compare the initial attempt with the retry once the ticket is terminal
            from . import attempts

            attempts.collect_finished(self)
        except Exception:
            import logging

            logging.getLogger("usine.attempts").warning("attempt comparison tick failed", exc_info=True)
        try:
            from .agent_profiles import collect_finished

            collect_finished(self)
        except Exception:
            import logging

            logging.getLogger("usine.agent_profiles").warning("agent profile tick failed", exc_info=True)
        try:  # 21/12: the learning hook only collects facts about finished tickets; off unless switched on
            from . import experience

            experience.collect_finished(self)
        except Exception:
            import logging

            logging.getLogger("usine.experience").warning("experience tick failed", exc_info=True)
        try:  # MEM-001: every delivered ticket feeds cumulative memory, not only the reference runner
            from . import memory

            memory.collect_finished(self)
        except Exception:
            import logging

            logging.getLogger("usine.memory").warning("memory tick failed", exc_info=True)
        try:  # SKILL-004: successful tickets produce a pending SKILL.md for human review
            from . import skill_docs

            skill_docs.collect_finished(self)
        except Exception:
            import logging

            logging.getLogger("usine.skill_docs").warning("skill proposal tick failed", exc_info=True)
        try:  # nanolize : mesure les projets qui ont changé et PROPOSE les simplifications à intérêt mesurable (n'exécute jamais)
            from . import simplify

            simplify.collect_finished(self)
        except Exception:
            import logging

            logging.getLogger("usine.simplify").warning("simplify tick failed", exc_info=True)

    def run_forever(self, poll_s: float = 1.0) -> None:
        self.engine.recover()
        while not self._stop.is_set():
            if not drain.requested.is_set():  # a restart waits: start nothing new
                self.tick()
            self._wake.wait(poll_s)
            self._wake.clear()

    def run_until_idle(self, timeout_s: float = 600) -> None:
        """Run until no task is running or startable (tests, CLI --once)."""
        self.engine.recover()
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            started = self.tick()
            busy = [f for f in self.inflight.values() if not f.done()]
            if not started and not busy:
                # a run releases its resources just before its future completes: look once more before stopping
                if self.tick() == 0 and not [f for f in self.inflight.values() if not f.done()]:
                    return
                continue
            self._wake.wait(0.05)
            self._wake.clear()
        raise TimeoutError("orchestrator still busy")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.pool.shutdown(wait=True, cancel_futures=False)

    def _watchdog(self) -> None:
        """Stop runs whose wall clock deadline passed, even if an adapter hangs.

        The adapter remains isolated in its worker; the graph is never left
        believing that a permanently blocked run is still legitimate work.
        """
        now_mono = time.monotonic()
        for task_id, (run_id, deadline) in list(self._run_deadlines.items()):
            future = self.inflight.get(task_id)
            if future is None or future.done():
                self._run_deadlines.pop(task_id, None)
                continue
            if now_mono < deadline:
                continue
            self.engine.timeout_run(run_id, "watchdog timeout: adapter did not return before its deadline")
            future.cancel()
            self._run_deadlines.pop(task_id, None)
            self.inflight.pop(task_id, None)

    # ------------------------------------------------------------------ sharing the machine

    def _check_pause(self) -> bool:
        """PAUSE file in the factory home: finish what runs, start nothing, free the GPU."""
        glob = PM.active()  # 19/12: global pause (button on the Overview): nothing starts, nothing loads the card
        want = glob or (bool(self.home) and pause_requested(self.home))
        if want and not self.paused:
            self.paused = True
            self.engine.bus.emit("factory.paused", "pause globale : rien ne démarre, la carte reste libre" if glob else "PAUSE file present: finishing current work, taking nothing new")
            if self.gate:
                self.gate.unload_once("pause")
        elif not want and self.paused:
            self.paused = False
            if self.gate:
                self.gate.episode_over("pause")
            self.engine.bus.emit("factory.resumed", "PAUSE file removed: work resumes")
        return self.paused

    def _machine_guard(self) -> bool:
        """Continuous RAM/commit guard: low headroom pauses new starts, critical pressure cuts the model on the card.

        A cut run is interrupted normally: its task returns to READY and will resume once memory is healthy again.
        """
        cfg = getattr(self.settings, "machine", None)
        if cfg is not None and not getattr(cfg, "enabled", True):
            return False
        sample = health.snapshot()
        verdict = health.with_hysteresis(self._machine_state, health.assess(sample, cfg), sample, cfg)
        state = verdict["state"]
        self.last_machine = {**verdict, "at": time.time()}
        if state != self._machine_state:
            self._machine_state = state
            summary = "Mémoire machine : " + state + (" — " + "; ".join(verdict["reasons"]) if verdict["reasons"] else "")
            log.warning(summary)
            try:
                self.engine.bus.emit("machine.pressure", summary, data=verdict)
            except Exception:
                log.debug("machine pressure event failed", exc_info=True)
        if state == "critical":
            info = card_info()
            if info and not info.get("stopping"):
                try:
                    self.engine.bus.emit(
                        "machine.guard_cut",
                        "pression mémoire critique : le modèle en cours est interrompu et remis en file",
                        ticket_id=info.get("ticket_id"), data=verdict,
                    )
                except Exception:
                    log.debug("machine guard event failed", exc_info=True)
                stop_card("pression mémoire critique de la machine")
            return True
        return state == "warn"

    def _gpu_blocked(self) -> tuple[str, str] | None:
        """Checked at most once per tick, only when a GPU task is ready."""
        if not self.gate:
            return None
        if not self._gpu_checked:
            self._gpu_checked = True
            self._gpu_block = self.gate.blocked()
            if self._gpu_block:
                self.gate.unload_once(self._gpu_block[0])
            else:
                self.gate.episode_over("comfy")
        return self._gpu_block

    # ------------------------------------------------------------------ one card, one line

    def _needs_gpu(self, task: Task) -> bool:
        cands, _ = self.registry.candidates(task)
        for c in cands:
            m = c.manifest
            req = task.requirements.merge(m.requirements)
            if not _refused(task, m.id) and (req.gpu_vram_mb or "ollama" in req.exclusive or m.execution.adapter == "ollama"):
                return True
        return False

    def _card_head(self, ready: list[Task]) -> Ticket | None:
        """16/12 (the owner: another project took the card between step n and n+1 of a more urgent one): the card belongs to
        ONE ticket until it has no card step left, or a more urgent one arrives. Order: a direct request of an
        application first, then priority (0 first), then the one already started, then the oldest request."""
        store = self.engine.store
        busy = {t.ticket_id for t in ready} | {t.ticket_id for t in store.find(Task, status=TaskStatus.RUNNING)}
        cands: list[tuple[tuple, Ticket]] = []
        manual = {tid: i for i, tid in enumerate(store.meta_get(MANUAL_ORDER_KEY, []) or [])}
        for tid in busy:
            ticket = store.get(Ticket, tid)
            if ticket is None or ticket.status != TicketStatus.ACTIVE:
                continue
            tasks = store.find(Task, ticket_id=tid)
            todo = [t for t in tasks if t.status in (TaskStatus.PENDING, TaskStatus.READY, TaskStatus.RUNNING)]
            if not any(self._needs_gpu(t) or self._uses_comfy(t) for t in todo):
                continue
            root = ticket
            for _ in range(10):
                parent = store.get(Ticket, root.parent_id) if root.parent_id else None
                if parent is None:
                    break
                root = parent
            started = any(t.status not in (TaskStatus.PENDING, TaskStatus.READY) and t.capability != "plan.request" for t in tasks)
            cls = self._card_class(ticket)
            if ticket.id in manual and cls >= 0:
                cls = -0.5 + manual[ticket.id] * 1e-6  # hand-made order (24/12, the owner): before direct requests, never before an application's quick request
            key = (cls, ticket.priority, not started, root.created_at, ticket.created_at, ticket.id)
            cands.append((key, ticket))
        self._deferred = {}
        if not cands:
            return None
        cands.sort(key=lambda c: c[0])
        try:
            cands = self._apply_reliability(cands)
        except Exception:  # noqa: BLE001 - measuring the factory's reliability must never stop the factory
            logging.getLogger("usine.reliability").warning("reliability rule skipped", exc_info=True)
        return cands[0][1] if cands else None

    def _apply_reliability(self, cands: list[tuple[tuple, Ticket]]) -> list[tuple[tuple, Ticket]]:
        """24/12 (the owner): the factory sticks to a complex ticket before it has shown it can do simple ones, and keeps the card
        for a ticket that fails again and again for the same reason (usine/reliability.py). A ticket put aside waits WITHOUT
        any question, its reason visible in the dashboard; the simple tickets of its kind go first (practice). It passes when
        the rate is back, when it was forced, or when nothing else can use the card: time alone never lets it through."""
        from . import reliability

        store = self.engine.store
        if time.monotonic() - self._records_at > 60:  # finished tickets change slowly: no need to read them at every tick
            self._records, self._records_at = reliability.records(store), time.monotonic()
        recs = self._records
        keep: list[tuple[tuple, Ticket]] = []
        aside: dict[str, str] = {}
        weak: set[str] = set()  # kinds of work whose simple tickets have not been reliable
        for key, t in cands:
            why = None
            if t.flow != LIVE and t.id not in (store.meta_get(reliability.FORCED_KEY, []) or []):
                why = reliability.cooldown_for(store, t.id)
                if not why and (found := reliability.unproven_for(store, t.id, recs)):
                    why = reliability.reason_unproven(*found)
                    weak.add(found[0])
            if why:
                aside[t.id] = why
            else:
                keep.append((key, t))
        if not aside:
            return cands
        if weak:
            # practice: the simple or medium tickets of that kind already waiting go first, else an old simple request is replayed
            practising = set()
            for _key, t in keep:
                caps = reliability._capabilities(store, t.id)
                if weak & set(reliability.kinds_of(caps)) and reliability.band_of(caps) != reliability.COMPLEX and not reliability.is_practice(store, t.id):
                    practising.add(t.id)
            # practice breaks ties only: it never passes a ticket of higher priority (the figurines, the game) or a person's direct request
            keep.sort(key=lambda c: (c[0][0], c[0][1], c[1].id not in practising, *c[0][2:]))
            covered = {k for _, t in keep if t.id in practising for k in reliability.kinds_of(reliability._capabilities(store, t.id))}
            under_way = bool(practising)
            for kind in sorted(weak - covered):
                if reliability.practice(self.engine, kind):
                    under_way = True
            if not keep and not under_way:
                return cands  # nothing to practise on and nobody else wants the card: the ticket goes on
        elif not keep:
            return cands  # only a rest period and nobody else wants the card: it goes on rather than idling
        self._deferred = aside
        for tid, why in aside.items():
            if self._deferred_logged.get(tid) != why:
                self._deferred_logged[tid] = why
                self.engine.bus.emit("ticket.deferred", why, ticket_id=tid, data={"reason": why})
        return keep

    def _card_class(self, ticket: Ticket) -> int:
        """Where a ticket stands in the card queue before its priority counts. A person's request (dashboard, application or
        CLI) comes first; so does a ticket of priority 0, the most urgent there is (24/12, the owner: the figurines, filed by a bench,
        waited behind every web request whatever its priority). Then the flows in their usual order."""
        if ticket.flow == LIVE:
            return -1  # an application's quick request keeps the absolute priority (the owner, 16/12), even over priority 0
        if self._direct(ticket) or self._typed_in_cli(ticket) or ticket.priority == 0:
            return 0
        return order_rank(ticket.flow)

    @staticmethod
    def _automatic(author: str) -> bool:
        """Who files requests without being a person: the factory itself, its judge (a follow-up it made after a verdict), a bench."""
        author = str(author or "").strip().lower()
        return author in ("usine", "usine (auto)", "juge") or author.startswith(("banc", "bench"))

    def _direct(self, head: Ticket | None) -> bool:
        """A request of an application, or one typed by a person in the dashboard (17/12, the owner: nothing a person asks
        for may sit behind background work): it takes the card, unless what holds it ends in a moment."""
        if head is None:
            return False
        if head.flow == LIVE:
            return True
        req = self.engine.store.get(Request, head.request_id) if head.request_id else None
        if not req or req.source != "web":
            return False
        # Benchmark/automation requests are submitted through the web API too, but they are not a person typing
        # in the dashboard: treating them as direct lets a 48-prompt bench starve real delivery/QC recoveries.
        # 24/12: nor is the judge's follow-up ("v2 : modele 3D" took the card from the figurines).
        return not self._automatic(req.author)

    def _typed_in_cli(self, ticket: Ticket | None) -> bool:
        """24/12: a request a person files with `usine request` / `usine evolve` is as much a person's ask as one typed in the
        dashboard, so it competes by PRIORITY with those instead of sitting behind every web request whatever its priority
        (a priority-0 game ticket waited 8 hours behind priority-1 web tests). It only orders the queue: it never cuts a
        production already holding the card (that stays reserved to `_direct`)."""
        if ticket is None:
            return False
        req = self.engine.store.get(Request, ticket.request_id) if ticket.request_id else None
        if not req or req.source != "cli":
            return False
        return not self._automatic(req.author)

    def _uses_comfy(self, task: Task) -> bool:
        cands, _ = self.registry.candidates(task)
        return any("comfyui" in task.requirements.merge(c.manifest.requirements).exclusive for c in cands)

    # ------------------------------------------------------------------ a direct request takes the place

    CUT_LIMIT = 8
    CUT_WINDOW_S = 600

    def _make_room(self, task: Task, head: Ticket) -> None:
        """What holds the card for something else is cut, or left to end if that is a matter of seconds."""
        cfg = getattr(self.settings, "preempt", None)
        if cfg is not None and not cfg.enabled:
            return
        grace = cfg.grace_s if cfg is not None else preempt.GRACE_S
        found = self._occupant(head)
        if found is None:
            return
        key, what, remaining, load_s, same, ticket_id = found(task)
        now = time.monotonic()
        if key in self._preempted:
            late = self._preempted[key]
            if late and now >= late and ticket_id is None:  # waited for it, and it is still there
                self._preempted[key] = 0.0
                stop_card("a direct request takes the card")
                self._say_preempt(head, what, preempt.Choice("cut", 0.0, "did not end in time"))
            return
        # 17/12: a cut loop (6581 cuts in 2 h) made Ollama start and kill a 26B model every second and drained the PC's RAM:
        # one head ticket may cut at most CUT_LIMIT times per CUT_WINDOW_S, whatever the reason
        recent = [t for t in self._cuts.get(head.id, []) if now - t < self.CUT_WINDOW_S]
        if len(recent) >= self.CUT_LIMIT:
            self._cuts[head.id] = recent
            if self._preempted.get("breaker:" + head.id, 0.0) + 60 < now:  # said once a minute at most
                self._preempted["breaker:" + head.id] = now
                log.warning("direct request %s cut %d times in %ds: not cut again for now", head.id, len(recent), self.CUT_WINDOW_S)
            return
        choice = preempt.decide(remaining, load_s, same, grace)
        if choice.action == "cut" or ticket_id is not None:
            self._cuts[head.id] = recent + [now]
        self._preempted[key] = now + choice.wait_s + 5 if choice.action == "wait" else 0.0
        if ticket_id is not None:  # a media step of the platform: it stops itself, at the latest between two prompts
            request_cut(ticket_id, "a direct request takes the card", choice.wait_s + 5 if choice.action == "wait" else 0.0)
        elif choice.action == "cut":
            stop_card("a direct request takes the card")
        self._say_preempt(head, what, choice)

    def _occupant(self, head: Ticket):
        """A function giving (key, label, remaining_s, reload_s, same_model, media ticket id or None), or None."""
        store = self.engine.store

        def live(ticket_id: str) -> bool:
            # 17/12: what holds the card for a direct request (an application's, or one typed by a person, the head's own
            # steps included) is never cut for it: the judge of "v2 : personnage 3D" was cut 6581 times by its own ticket
            t = store.get(Ticket, ticket_id) if ticket_id else None
            return t is not None and (t.id == head.id or self._direct(t))

        hold = card_info()
        if hold and not live(str(hold.get("ticket_id") or "")):

            def from_card(task: Task):
                model, role = str(hold.get("model") or ""), str(hold.get("role") or "")
                usual = usual_hold(role, model)
                remaining = None if usual is None else max(0.0, usual - (time.time() - hold["since"]))
                loads = preempt.load_times(self.home) if self.home else {}
                cands, _ = self.registry.candidates(task)
                wanted = cands[0].manifest.execution.config.get("model") if cands else None
                what = str(hold.get("title") or hold.get("ticket") or hold.get("label") or "a generation")
                key = f"card:{hold['since']}"
                return key, what, remaining, loads.get(model, preempt.OLLAMA_LOAD_S), bool(model) and model == wanted, None

            return from_card
        for other in store.find(Task, status=TaskStatus.RUNNING):
            if other.ticket_id == head.id or live(other.ticket_id) or not self._uses_comfy(other):
                continue

            def from_media(task: Task, other=other):
                kind = other.capability.rsplit(".", 1)[-1]
                remaining = _media_remaining(self.home, other.ticket_id)
                same = task.capability == other.capability
                load = preempt.COMFY_LOAD_S.get(kind, preempt.COMFY_LOAD_S["workflow"])
                return f"media:{other.id}:{other.attempts}", other.title, remaining, load, same, other.ticket_id

            return from_media
        return None

    def _say_preempt(self, head: Ticket, what: str, choice: preempt.Choice) -> None:
        verb = f"waiting {choice.wait_s:.0f} s for" if choice.action == "wait" else "cutting"
        self.last_preempt = {
            "action": choice.action,
            "wait_s": round(choice.wait_s),
            "what": what,
            "for": head.title,
            "reason": choice.reason,
            "at": time.time(),
        }
        self.engine.bus.emit(
            "card.preempt",
            f"{head.title[:50]}: {verb} {what[:50]} ({choice.reason})",
            ticket_id=head.id,
            data=self.last_preempt,
        )

    # ------------------------------------------------------------------ one task

    def _note_waiting(self, task: Task, reason: str) -> None:
        if self._waiting_reason.get(task.id) != reason:
            self._waiting_reason[task.id] = reason
            self.engine.bus.emit(
                "task.waiting", f"{task.title}: {reason}", ticket_id=task.ticket_id, task_id=task.id, data={"reason": reason}
            )

    # ------------------------------------------------------------------ skills (usine/skills.py)

    def _acquire(self, task: Task) -> None:
        """The owner said yes to a new provider on this step: add it, test it, keep it only if the test passes."""
        if not self.home:
            return
        source = skills.asked_to_install(task, self.home)
        if source is None or source.manifest.id in self.registry.components or source.id in self._install_failed:
            return
        ok, detail = skills.install(self.registry, self.home, source)
        if ok:
            skills.forget_gap(self.engine.store, task.capability)
            self.engine.bus.emit(
                "skill.acquired",
                f"{source.title}: tested and added",
                ticket_id=task.ticket_id,
                task_id=task.id,
                data={
                    "component": source.manifest.id,
                    "qualification": "adapter availability and representative initialization passed",
                    "capabilities": source.provides,
                },
            )
        else:
            self._install_failed.add(source.id)
            self.engine.bus.emit(
                "skill.install_failed", f"{source.title}: test failed ({detail})", ticket_id=task.ticket_id, task_id=task.id
            )

    def _learn(self, task: Task, component_id: str, ok: bool, detail: str = "", duration_s: float = 0.0) -> None:
        if self.home and not task.capability.startswith("plan."):
            try:  # Skill Registry: production result of the skill that ran this step (uses, successes, duration)
                from . import capability_engine

                capability_engine.record_production(self, task, component_id, ok, duration_s, detail)
            except Exception as e:  # the skill registry then misses this run: visible as a degraded feature
                degraded.failed("capability_engine.record_production", e)
            ticket = self.engine.store.get(Ticket, task.ticket_id)
            skills.remember(self.home, task.capability, component_id, ok, detail, ticket.title if ticket else "")

    def _try_start(self, task: Task) -> bool:
        self._acquire(task)
        cands, ruled_out = self.registry.candidates(task)
        if not cands:
            if any(c.name == task.capability for m in self.registry.components.values() for c in m.capabilities) and all(
                "already failed" in r for r in ruled_out
            ):
                # every capable component already failed: look for another way before giving up (Capability Engine)
                try:
                    from . import capability_engine

                    if capability_engine.hold_for_alternative(self, task, ruled_out):
                        self._note_waiting(task, f"searching for an alternative skill for {task.capability} ({'; '.join(ruled_out[:2])})")
                        return False
                except Exception as e:
                    degraded.failed("capability_engine.hold_for_alternative", e)
                runs = sorted(self.engine.store.find(Run, task_id=task.id, status=RunStatus.FAILED), key=lambda r: r.started_at)
                last = f"; last error: {runs[-1].error[:300]}" if runs else ""
                self.engine.fail_task(task.id, f"every capable component already failed ({len(ruled_out)}){last}")
                return False
            self._note_waiting(task, f"no available component for {task.capability}" + (f" ({'; '.join(ruled_out)})" if ruled_out else ""))
            if self.home and task.status == TaskStatus.READY:
                taken = False
                try:  # a gap the engine can fill alone (free, local, testable) is researched and acquired, not put to the owner
                    from . import capability_engine

                    taken = capability_engine.on_gap(self, task, ruled_out)
                except Exception:
                    taken = False
                if not taken:
                    skills.note_gap(self.engine, self.registry, self.home, task, ruled_out)
            return False
        for cand in cands:
            m = cand.manifest
            if _refused(task, m.id):
                continue
            if m.execution.adapter == "mcp":
                from . import consent

                verdict = consent.assess(task.capability)
                if verdict["requires_consent"] and not consent.is_approved(task, m.id, self.engine.store, task.ticket_id):
                    if task.status == TaskStatus.READY:
                        self.engine.open_decision(
                            task.ticket_id,
                            f"Allow {m.id} to run “{task.title}”? MCP tool classified {verdict['level']} risk ({', '.join(verdict['reasons'])}): explicit consent required.",
                            [f"Allow {m.id}", f"Not {m.id}"],
                            recommended=1,
                            task_id=task.id,
                        )
                    return False
            if m.permission == PermissionLevel.RED and not _approved(task, m.id):
                if task.status == TaskStatus.READY:
                    self.engine.open_decision(
                        task.ticket_id,
                        f"Allow {m.id} to run “{task.title}”? Its permission level is red ({', '.join(m.scopes) or 'no scope declared'}).",
                        [f"Allow {m.id}", f"Not {m.id}"],
                        recommended=0,
                        task_id=task.id,
                    )
                return False
            req = task.requirements.merge(m.requirements)
            fast = self._plan_fast_lane(task, m)
            if fast:  # 24/12: a planning that needs no model does not wait for the card: it runs on the processor
                req = ResourceRequirements(gpu_vram_mb=0, cpu_slots=1, exclusive=[], network=req.network)
            head, comfy = self._head, "comfyui" in req.exclusive
            why_aside = self._deferred.get(task.ticket_id)
            if why_aside and (comfy or req.gpu_vram_mb or "ollama" in req.exclusive or m.execution.adapter == "ollama"):
                self._note_waiting(task, why_aside)
                return False
            direct = self._direct(head)
            if head is not None and head.id == task.ticket_id and comfy and self.batch.holds_head(task):
                self._note_waiting(task, self.batch.holds_head(task))  # the card is on the text models for the batch
                return False
            if head is not None and head.id != task.ticket_id and comfy:
                self._note_waiting(task, f"« {head.title[:60]} » (priorité {head.priority}) garde la carte jusqu'à sa fin")
                return False
            if direct and (comfy or req.gpu_vram_mb or "ollama" in req.exclusive or m.execution.adapter == "ollama"):
                self._make_room(task, head)
            if req.gpu_vram_mb or "ollama" in req.exclusive or m.execution.adapter == "ollama":
                # 15/12: the model bench only paused the code factories, so a special request started beside it
                if self.home and bench_pause(self.home):
                    self._note_waiting(task, "model bench in progress")
                    return False
                if head is not None and head.id != task.ticket_id and not self.batch.admits(task, req):
                    self._note_waiting(task, f"« {head.title[:60]} » (priorité {head.priority}) garde la carte jusqu'à sa fin")
                    return False
                holder = card_holder()
                if holder and (holder.startswith("développeur ") or direct):  # Aider holds it for minutes: stay "waiting"
                    want_card()  # it goes first as soon as this development call ends
                    self._note_waiting(task, f"code factory on the card: {holder}")
                    return False
                block = self.gate.blocked(direct=True) if direct and self.gate else self._gpu_blocked()
                if block:
                    self._note_waiting(task, f"yielding the GPU: {block[1]}")
                    return False
            lease = self.resources.try_acquire(req, holder=task.id)
            if lease is None:
                self._note_waiting(task, f"{m.id}: " + (self.resources.why_not(req) or "resources busy"))
                continue
            try:
                home = self.home or getattr(self.settings, "home", None)
                task = ensure_task_agent(self.engine.store, home, task)
                mode = "isolated" if m.execution.config.get("isolate_worker") else "thread_pool"
                adapter_name = f"{type(cand.adapter).__module__}.{type(cand.adapter).__qualname__}"
                run = self.engine.start_run(task.id, m.id, m.version, reason=f"{cand.reason}; execution_mode={mode}; adapter={adapter_name}",
                                            execution_kind=str(m.kind),
                                            model=str(m.execution.config.get("model") or task.params.get("model") or ""))
            except GraphError:
                self.resources.release(lease)
                return False
            self._waiting_reason.pop(task.id, None)
            self.inflight[task.id] = self.pool.submit(self._execute, task.id, run.id, cand, lease)
            self.batch.started(task)
            if fast:
                self._note_fast_lane(task)
            # The watchdog is the backstop for an adapter that hangs. It waits a little longer than the adapter's own
            # timeout so that an adapter which enforces its deadline (e.g. kills its process tree) reports that
            # specific error instead of losing a race against the generic watchdog message.
            self._run_deadlines[task.id] = (run.id, time.monotonic() + cand.manifest.execution.timeout_s + WATCHDOG_GRACE_S)
            return True
        return False

    def _plan_fast_lane(self, task: Task, m: Any) -> bool:
        """24/12 (the owner, 125 of 133 requests waiting for a plan, one at a time on the card, 3 to 12 minutes each): 77 of the 110 plans
        simulated on the waiting requests needed no model at all (rules, a sure production line, attached files). Such a plan is
        found by running the planner with every model call forbidden (a probe); if it completes, the real planning runs on the
        processor, outside the card queue, ONE at a time and in the usual order of the queue. A planning that needs the model goes
        the old way. Off with meta `planning.fast_lane` = false."""
        if task.capability != "plan.request" or not self.home or not self.engine.store.meta_get("planning.fast_lane", True):
            return False
        if self.engine.store.meta_get("planning.fast_lane_probe_only", False):
            return False
        known = self._fast_probe.get(task.id)
        if known is None:
            if self._probes_left <= 0:
                return False
            self._probes_left -= 1
            known = self._fast_probe[task.id] = self._plan_needs_no_model(task)
        if not known:
            return False
        if any(tid in self.inflight for tid in self._fast_tasks):
            return False  # one at a time
        self._fast_tasks.add(task.id)
        return True

    def _plan_needs_no_model(self, task: Task) -> bool:
        import tempfile

        from .builtins import llm, planner

        try:
            inputs = self._resolve_task_references(task, self._resolve_artifact_inputs(task, self.engine.resolve_inputs(task)))
            probe = task.model_copy(update={"params": {**task.params, "_no_model_probe": True}, "inputs": inputs})
            with tempfile.TemporaryDirectory(prefix="plan-probe-") as tmp:
                ctx = RunContext(task=probe, inputs=inputs, run_id="probe", workdir=Path(tmp), artifacts=self.artifacts,
                                 deadline=time.monotonic() + 120, settings=self.settings, gate=None,
                                 catalogue=skills.acquirable(self.home, self.registry.catalogue()))
                planner.plan(ctx)
            return True
        except llm.ModelNeeded:
            return False
        except Exception:  # noqa: BLE001 - a probe that fails proves nothing: the planning goes the old way
            logging.getLogger("usine.fast_lane").info("planning probe failed for %s", task.id, exc_info=True)
            return False

    def _note_fast_lane(self, task: Task) -> None:
        store = self.engine.store
        store.meta_set("planning.fast_count", int(store.meta_get("planning.fast_count", 0) or 0) + 1)
        self.engine.bus.emit("plan.fast_lane", f"plan sans modèle : {task.title[:70]}, hors file de la carte",
                             ticket_id=task.ticket_id, task_id=task.id)

    def _resolve_artifact_inputs(self, task: Task, inputs: dict) -> dict:
        """{"from_artifacts": "regnes/"} -> {relative path: text} of the latest artifacts of the ticket with
        that prefix. Lets any component (an MCP tool, a script) receive a whole versioned file set."""
        out = {}
        for k, v in inputs.items():
            if isinstance(v, dict) and set(v) == {"from_artifacts"}:
                out[k] = _bundle(self.artifacts, task.ticket_id, v["from_artifacts"])
            else:
                out[k] = v
        return out

    def _resolve_task_references(self, task: Task, value: object) -> object:
        """Resolve planner placeholders against real task outputs and artifacts.

        InputRef is the preferred structured form. Older/dynamic plans may carry
        ``{task_<slug>.<key>}`` in params; resolve those here, centrally, before
        any adapter sees them. Never leave an unresolved placeholder behind.
        """
        if isinstance(value, dict):
            return {k: self._resolve_task_references(task, v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve_task_references(task, v) for v in value]
        if not isinstance(value, str):
            return value

        pattern = re.compile(r"\{(task_[^{}]+)\.([^{}]+)\}")
        matches = list(pattern.finditer(value))
        if not matches:
            return value
        all_tasks = self.engine.store.find(Task, ticket_id=task.ticket_id)
        def slug(t: Task) -> str:
            return "task_" + re.sub(r"[^a-z0-9]+", "_", t.title.lower()).strip("_")
        by_name = {t.id: t for t in all_tasks} | {slug(t): t for t in all_tasks}
        result = value
        for match in matches:
            ref_name, key = match.group(1), match.group(2)
            source = by_name.get(ref_name)
            if source is None:
                # Planner aliases are not always derived from the final title
                # (e.g. task_3d_generation). Use the graph edge as the source
                # of truth when it identifies a unique producing dependency.
                deps = [t for t in all_tasks if t.id in task.depends_on and self.engine.store.find(Artifact, task_id=t.id)]
                if len(deps) == 1:
                    source = deps[0]
            if source is None:
                raise AdapterError(f"unresolved task reference {{{ref_name}.{key}}}: producer not found")
            if key == "file":
                arts = self.engine.store.find(Artifact, task_id=source.id)
                if not arts:
                    raise AdapterError(f"unresolved task reference {{{ref_name}.file}}: producer made no artifact")
                replacement = self.artifacts.path(max(arts, key=lambda a: a.created_at)).as_posix()
            else:
                if key not in source.outputs:
                    raise AdapterError(f"unresolved task reference {{{ref_name}.{key}}}: output is absent")
                replacement = source.outputs[key]
            if isinstance(replacement, (dict, list)):
                if result != value or len(matches) != 1:
                    raise AdapterError(f"task reference {{{ref_name}.{key}}} is not scalar-compatible")
                return replacement
            result = result.replace(match.group(0), str(replacement))
        return result

    def _nonconforming_tick(self) -> None:
        """Build the "best result" bundle of tickets that ran out of corrections (see nonconforming.py). Idempotent: a ticket leaves
        the queue once its bundle exists; a failure keeps it queued for the next tick."""
        from . import nonconforming as NC

        queue = list(self.engine.store.meta_get(NC.QUEUE_KEY, []) or [])
        if not queue:
            return
        left = []
        for item in queue:
            tid = item.get("ticket_id")
            try:
                t = self.engine.store.get(Ticket, tid)
                if t is None:
                    continue
                arts = self.engine.store.find(Artifact, ticket_id=tid)
                fp = NC.scope_fingerprint([a for a in arts if not a.name.startswith("non_conforme/")])
                have = self.artifacts.latest(tid, NC.BUNDLE)
                if have is not None and (have.metadata or {}).get("fingerprint") == fp:
                    continue  # same files in the same states: the bundle already kept is the best result, no second copy
                data, info = NC.build_bundle(self.artifacts, t.title, arts, self.engine.store.find(Task, ticket_id=tid), list(item.get("include") or ["app", "result"]))
                art = self.artifacts.put_bytes(NC.BUNDLE, data, filename="best-result.zip", ticket_id=tid, kind="file", mime="application/zip",
                                               metadata={"nonconforme": True, "control_state": "produced", "fingerprint": fp})
                self.engine.bus.emit("artifact.nonconforming", f"best result kept, not a delivery ({info['files']} files, {info['defects']} defects)",
                                     ticket_id=tid, data={"artifact_id": art.id, **info})
            except Exception:
                log.warning("non-conforming bundle failed for %s", item, exc_info=True)
                left.append(item)
        self.engine.store.meta_set(NC.QUEUE_KEY, left)

    def _advance_control_state(self, task: Task, run_id: str, accepted: bool, reviewed: list[str] | None = None) -> None:
        """What a control does to the artifacts it examined (see lifecycle.py). Only the latest version of each name, and only the
        artifacts the inspector says it examined when it says so (``reviewed``), are touched: a verdict never contaminates the other
        artifacts of the ticket nor old versions. Accepted: validated. Not accepted: inspected (never validated). Each verdict is bound
        to the sha256 of the file it looked at and recorded in the history. A file whose content is not the format its extension
        announces becomes "rejected" with the reason."""
        from . import lifecycle as LC
        from .filetype import invalid_artifact_reason

        for artifact in LC.scope_of_verdict(self.engine.store.find(Artifact, ticket_id=task.ticket_id), reviewed):
            metadata = dict(artifact.metadata or {})
            state = LC.state_of(metadata)
            if state == LC.REJECTED:
                continue
            sha = LC.file_sha256(self.artifacts.path(artifact)) or artifact.sha256
            if state in LC.BOUND_STATES and sha != (metadata.get("control_sha256") or sha):
                state = LC.PRODUCED  # the file changed since its last verdict: that verdict is void
                metadata = LC.transition({**metadata, "control_state": LC.INSPECTED}, LC.PRODUCED, by=task.id, run=run_id,
                                         reason="file modified after its last control")
            why = invalid_artifact_reason(self.artifacts, artifact)
            try:
                if why:
                    metadata = LC.transition(metadata, LC.REJECTED, sha256=sha, by=task.id, run=run_id, reason=why)
                    self.engine.bus.emit("artifact.invalid", why, ticket_id=task.ticket_id, task_id=task.id,
                                         data={"artifact_id": artifact.id, "name": artifact.name, "reason": why})
                elif accepted:
                    metadata = LC.transition(metadata, LC.VALIDATED, sha256=sha, by=task.id, run=run_id)
                elif state == LC.PRODUCED:
                    metadata = LC.transition(metadata, LC.INSPECTED, sha256=sha, by=task.id, run=run_id)
                else:
                    continue
            except LC.TransitionError:
                continue
            self.engine.store.put(artifact.model_copy(update={"metadata": metadata}))

    def _reject_invalid_files(self, task: Task, produced: list) -> list[str]:
        """24/12: a produced file whose content is not the format its extension announces is marked rejected (never inspected or
        accepted, never counted as a deliverable) and fails the run with the reason. Returns the reasons."""
        from .filetype import invalid_reason

        reasons = []
        for a in produced:
            why = invalid_reason(a.name, self.artifacts.path(a))
            if not why:
                continue
            metadata = dict(a.metadata or {})
            metadata.update({"control_state": "rejected", "rejected_reason": why})
            self.engine.store.put(a.model_copy(update={"metadata": metadata}))
            self.engine.bus.emit("artifact.invalid", why, ticket_id=task.ticket_id, task_id=task.id,
                                 data={"artifact_id": a.id, "name": a.name, "reason": why})
            reasons.append(why)
        return reasons

    def _inventory_run_files(self, task: Task, run_id: str, workdir: Path, known: list) -> list:
        """Register files produced directly in a run directory by any adapter.

        Adapters should prefer RunContext.save_file, but production tools often
        write files themselves. Those files must still enter the common artifact
        registry and cannot silently escape inspection and lineage tracking.
        """
        known_paths = {str(self.artifacts.path(a).resolve()) for a in known}
        found = list(known)
        for path in workdir.rglob("*"):
            if not path.is_file() or path.name in {"inputs.json", "outputs.json", "progress.json"}:
                continue
            if str(path.resolve()) in known_paths:
                continue
            rel = path.relative_to(workdir).as_posix()
            found.append(self.artifacts.put_file(
                f"discovered/{rel}", path, ticket_id=task.ticket_id, task_id=task.id,
                run_id=run_id, metadata={"discovered": True, "source_relative_path": rel, "control_state": "uninspected"},
            ))
            self.engine.bus.emit(
                "artifact.discovered",
                f"unregistered output discovered: {rel}",
                ticket_id=task.ticket_id,
                task_id=task.id,
                data={"artifact_id": found[-1].id, "path": rel, "control_state": "uninspected"},
            )
        return found

    def _execute(self, task_id: str, run_id: str, cand: Candidate, lease) -> None:
        task = self.engine.store.require(Task, task_id)
        try:
            with open((self.home or self.workdir) / "dispatch-trace.log", "a", encoding="utf-8") as f:
                f.write(f"{time.time():.3f} pid={os.getpid()} orchestrator_enter run={run_id} component={cand.manifest.id} adapter={type(cand.adapter).__module__}.{type(cand.adapter).__qualname__}\n")
        except OSError:
            pass
        wd = self.workdir / run_id
        wd.mkdir(parents=True, exist_ok=True)
        try:
            with open((self.home or self.workdir) / "dispatch-trace.log", "a", encoding="utf-8") as f:
                f.write(f"{time.time():.3f} pid={os.getpid()} resolve_inputs_start run={run_id}\n")
            resolved_inputs = self._resolve_artifact_inputs(task, self.engine.resolve_inputs(task))
            resolved_inputs = self._resolve_task_references(task, resolved_inputs)
            resolved_params = self._resolve_task_references(task, task.params)
            if "acquired" in cand.manifest.tags:  # a skill of the Capability Engine takes real files, not references
                from . import capability_engine

                resolved_inputs, resolved_params = capability_engine.materialize_inputs(self, task, cand.manifest, resolved_inputs, resolved_params, (self.home or self.workdir) / "state" / task.id)
            with open((self.home or self.workdir) / "dispatch-trace.log", "a", encoding="utf-8") as f:
                f.write(f"{time.time():.3f} pid={os.getpid()} resolve_inputs_done run={run_id}\n")
        except Exception as e:
            self.engine.fail_run(run_id, f"input resolution failed: {type(e).__name__}: {e}", failure_kind="component")
            return
        resolved_task = task.model_copy(update={"params": resolved_params, "inputs": resolved_inputs})
        # Building the complete capability catalogue may probe external
        # providers. Verification and production tasks do not consume it; do
        # not let catalogue discovery block their dispatch before the adapter
        # (and its watchdog) even starts.
        runtime_catalogue = skills.acquirable(self.home, self.registry.catalogue()) if task.capability.startswith("plan.") else {}
        ctx = RunContext(
            task=resolved_task,
            inputs=resolved_inputs,
            run_id=run_id,
            workdir=wd,
            artifacts=self.artifacts,
            deadline=time.monotonic() + cand.manifest.execution.timeout_s,
            settings=self.settings,
            catalogue=runtime_catalogue,
            gate=self.gate,
            registry=self.registry,
            progress_file=(self.home or self.workdir) / "progress" / f"{run_id}.json",
            state_dir=(self.home or self.workdir) / "state" / task.id,
        )
        ctx.on_log = _live_log_writer((self.home or self.workdir) / "progress" / f"{run_id}.log")  # 22/12: the dashboard shows what a step says while it runs
        try:
            with open((self.home or self.workdir) / "dispatch-trace.log", "a", encoding="utf-8") as f:
                f.write(f"{time.time():.3f} pid={os.getpid()} orchestrator_context_ready run={run_id}\n")
        except OSError:
            pass
        try:
            _check_contract(cand.manifest, task.capability, "inputs", {**ctx.params, **ctx.inputs}, task.contract)
            t_ = self.engine.store.get(Ticket, task.ticket_id)
            with card_job(ticket_id=task.ticket_id, title=t_.title if t_ else None, step=task.title, role=cand.manifest.id.removeprefix("builtin."),
                          model=cand.manifest.execution.config.get("model")):
                result = cand.adapter.run(cand.manifest, ctx)
            if not isinstance(result, Result):
                raise AdapterError(f"adapter returned {type(result).__name__}")
            if not result.question:
                _check_contract(cand.manifest, task.capability, "outputs", result.outputs, task.contract)
            if result.question:
                q = result.question
                self.engine.park_run(run_id, q.text, q.options, q.recommended)
                return
            # A successful inspector is the authority that advances artifact
            # control state. This remains generic for technical, functional and
            # visual inspectors: they expose either verified=True or an accepted
            # decision, while the parent remains the persistence authority.
            reviewed = result.outputs.get("reviewed_artifacts")
            if reviewed is None and task.capability.startswith("review."):
                # the files this review put in front of the judge (a verdict covers those, never the rest of the ticket)
                seen = review._latest(self.engine.store, task.ticket_id) if task.params.get("wide") else review._current(self.engine.store, task.ticket_id)
                reviewed = [a.id for a in seen.values()]
            if result.outputs.get("verified") is True or result.outputs.get("decision") == "accepted":
                self._advance_control_state(task, run_id, accepted=True, reviewed=reviewed)
            elif task.capability == "review.verdict":
                self._advance_control_state(task, run_id, accepted=False, reviewed=reviewed)
            extra = {}
            if result.new_tickets:
                # validated before the run is closed: an invalid list fails the run and creates nothing
                try:
                    self.engine.validate_children(task.ticket_id, result.new_tickets)
                except (GraphError, ValueError) as e:
                    raise AdapterError(f"invalid new_tickets: {e}") from e
                extra["new_tickets"] = result.new_tickets
            if result.ticket_update:
                self.engine.revise_ticket(task.ticket_id, reason=f"revised by {cand.manifest.id}", **result.ticket_update)
            produced = self._inventory_run_files(task, run_id, wd, ctx.produced)
            if self.engine.store.require(Run, run_id).status != RunStatus.RUNNING:
                return
            invalid = self._reject_invalid_files(task, produced)
            if invalid:
                raise AdapterError("fichier(s) invalide(s) produit(s) : " + " ; ".join(invalid[:5]))
            try:  # a run executed by an acquired skill is a run that used a skill
                from . import capability_engine

                capability_engine.mark_loaded(self, cand.manifest.id, ctx)
            except Exception as e:
                degraded.failed("capability_engine.mark_loaded", e)
            new_tasks = [Task.model_validate({**t, "ticket_id": task.ticket_id}) for t in result.new_tasks]
            continuation = [Task.model_validate({**t, "ticket_id": task.ticket_id}) for t in result.continuation]
            self._card_busy_streak.pop(task.id, None)
            self.engine.complete_run(
                run_id,
                **extra,
                outputs=result.outputs,
                artifact_ids=[a.id for a in produced],
                metrics={**_llm_metrics(ctx.llm_calls), **result.metrics},
                new_tasks=new_tasks,
                continuation=continuation,
                log_tail=result.log or "\n".join(ctx.log_lines),
                loaded_skills=getattr(ctx, "skills_loaded", None),
            )
            self._learn(task, cand.manifest.id, True, duration_s=max(0.0, time.monotonic() - (ctx.deadline - cand.manifest.execution.timeout_s)))
            if task.capability == "review.verdict":
                review.after_verdict(self.engine, self.artifacts, task.id)
        except CardStopped as e:
            clear_cut(task.ticket_id)
            if self._uses_comfy(task):
                from .builtins.comfy import clear_busy

                clear_busy(task.ticket_id)
            self.engine.interrupt_run(run_id, str(e))
        except CardBusy as e:
            # 23/12: a judge refused by « file ComfyUI occupée » was started again every ~35 s, six runs in a row, each one
            # taking the card for nothing. The pause doubles at each consecutive refusal of the same task (30, 60, 120 s...
            # capped), and starts again from the base once the task goes through.
            time.sleep(self.card_busy_wait(task.id))
            self.engine.interrupt_run(run_id, str(e))
        except ModelUnavailable as e:
            # The configured model is not installed (or is being swapped / pulled). Environment condition: the
            # step goes back to the queue without consuming an attempt and is retried after a pause.
            log.warning("model unavailable for run %s: %s", run_id, e)
            time.sleep(self.model_wait_s)
            self.engine.interrupt_run(run_id, str(e))
        except TransientError as e:
            # backend failure (e.g. the model server crashed while loading): same component, after a pause
            time.sleep(self.transient_pause_s)
            resumes = cand.manifest.resume == "checkpoint"
            self.engine.fail_run(run_id, str(e), retry_same_component=True, prefer_same=resumes, log_tail="\n".join(ctx.log_lines))
        except AdapterError as e:
            kind = failure_kind_of(e)
            self._learn(task, cand.manifest.id, False, str(e), duration_s=max(0.0, time.monotonic() - (ctx.deadline - cand.manifest.execution.timeout_s)))
            self.engine.fail_run(run_id, str(e), log_tail="\n".join(ctx.log_lines), failure_kind=kind)
            if kind == "environment":
                self._recheck_projects(cand, task, str(e))
        except Exception as e:  # bug in a component or adapter: fail the run, keep the factory alive
            log.exception("run %s crashed", run_id)
            self.engine.fail_run(run_id, f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}", log_tail="\n".join(ctx.log_lines))
        finally:
            if task.capability.startswith("media."):
                try:
                    from .builtins.comfy import Comfy
                    Comfy().shutdown_if_owned()
                    shutdown_gate = getattr(self.gate, "shutdown_comfy_if_owned", None)
                    if shutdown_gate is not None:
                        shutdown_gate()
                except Exception:
                    log.exception("owned ComfyUI cleanup failed for run %s", run_id)
            self.resources.release(lease)
            if not any(wd.iterdir()):
                shutil.rmtree(wd, ignore_errors=True)
            self._wake.set()


    def card_busy_wait(self, task_id: str) -> float:
        """Seconds to wait after the card refused this task: the base pause, doubled at each refusal in a row, capped."""
        n = self._card_busy_streak.get(task_id, 0)
        self._card_busy_streak[task_id] = n + 1
        if self.card_busy_pause_s <= 0:
            return 0.0
        return min(self.card_busy_pause_s * (2**n), max(self.card_busy_max_pause_s, self.card_busy_pause_s))

    def _recheck_projects(self, cand, task: Task, error: str) -> None:
        """Spec 6.4: an MCP task failed with a connection-type error: re-check its project(s) once."""
        try:
            from types import SimpleNamespace

            from .adapters.mcp import McpAdapter
            from .connection import recheck_after_failure

            if not isinstance(cand.adapter, McpAdapter):
                return
            ticket = self.engine.store.get(Ticket, task.ticket_id)
            u = SimpleNamespace(store=self.engine.store, bus=self.engine.bus, registry=self.registry, settings=self.settings)
            for st in recheck_after_failure(u, cand.manifest.id, error, getattr(ticket, "project_id", None)):
                log.info("project %s re-checked after a connection failure: %s", st.project_id, st.state)
        except Exception:  # the re-check must never break the failure path
            log.exception("project re-check after a connection failure crashed")

def _media_remaining(home: Path | None, ticket_id: str) -> float | None:
    """Seconds left of the ComfyUI prompt a media step is running, None when it cannot be told."""
    if not home:
        return None
    try:
        d = json.loads((home / "media" / ticket_id / "progress.json").read_text(encoding="utf-8"))
        usual = preempt.COMFY_PROMPT_S["animation" if "animation" in d.get("etape", "") else "image"]
        return max(0.0, usual - (time.time() - float(d["step_since"]))) if d.get("sorte") != "workflow" else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _check_contract(manifest, capability: str, side: str, values: dict, task_contract: dict | None = None) -> None:
    """The "required" list of the declared inputs / outputs is enforced (an MCP server checks its own)."""
    if manifest.execution.adapter == "mcp":
        return
    spec = next((c for c in manifest.capabilities if c.name == capability), None)
    declared_shape = getattr(spec, side, {}) if spec else {}
    declared = declared_shape.get("required") if isinstance(declared_shape, dict) else None
    # Planner output is external data. A malformed contract must become a
    # task-level validation error, never an AttributeError in the orchestrator.
    if task_contract is not None and not isinstance(task_contract, dict):
        raise AdapterError(f"{manifest.id}: invalid task contract: expected an object, got {type(task_contract).__name__}")
    selected_shape = (task_contract or {}).get(side) or {}
    if not isinstance(selected_shape, dict):
        raise AdapterError(f"{manifest.id}: invalid task contract.{side}: expected an object")
    selected = selected_shape.get("required")
    required = [*dict.fromkeys([*(declared or []), *(selected or [])])]
    missing = [k for k in required or [] if values.get(k) is None or values.get(k) == ""]
    if missing:
        raise AdapterError(f"{manifest.id}: required {side} missing: {', '.join(missing)}")


def _live_log_writer(path):
    """Appends each log line of a running step to progress/<run>.log (best effort: a log must never fail a run)."""
    def write(line: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(str(line)[:2000] + "\n")
        except OSError:
            pass
    return write


def _llm_metrics(calls: list[dict]) -> dict[str, float]:
    """Cost of the run in model calls: number, tokens in/out, seconds (old factory: noter_ia)."""
    if not calls:
        return {}
    return {
        "llm_calls": float(len(calls)),
        "prompt_tokens": float(sum(c.get("entree") or 0 for c in calls)),
        "output_tokens": float(sum(c.get("sortie") or 0 for c in calls)),
        "llm_seconds": round(sum(c.get("secondes") or 0 for c in calls), 1),
    }


def _bundle(artifacts: ArtifactStore, ticket_id: str, prefix: str) -> dict[str, str]:
    from .contracts import Artifact

    latest: dict[str, Artifact] = {}
    for a in artifacts.store.find(Artifact, ticket_id=ticket_id):
        if a.name.startswith(prefix) and (a.name not in latest or a.version > latest[a.name].version):
            latest[a.name] = a
    return {
        name[len(prefix) :]: artifacts.read_text(a)
        for name, a in sorted(latest.items())
        if a.kind in ("text", "json", "code_patch", "report")
    }


def _approved(task: Task, component_id: str) -> bool:
    return any(d.get("label") == f"Allow {component_id}" for d in task.params.get("decisions", []))


def _refused(task: Task, component_id: str) -> bool:
    return any(d.get("label") == f"Not {component_id}" for d in task.params.get("decisions", []))
