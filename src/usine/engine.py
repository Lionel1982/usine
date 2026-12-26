"""Persistent ticket and task engine with a dynamic dependency graph.

The engine owns every state transition. It never executes anything itself: the orchestrator asks it
for ready tasks, starts runs on components, and reports results back. Rules:

- a task becomes READY when all its dependencies have SUCCEEDED;
- a task whose dependency FAILED / was CANCELLED / is BLOCKED becomes BLOCKED (with the reason);
- tasks can be added, rewired or cancelled at any moment, as long as the graph stays acyclic and
  running or finished tasks are not rewritten;
- a failed run is retried with another component (the failed one is excluded) until max_attempts;
- a decision blocks only the task that asked for it; independent tasks keep running;
- a run interrupted by a crash or restart does not count as an attempt.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterable
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from . import arbitration, improvements, nonconforming
from . import lineage as _lineage
from .contracts import (
    MAX_TICKET_DEPTH,
    TASK_FINAL,
    Artifact,
    ComponentStats,
    Decision,
    DecisionOption,
    DecisionStatus,
    Event,
    InputRef,
    Project,
    Request,
    RequestStatus,
    Run,
    RunStatus,
    Task,
    TaskStatus,
    Ticket,
    TicketStatus,
    new_id,
    now,
)
from .events import EventBus
from .flows import brief_of_kind
from .store import Store

log = logging.getLogger("usine.engine")

EDITABLE_TASK_FIELDS = {
    "title",
    "capability",
    "inputs",
    "params",
    "depends_on",
    "priority",
    "requirements",
    "component_hint",
    "max_attempts",
}
_DEAD = {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.BLOCKED}
# 25/12 (production, 3 figurines): 3d.print.prepare timed out (1 500 s on a 700 000-face model), the packaging, the review and the
# judge were blocked behind it, then the whole plan was replaced and redone: the model made was never looked at. A failed print
# preparation now holds back nothing but itself: the packaging and the review go on, the ticket still cannot end DONE (a task failed,
# so a figure counts as conform only when its print preparation succeeded too), and no full replan throws the model away.
_PRINT_STEPS = ("3d.print.prepare", "3d.print.check")


def _by_person(dep: Task) -> bool:
    """A step stopped on purpose by a person (the web button, a CLI cancel). Not a step replaced by a new plan or a rearm."""
    return dep.status == TaskStatus.CANCELLED and str(dep.status_reason or "").startswith("cancelled by")


def _soft_cancelled(dep: Task, task: Task) -> bool:
    """A review or the packaging does not wait for a step a person cancelled: it judges what exists (26/12, AVENTURIERE PIXAL3D
    production reelle 2: the redo step was cancelled, the review stayed blocked, the finished model was never judged). The
    packaging still delivers only what the review validated, so no control is skipped."""
    return _by_person(dep) and (task.capability.startswith("review.") or task.capability == "deliver.package")


def _soft_print(dep: Task, task: Task) -> bool:
    return task.capability == "deliver.package" and dep.capability in _PRINT_STEPS and dep.status in (TaskStatus.FAILED, TaskStatus.BLOCKED)
_TICKET_FROZEN = {TicketStatus.DONE, TicketStatus.CANCELLED}
_WAITING_FOR_TICKET = "waiting for ticket"  # reason of the PAUSED status set by the engine for ticket dependencies
DECOMPOSE_MAX_CHILDREN = 20
DECOMPOSE_MAX_DEPTH = MAX_TICKET_DEPTH
DECOMPOSE_MAX_DESCENDANTS = 100


class GraphError(ValueError):
    """Invalid change to the dependency graph (unknown task, cycle, editing a running task...)."""


class RetryUseless(GraphError):
    """A retry that would fail at once for the same reason (a non-conforming ticket whose files did not change)."""


class Engine:
    def __init__(self, store: Store, bus: EventBus | None = None, home: Any = None):
        self.store = store
        self.bus = bus or EventBus(store)
        self.home = home
        self._lock = threading.RLock()
        # ORCH-004: request intake is one atomic step (check for an identical active request and
        # create it), so two identical requests launched at the same moment cannot both win the race.
        self._intake_lock = threading.RLock()
        self.request_enricher = None  # optional hook (text, project_id) -> (text, extra attachment ids); see evolutif.enrichisseur

    # ================================================================== requests and tickets

    def _agent_event_data(self, task: Task) -> dict[str, str]:
        """Champs d'identité d'agent pour les événements de run, sans jamais bloquer."""
        if not self.home:
            return {}
        try:
            from . import agent_profiles, agent_roster

            params = task.params if isinstance(task.params, dict) else {}
            agent_id = str(params.get("agent_id") or "").strip()
            profile = None
            if agent_id:
                try:
                    profile = agent_profiles.load_profile(self.home, agent_id)
                except (KeyError, ValueError, OSError):
                    profile = None
            if profile is None:
                profile = agent_roster.agent_for_task(self.home, task, create=False)
            if not isinstance(profile, dict) or not str(profile.get("agent_id") or "").strip():
                return {}
            identity = agent_profiles.agent_identity(profile, home=self.home)
            return {
                "agent_id": str(profile.get("agent_id") or ""),
                "agent_name": identity["name"],
                "agent_role": identity["role"],
            }
        except Exception:
            log.warning("identité d'agent indisponible pour la tâche %s", getattr(task, "id", "?"), exc_info=True)
            return {}

    def create_request(
        self, text: str, project_id: str | None = None, source: str = "cli", author: str = "human", attachments: list[str] | None = None
    ) -> Request:
        req = Request(text=text, project_id=project_id, source=source, author=author, attachments=attachments or [])
        self.store.put(req)
        self.bus.emit("request.created", _short(text), request_id=req.id, project_id=project_id, source=source)
        return req

    def find_active_duplicate(self, text: str, project_id: str | None = None) -> Ticket | None:
        """ORCH-004: return an active ticket whose goal is the same normalised request in the same project."""
        norm = " ".join(str(text or "").lower().split())
        if not norm:
            return None
        for ticket in self.store.find(Ticket):
            status = getattr(ticket.status, "value", str(ticket.status))
            if status in ("done", "cancelled", "failed"):
                continue
            if (ticket.project_id or None) != (project_id or None):
                continue
            if " ".join(str(ticket.goal or ticket.title or "").lower().split()) == norm:
                return ticket
        return None

    def create_request_and_intake(
        self,
        text: str,
        project_id: str | None = None,
        source: str = "cli",
        author: str = "human",
        attachments: list[str] | None = None,
        force: bool = False,
        **intake_fields: Any,
    ) -> dict[str, Any]:
        """ORCH-004: create a request and its ticket in one atomic step.

        An identical active request in the same project is reused instead of duplicated, and the
        check shares one lock with the creation, so two identical requests launched at the same
        moment produce exactly one request and one ticket. ``force`` skips the guard (an explicit
        new copy, like ``--force`` / the web "force" flag).
        """
        with self._intake_lock:
            duplicate = None if force else self.find_active_duplicate(text, project_id)
            if duplicate is not None:
                request = self.store.get(Request, duplicate.request_id) if duplicate.request_id else None
                return {"request": request, "ticket": duplicate, "duplicate": True}
            if self.request_enricher is not None:
                text, extra = self.request_enricher(text, project_id)
                attachments = list(attachments or []) + extra
            request = self.create_request(text, project_id=project_id, source=source, author=author, attachments=attachments)
            ticket = self.intake(request.id, **intake_fields)
            return {"request": request, "ticket": ticket, "duplicate": False}

    def intake(
        self,
        request_id: str,
        title: str | None = None,
        priority: int = 5,
        origin_task_id: str | None = None,
        line: str = "",
        **fields: Any,
    ) -> Ticket:
        """Turn a request into an active ticket whose first task is to plan it. Planning is a
        capability like any other ("plan.request"): a local model, a cloud model or a human can do it."""
        req = self.store.require(Request, request_id)
        self.set_request_status(request_id, RequestStatus.ANALYZING)
        t = self.create_ticket(
            title or _short(req.text, 70), request_id=req.id, project_id=req.project_id, goal=req.text, priority=priority, **fields
        )
        self.activate(t.id)
        plan = Task(
            ticket_id=t.id,
            title="Understand the request and plan the work",
            capability="plan.request",
            inputs={"request": brief_of_kind(fields.get("kind", ""), req.text), "project_id": req.project_id, "attachments": req.attachments} | ({"line": line} if line else {}),
            priority=0,
            origin_task_id=origin_task_id,
        )
        self.add_tasks(t.id, [plan], created_by="intake", reason="new request")
        return self.store.require(Ticket, t.id)

    def set_request_status(self, request_id: str, status: RequestStatus) -> Request:
        with self._lock:
            req = self.store.require(Request, request_id)
            req.status = status
            self.store.put(req)
        self.bus.emit("request.status", f"{status}", request_id=req.id, data={"status": status})
        return req

    def create_ticket(self, title: str, request_id: str | None = None, project_id: str | None = None, **fields: Any) -> Ticket:
        if request_id and project_id is None:
            req = self.store.get(Request, request_id)
            project_id = req.project_id if req else None
        parent = None
        if fields.get("parent_id"):
            parent = self.store.require(Ticket, fields["parent_id"])
            if parent.status == TicketStatus.CANCELLED:
                raise GraphError(f"parent ticket {parent.id} is cancelled")
            fields.setdefault("depth", parent.depth + 1)
        t = Ticket(title=title, request_id=request_id, project_id=project_id, **fields)
        with self._lock:
            self.store.put(t)
            if request_id:
                req = self.store.get(Request, request_id)
                if req and req.status in (RequestStatus.NEW, RequestStatus.ANALYZING):
                    req.status = RequestStatus.PLANNED
                    self.store.put(req)
        self.bus.emit("ticket.created", title, ticket_id=t.id, request_id=request_id, project_id=project_id)
        if parent is not None:
            self._child_added(parent.id, t.id)
        return t

    def _child_added(self, parent_id: str, child_id: str) -> None:
        """A new child changes what "finished" means for its parent: a DONE parent is open again."""
        with self._lock:
            parent = self.store.require(Ticket, parent_id)
            if parent.status == TicketStatus.DONE:
                old = parent.status
                parent.status = TicketStatus.ACTIVE
                self.store.put(parent)
                reason = f"child ticket {child_id} added"
                self.bus.emit(
                    "ticket.status",
                    f"{old} -> {parent.status}: {reason}",
                    ticket_id=parent.id,
                    project_id=parent.project_id,
                    data={"from": old, "to": parent.status, "reason": reason},
                )
        self.refresh(parent_id)

    def revise_ticket(self, ticket_id: str, reason: str = "", **changes: Any) -> Ticket:
        """Update spec / goal / unknowns / acceptance / title / priority. Bumps the revision."""
        allowed = {"title", "goal", "spec", "unknowns", "acceptance", "priority"}
        bad = set(changes) - allowed
        if bad:
            raise ValueError(f"cannot revise fields {sorted(bad)}")
        with self._lock:
            t = self.store.require(Ticket, ticket_id)
            before = {k: getattr(t, k) for k in changes}
            for k, v in changes.items():
                setattr(t, k, v)
            t.revision += 1
            self.store.put(t)
        self.bus.emit(
            "ticket.revised",
            reason or f"revision {t.revision}",
            ticket_id=t.id,
            project_id=t.project_id,
            data={"revision": t.revision, "fields": sorted(changes), "before": _jsonable(before)},
        )
        return t

    def activate(self, ticket_id: str) -> Ticket:
        t = self.store.require(Ticket, ticket_id)
        if t.depends_on_tickets:
            dead, waiting = self._ticket_dependency_state(t)
            if dead:
                return self.cancel_ticket(ticket_id, reason=f"dependency ticket {dead[0].id} is {dead[0].status}", by="engine")
            if waiting:
                return self._set_ticket_status(ticket_id, TicketStatus.PAUSED, f"{_WAITING_FOR_TICKET} {waiting[0]}")
        return self._set_ticket_status(ticket_id, TicketStatus.ACTIVE, "activated")

    def pause(self, ticket_id: str, by: str = "human") -> Ticket:
        return self._set_ticket_status(ticket_id, TicketStatus.PAUSED, f"paused by {by}")

    def resume(self, ticket_id: str, by: str = "human") -> Ticket:
        t = self._set_ticket_status(ticket_id, TicketStatus.ACTIVE, f"resumed by {by}")
        self.refresh(ticket_id)
        return t

    def cancel_ticket(self, ticket_id: str, reason: str = "", by: str = "human") -> Ticket:
        with self._lock:
            for task in self.store.find(Task, ticket_id=ticket_id):
                if task.status not in TASK_FINAL and task.status != TaskStatus.RUNNING:
                    self._set_task(task, TaskStatus.CANCELLED, reason or f"ticket cancelled by {by}")
            for d in self.store.find(Decision, ticket_id=ticket_id, status=DecisionStatus.OPEN):
                d.status = DecisionStatus.WITHDRAWN
                self.store.put(d)
            return self._set_ticket_status(ticket_id, TicketStatus.CANCELLED, reason or f"cancelled by {by}")

    def delete_ticket(self, ticket_id: str, by: str = "human") -> list[str]:
        """Erase a ticket for good (the owner, 15/12): its sub-tickets, steps, runs, decisions, events, the list of what it
        produced and the request behind it. The files in the artifact store stay (content addressed, maybe shared).
        A ticket still alive is cancelled first; refused while one of its steps is still running."""
        with self._lock:
            ids, frontier = [ticket_id], [ticket_id]
            while frontier:
                frontier = [k.id for k in self.store.find(Ticket, parent_id=frontier)]
                ids += frontier
            tickets = [self.store.require(Ticket, i) for i in ids]
            for t in tickets:
                if t.status not in (TicketStatus.CANCELLED, TicketStatus.DONE, TicketStatus.FAILED):
                    self.cancel_ticket(t.id, reason=f"deleted by {by}", by=by)
            if any(self.store.find(Task, ticket_id=i, status=TaskStatus.RUNNING) for i in ids):
                raise GraphError("une étape tourne encore : la demande est annulée, supprime-la quand elle sera finie")
            requests = {t.request_id for t in tickets if t.request_id}
            with self.store.transaction():
                for i in ids:
                    for model in (Task, Run, Decision, Artifact):
                        for x in self.store.find(model, ticket_id=i):
                            self.store.delete(model, x.id)
                    self.store.delete_events(i)
                    self.store.delete(Ticket, i)
                for r in requests:
                    if not self.store.find(Ticket, request_id=r):
                        self.store.delete(Request, r)
        self.bus.emit("ticket.deleted", f"{len(ids)} ticket(s) deleted by {by}", data={"ids": ids})
        return ids

    def purge_cancelled(self, by: str = "human") -> dict[str, int]:
        """Delete everything cancelled in one go. A ticket whose step is still running is kept for next time."""
        done, kept = 0, 0
        for t in self.store.find(Ticket, status=TicketStatus.CANCELLED):
            if self.store.get(Ticket, t.id) is None:
                continue  # already deleted with its parent
            try:
                done += len(self.delete_ticket(t.id, by=by))
            except GraphError:
                kept += 1
        for r in self.store.find(Request, status=RequestStatus.CANCELLED):
            if not self.store.find(Ticket, request_id=r.id):
                self.store.delete(Request, r.id)
                done += 1
        return {"deleted": done, "kept": kept}

    def delete_project(self, project_id: str, *, confirm: str = "", by: str = "human") -> dict[str, Any]:
        """Delete one project and all its ticket trees after an explicit confirmation.

        Artifacts are removed from the database with their tickets; the content
        store keeps physical files as recoverable evidence, matching delete_ticket.
        Running work is never killed implicitly.
        """
        if confirm != project_id:
            raise GraphError(f"confirmation required: send confirm={project_id!r}")
        self.store.require(Project, project_id)
        tickets = self.store.find(Ticket, project_id=project_id)
        running = [t.id for t in tickets if self.store.find(Task, ticket_id=t.id, status=TaskStatus.RUNNING)]
        if running:
            raise GraphError(f"project has running tasks; stop them first: {', '.join(running)}")
        # Delete roots only: delete_ticket recursively removes descendants.
        ids = {t.id for t in tickets}
        roots = [t.id for t in tickets if not t.parent_id or t.parent_id not in ids]
        deleted = []
        for tid in roots:
            deleted.extend(self.delete_ticket(tid, by=by))
        self.store.delete(Project, project_id)
        self.bus.emit("project.deleted", f"project {project_id} deleted by {by}", project_id=project_id,
                      data={"project_id": project_id, "tickets": deleted})
        return {"project_id": project_id, "deleted_tickets": deleted, "deleted": True}

    def resume_now(self, ticket_id: str, by: str = "human") -> Ticket:
        """« Reprendre maintenant » : unpause, give the failed steps another chance and put the ticket at the head of the
        queue (priority 0, the most urgent). Nothing running is interrupted: it starts when the card is free."""
        t = self.store.require(Ticket, ticket_id)
        if t.status in (TicketStatus.CANCELLED, TicketStatus.DONE):
            raise GraphError("ticket is closed")
        self.set_priority(ticket_id, 0, by=by)
        if t.status == TicketStatus.PAUSED:
            self.resume(ticket_id, by=by)
        for x in self.store.find(Task, ticket_id=ticket_id, status=TaskStatus.FAILED):
            self.retry_task(x.id, reset_exclusions=True, by=by)
        self.refresh(ticket_id)
        return self.store.require(Ticket, ticket_id)

    def set_priority(self, ticket_id: str, priority: int, by: str = "human") -> Ticket:
        with self._lock:
            t = self.store.require(Ticket, ticket_id)
            t.priority = priority
            self.store.put(t)
        self.bus.emit("ticket.priority", f"priority {priority} (by {by})", ticket_id=t.id, data={"priority": priority})
        return t

    def _set_ticket_status(self, ticket_id: str, status: TicketStatus, reason: str) -> Ticket:
        with self._lock:
            t = self.store.require(Ticket, ticket_id)
            if t.status == status:
                return t
            if t.status in _TICKET_FROZEN and status != t.status:
                raise GraphError(f"ticket {ticket_id} is {t.status}")
            old = t.status
            t.status = status
            self.store.put(t)
        self.bus.emit(
            "ticket.status",
            f"{old} -> {status}: {reason}",
            ticket_id=t.id,
            project_id=t.project_id,
            data={"from": old, "to": status, "reason": reason},
        )
        if t.parent_id and self.store.get(Ticket, t.parent_id) is not None:
            self.refresh(t.parent_id)
        return t

    # ================================================================== graph edition

    def _reuse_made_media(self, plan_task: Task, new_tasks: list[Task]) -> list[Task]:
        """A replan asked because a step AFTER the media failed gets no new media step: the image and 3D tasks it lists are
        dropped and what read them reads the succeeded ones (last 3D model, last image) already in the ticket."""
        done = {x.id: x for x in self.store.find(Task, ticket_id=plan_task.ticket_id) if x.status == TaskStatus.SUCCEEDED}
        kept = [done[i] for i in plan_task.params.get("keep_media") or [] if i in done]
        model = next((x for x in reversed(kept) if x.capability == "media.workflow"), None)
        image = next((x for x in reversed(kept) if x.capability == "media.image"), None)
        if model is None:
            return new_tasks
        drop = {nt.id: (model if nt.capability == "media.workflow" else image or model)
                for nt in new_tasks if nt.capability in ("media.workflow", "media.image")}
        if not drop:
            return new_tasks

        def fix(v: Any) -> Any:
            if isinstance(v, dict):
                if "from_task" in v and v["from_task"] in drop:
                    return {**v, "from_task": drop[v["from_task"]].id}
                return {k: fix(x) for k, x in v.items()}
            if isinstance(v, list):
                return [fix(x) for x in v]
            return v

        out = []
        for nt in new_tasks:
            if nt.id in drop:
                continue
            nt.inputs = fix(nt.inputs)
            deps: list[str] = []
            for d in nt.depends_on:
                d = drop[d].id if d in drop else d
                if d not in deps:
                    deps.append(d)
            nt.depends_on = deps
            out.append(nt)
        self.bus.emit(
            "plan.media_kept",
            f"{len(drop)} media step(s) of the new plan not redone: the ones already made are used",
            ticket_id=plan_task.ticket_id,
            data={"dropped": sorted(drop), "kept": [model.id] + ([image.id] if image else [])},
        )
        return out

    def add_tasks(self, ticket_id: str, tasks: Iterable[Task], created_by: str = "planner", reason: str = "") -> list[Task]:
        """Add tasks (possibly depending on each other or on existing tasks). Atomic: all or nothing."""
        tasks = list(tasks)
        with self._lock:
            ticket = self.store.require(Ticket, ticket_id)
            if ticket.status in _TICKET_FROZEN:
                raise GraphError(f"ticket {ticket_id} is {ticket.status}")
            existing = {t.id: t for t in self.store.find(Task, ticket_id=ticket_id)}
            graph = {tid: list(t.depends_on) for tid, t in existing.items()}
            for t in tasks:
                if t.ticket_id != ticket_id:
                    raise GraphError(f"task {t.id} belongs to {t.ticket_id}, not {ticket_id}")
                if t.id in existing or t.id in graph:
                    raise GraphError(f"task {t.id} already exists")
                graph[t.id] = list(t.depends_on)
            for t in tasks:
                for d in t.depends_on:
                    if d not in graph:
                        raise GraphError(f"task {t.id} depends on unknown task {d}")
                for ref in _refs(t.inputs):
                    if ref.from_task not in graph:
                        raise GraphError(f"task {t.id} reads outputs of unknown task {ref.from_task}")
                    if ref.from_task not in t.depends_on:
                        t.depends_on = [*t.depends_on, ref.from_task]
                        graph[t.id] = list(t.depends_on)
            _check_acyclic(graph)
            with self.store.transaction():
                for t in tasks:
                    t.status = TaskStatus.PENDING
                    t.created_by = t.created_by if t.created_by != "planner" else created_by
                    if t.origin_task_id is None and t.created_by.startswith("task:"):
                        t.origin_task_id = t.created_by.split(":", 1)[1] or None
                    self.store.put(t)
                ticket.revision += 1
                self.store.put(ticket)
        for t in tasks:
            self.bus.emit(
                "task.created",
                t.title,
                ticket_id=ticket_id,
                task_id=t.id,
                data={"capability": t.capability, "depends_on": t.depends_on, "created_by": t.created_by},
            )
        self.bus.emit(
            "plan.changed",
            reason or f"{len(tasks)} task(s) added",
            ticket_id=ticket_id,
            data={"added": [t.id for t in tasks], "revision": ticket.revision},
        )
        self.refresh(ticket_id)
        return [self.store.require(Task, t.id) for t in tasks]

    def update_task(self, task_id: str, reason: str = "", **changes: Any) -> Task:
        bad = set(changes) - EDITABLE_TASK_FIELDS
        if bad:
            raise GraphError(f"cannot edit fields {sorted(bad)}")
        with self._lock:
            task = self.store.require(Task, task_id)
            if task.status == TaskStatus.RUNNING or task.status in TASK_FINAL:
                raise GraphError(f"task {task_id} is {task.status}: create a new task instead")
            if "depends_on" in changes or "inputs" in changes:
                graph = {t.id: list(t.depends_on) for t in self.store.find(Task, ticket_id=task.ticket_id)}
                deps = list(changes.get("depends_on", task.depends_on))
                for ref in _refs(changes.get("inputs", task.inputs)):
                    if ref.from_task not in deps:
                        deps.append(ref.from_task)
                for d in deps:
                    if d not in graph:
                        raise GraphError(f"unknown dependency {d}")
                graph[task_id] = deps
                _check_acyclic(graph)
                changes["depends_on"] = deps
            for k, v in changes.items():
                setattr(task, k, v)
            if task.status in (TaskStatus.READY, TaskStatus.BLOCKED):
                task.status = TaskStatus.PENDING
            self.store.put(task)
            ticket = self.store.require(Ticket, task.ticket_id)
            ticket.revision += 1
            self.store.put(ticket)
        self.bus.emit(
            "plan.changed",
            reason or f"task {task.title} edited",
            ticket_id=task.ticket_id,
            task_id=task_id,
            data={"edited": task_id, "fields": sorted(changes)},
        )
        self.refresh(task.ticket_id)
        return self.store.require(Task, task_id)

    def cancel_task(self, task_id: str, reason: str = "", by: str = "human") -> Task:
        with self._lock:
            task = self.store.require(Task, task_id)
            if task.status in TASK_FINAL:
                return task
            self._set_task(task, TaskStatus.CANCELLED, reason or f"cancelled by {by}")
        self.refresh(task.ticket_id)
        return self.store.require(Task, task_id)

    def fail_task(self, task_id: str, reason: str) -> Task:
        """Give up on a task without a run (e.g. no component can do it)."""
        with self._lock:
            task = self.store.require(Task, task_id)
            if task.status in TASK_FINAL or task.status == TaskStatus.RUNNING:
                return task
            self._set_task(task, TaskStatus.FAILED, reason)
        self.refresh(task.ticket_id)
        return self.store.require(Task, task_id)

    def retry_task(self, task_id: str, component_hint: str | None = None, reset_exclusions: bool = False, by: str = "human",
                   params: dict[str, Any] | None = None) -> Task:
        """Give a failed / blocked / cancelled task a new chance (human or planner decision)."""
        with self._lock:
            task = self.store.require(Task, task_id)
            if task.status == TaskStatus.RUNNING:
                raise GraphError("task is running")
            if task.capability == "deliver.package":
                if by.startswith("usine"):  # the automatic new try never reopens identical files
                    useful, why = self.retry_is_useful(task.ticket_id, by=by)
                    if not useful:
                        raise RetryUseless(f"retry refused: {why}")
                elif self._quality_refused(task):
                    # a person clicked on a package the quality control refused: running the package again with the same files
                    # fails identically (FIG09, 26/12). The retry restarts from the defects instead.
                    return self.reopen_for_defects(task.ticket_id, by=by)
            if params:
                unknown = sorted(set(params) - set(task.params))
                if unknown:
                    raise GraphError(f"cannot edit unknown task params: {', '.join(unknown)}")
                task.params = {**task.params, **params}
            task.attempts = 0
            if reset_exclusions:
                task.excluded_components = []
            if component_hint is not None:
                task.component_hint = component_hint
                task.excluded_components = [c for c in task.excluded_components if c != component_hint]
            self._set_task(task, TaskStatus.PENDING, f"retry requested by {by}")
            for dep in self._dependents(task.ticket_id, task_id):
                if dep.status == TaskStatus.BLOCKED:
                    self._set_task(dep, TaskStatus.PENDING, "upstream retried")
            t = self.store.require(Ticket, task.ticket_id)
            if t.status in (TicketStatus.FAILED, TicketStatus.INTERRUPTED):
                self._set_ticket_status(t.id, TicketStatus.ACTIVE, "task retried")
        if by == "human":
            try:  # a human retry gives the goal's time budget a fresh start
                from . import meta
                meta.reset_time_budget(SimpleNamespace(engine=self), task.ticket_id)
            except Exception:
                log.warning("time budget reset failed for %s", task.ticket_id, exc_info=True)
        self.refresh(task.ticket_id)
        return self.store.require(Task, task_id)

    # ================================================================== scheduling

    def refresh(self, ticket_id: str) -> Ticket:
        """Recompute task readiness and the ticket status. Idempotent; cheap enough to call often."""
        with self._lock:
            tasks = {t.id: t for t in self.store.find(Task, ticket_id=ticket_id)}
            changed = True
            while changed:  # propagate BLOCKED along chains
                changed = False
                for t in tasks.values():
                    if t.status == TaskStatus.BLOCKED and re.match(r"dependency .* is (cancelled|blocked)$", str(t.status_reason or "")):
                        deps = [tasks[d] for d in t.depends_on if d in tasks]
                        if any(_soft_cancelled(d, t) for d in deps) or any(x.status in (TaskStatus.PENDING, TaskStatus.READY) for x in deps):
                            if not [d for d in deps if d.status in _DEAD and not _soft_print(d, t) and not _soft_cancelled(d, t)]:
                                self._set_task(t, TaskStatus.PENDING, "upstream cancelled by a person: judging what exists")
                                changed = True
                        continue
                    if t.status not in (TaskStatus.PENDING, TaskStatus.READY):
                        continue
                    deps = [tasks[d] for d in t.depends_on if d in tasks]
                    dead = [d for d in deps if d.status in _DEAD and not _soft_print(d, t) and not _soft_cancelled(d, t)]
                    if dead:
                        self._set_task(t, TaskStatus.BLOCKED, f"dependency {dead[0].title!r} is {dead[0].status}")
                        changed = True
                    elif t.status == TaskStatus.PENDING and all(d.status == TaskStatus.SUCCEEDED or _soft_print(d, t) or _soft_cancelled(d, t) for d in deps):
                        if t.capability == "deliver.package":
                            gate = self._gate_packaging_inspection(t, tasks)
                            if gate == "hold":
                                continue
                            if gate == "inspect":
                                tasks = {x.id: x for x in self.store.find(Task, ticket_id=ticket_id)}
                                changed = True
                                break
                        self._set_task(t, TaskStatus.READY, "dependencies satisfied" if deps else "no dependency")
                        changed = True
            self._release_children(ticket_id)
            ticket = self.store.require(Ticket, ticket_id)
            if ticket.status == TicketStatus.ACTIVE and self._recover_replan_for_packaging(ticket, list(tasks.values())):
                tasks = {x.id: x for x in self.store.find(Task, ticket_id=ticket_id)}
            return self._derive_ticket_status(ticket_id, list(tasks.values()))

    def _derive_ticket_status(self, ticket_id: str, tasks: list[Task]) -> Ticket:
        t = self.store.require(Ticket, ticket_id)
        if t.status in (TicketStatus.DRAFT, TicketStatus.PAUSED, *_TICKET_FROZEN):
            return t
        if improvements.reconcile_scheduled(self.store, ticket_id):  # never "scheduled" with no live task
            pass
        children = self.store.find(Ticket, parent_id=ticket_id)
        if children:
            return self._derive_parent_status(t, tasks, children)
        if not tasks:
            return t
        st = [x.status for x in tasks]
        if all(s in (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED) for s in st) and TaskStatus.SUCCEEDED in st:
            if self.store.meta_get(f"packaging.recovery.spec.{ticket_id}"):  # the review ended without asking for the refused package
                note = improvements.unexecuted_note(self.store, ticket_id)
                packages = sorted((x for x in tasks if x.capability == "deliver.package"), key=lambda x: x.updated_at)
                if packages:  # same end as an exhausted budget: non-conforming, best result kept, no blind retry (26/12: FIG01, FIG20)
                    self._flag_nonconforming(self.store.require(Ticket, ticket_id), tasks, packages[-1])
                return self._set_ticket_status(ticket_id, TicketStatus.FAILED,
                                               "revue qualité terminée sans accord : rien n'a été livré" + (f" ; {note}" if note else ""))
            return self._set_ticket_status(ticket_id, TicketStatus.DONE, "all tasks finished")
        # pending tasks only move when something upstream runs, so they do not count as progress
        if any(s in (TaskStatus.READY, TaskStatus.RUNNING) for s in st):
            new = TicketStatus.ACTIVE
        elif TaskStatus.WAITING_DECISION in st:
            new = TicketStatus.WAITING_DECISION
        elif TaskStatus.PENDING in st:
            new = TicketStatus.ACTIVE
        else:
            new = TicketStatus.FAILED
            stopped = [x for x in tasks if _by_person(x)]
            if stopped and not any(x.status == TaskStatus.FAILED for x in tasks):
                # nothing failed: a person stopped a step and the rest waits on it. Own status, no replan, resumable.
                new = TicketStatus.INTERRUPTED
                return self._set_ticket_status(ticket_id, new, "step cancelled by a person, nothing failed: " +
                                               ", ".join(x.title for x in stopped[:3]))  if t.status != new else t
        if new == TicketStatus.FAILED and t.status != TicketStatus.FAILED and self._resplit(t, tasks):
            return self.store.require(Ticket, ticket_id)
        if new == TicketStatus.FAILED and t.status != TicketStatus.FAILED and self._replan(t, tasks):
            return self.store.require(Ticket, ticket_id)
        if new != t.status:
            reason = {
                TicketStatus.FAILED: "no task can progress",
                TicketStatus.WAITING_DECISION: "waiting for a human decision",
            }.get(new, "work in progress")
            return self._set_ticket_status(ticket_id, new, reason)
        return t

    MAX_REPLANS = 1
    RESPLIT_MAX_DESCENDANTS = DECOMPOSE_MAX_DESCENDANTS

    def _resplit(self, t: Ticket, tasks: list[Task]) -> bool:
        """15/12 (spec section 11, question 3): a CHILD whose planning failed because the work is too big gets ONE
        plan.decompose task instead of failing. Only a size failure counts: an environment or component failure fails
        as before (re-splitting it would multiply tickets and burn tokens for nothing). Guards: the ticket must be a
        child, below the depth limit, once per ticket, inside the root's descendants limit. The human approval of
        the new decomposition is unchanged (decompose.auto_approve). True when a decompose task was added."""
        if t.parent_id is None or t.depth + 1 > min(DECOMPOSE_MAX_DEPTH, MAX_TICKET_DEPTH):
            return False
        if any(x.capability == "plan.decompose" for x in tasks):
            return False  # a ticket is split at most once
        plans = [x for x in tasks if x.capability == "plan.request" and x.status == TaskStatus.FAILED]
        if not plans:
            return False
        sized = self._size_failure(plans[-1])
        if not sized:
            return False
        root = t
        while root.parent_id and (up := self.store.get(Ticket, root.parent_id)) is not None:
            root = up
        if self._count_descendants(root.id) + 2 > self.RESPLIT_MAX_DESCENDANTS:
            return False  # a decomposition makes at least 2 children
        first = plans[0]
        decompose = Task(
            ticket_id=t.id,
            title="Split the request again (the work was too big for one ticket)",
            capability="plan.decompose",
            inputs=dict(first.inputs),
            params={"resplit": True, "resplit_reason": sized[:1000]},
            priority=0,
            max_attempts=1,  # the decomposer already retries twice on its own; a third model run would only burn tokens
        )
        self.add_tasks(t.id, [decompose], created_by="engine", reason="work too big: split again")
        self.bus.emit("ticket.resplit", f"work too big, ticket re-split: {sized[:160]}", ticket_id=t.id, project_id=t.project_id)
        return True

    def _size_failure(self, task: Task) -> str:
        """The reason of a failed planning task when its last failed run was a size failure (the failure_kind recorded
        on the run.failed event), else ''. Read from the events, so the Run contract does not change."""
        for e in reversed(self.store.events(ticket_id=task.ticket_id, limit=500)):
            if e.task_id == task.id and e.type == "run.failed":
                data = e.data or {}
                return str(data.get("error") or task.status_reason) if data.get("failure_kind") == "size" else ""
        return ""

    _REVIEW_CAPS = ("review.panel", "review.expert", "review.verdict")
    MAX_RECOVERY_REVIEWS = 3

    def _uninspected_ids(self, ticket_id: str, package: Task) -> set[str]:
        """"name@version" of the latest artifacts of the package scope that no inspection has looked at yet."""
        from .builtins.deliver import latest_under, uncontrolled

        include = list((package.params or {}).get("include") or ["app", "result"])
        latest = latest_under(self.store, ticket_id, include)
        pending = {name for name, state in uncontrolled(latest.values()) if state == "uninspected"}
        return {f"{n}@{latest[n].version}" for n in pending}

    def _may_review_new_artifacts(self, ticket_id: str, package: Task) -> bool:
        """24/12 (ticket): the recovery counters were per ticket, so an improvement round that produced NEW
        uninspected artifacts after a first control made the ticket fail instead of being inspected. A new control is allowed
        when artifacts that no earlier control covered are uninspected, up to MAX_RECOVERY_REVIEWS controls per ticket.
        The same uninspected artifacts as at the last control keep the previous behaviour (clear failure)."""
        if int(self.store.meta_get(f"packaging.recovery.reviews.{ticket_id}", 0) or 0) >= self.MAX_RECOVERY_REVIEWS:
            return False
        covered = set(self.store.meta_get(f"packaging.recovery.covered.{ticket_id}", []) or [])
        return bool(self._uninspected_ids(ticket_id, package) - covered)

    def _note_review_started(self, ticket_id: str, package: Task) -> None:
        key = f"packaging.recovery.reviews.{ticket_id}"
        self.store.meta_set(key, int(self.store.meta_get(key, 0) or 0) + 1)
        ckey = f"packaging.recovery.covered.{ticket_id}"
        covered = set(self.store.meta_get(ckey, []) or []) | self._uninspected_ids(ticket_id, package)
        self.store.meta_set(ckey, sorted(covered))

    def _gate_packaging_inspection(self, package: Task, tasks: dict[str, Task]) -> str | None:
        """Inspect BEFORE packaging instead of failing the package first (12 of 31 failures on 23/12).

        Returns None when the package may run, "hold" when it must wait (a producer or a review is still
        working on the ticket), "inspect" when a quality review was added and the package now depends on it.
        Only artifacts that were never inspected trigger a review; artifacts a review already looked at and did
        not accept are left to the package, which refuses them with a clear reason.
        """
        from .builtins.deliver import latest_under, uncontrolled

        include = list((package.params or {}).get("include") or ["app", "result"])
        latest = latest_under(self.store, package.ticket_id, include)
        if not any(state == "uninspected" for _, state in uncontrolled(latest.values())):
            return None
        downstream = {package.id}
        grew = True
        while grew:
            grew = False
            for x in tasks.values():
                if x.id not in downstream and downstream & set(x.depends_on):
                    downstream.add(x.id)
                    grew = True
        busy = [
            x for x in tasks.values()
            if x.id not in downstream and x.capability != "deliver.package"
            and x.status in (TaskStatus.READY, TaskStatus.RUNNING, TaskStatus.PENDING, TaskStatus.WAITING_DECISION)
        ]
        if busy:
            return "hold"  # the producers/improvements/reviews still running will inspect or replace these artifacts
        attempts_key = f"packaging.recovery.attempts.{package.ticket_id}"
        attempts = int(self.store.meta_get(attempts_key, 0) or 0)
        if attempts >= 1 and not self._may_review_new_artifacts(package.ticket_id, package):
            return None  # nothing new since the last control; the package then reports the refusal itself
        self.store.meta_set(attempts_key, 1)
        self._note_review_started(package.ticket_id, package)
        review = Task(
            ticket_id=package.ticket_id,
            title="Contrôle qualité des artefacts avant packaging",
            capability="review.panel",
            params={"recovery_package": True, "preinspection": True},
            priority=0,
            max_attempts=1,
            created_by="engine",
        )
        with self.store.transaction():
            self.add_tasks(
                package.ticket_id, [review], created_by="engine",
                reason="artefacts non inspectés avant packaging : revue préalable, sans échec du packaging",
            )
            package.depends_on = [*package.depends_on, review.id]
            self.store.put(package)
        self.bus.emit(
            "packaging.preinspection",
            "artefacts non inspectés : contrôle qualité lancé avant le packaging",
            ticket_id=package.ticket_id,
            data={"review_task": review.id, "package_task": package.id,
                  "uninspected": sorted(name for name, state in uncontrolled(latest.values()) if state == "uninspected")[:80]},
        )
        return "inspect"

    def _begin_quality_recovery(self, t: Ticket, tasks: list[Task], package: Task,
                                extra_cancel: set[str] | None = None) -> bool:
        """Start the quality review that must precede the refused package; keep all producers/artifacts."""
        attempts_key = f"packaging.recovery.attempts.{t.id}"
        attempts = int(self.store.meta_get(attempts_key, 0) or 0)
        executed = any(
            x.capability == "review.panel" and x.params.get("recovery_package") and x.status == TaskStatus.SUCCEEDED
            for x in tasks
        )
        if attempts >= 1 and not executed and attempts < self.MAX_RECOVERY_REVIEWS:
            # the previous review never ran to the end (failed, cancelled, interrupted): no control was actually done
            attempts = 0
        if attempts >= 1 and self._rearm_stale_packaging(t, tasks, package, extra_cancel):
            return True
        if attempts >= 1 and self._may_review_new_artifacts(t.id, package):
            attempts = 0  # new uninspected artifacts since the last control: inspect them (capped per ticket)
        if attempts >= 1:
            self.bus.emit(
                "packaging.recovery_exhausted",
                "contrôle qualité déjà tenté : nouvel échec du packaging sans replanification complète",
                ticket_id=t.id,
                data={"package_task": package.id},
            )
            improvements.reconcile_scheduled(self.store, t.id)
            note = improvements.unexecuted_note(self.store, t.id)
            self._flag_nonconforming(t, tasks, package)
            self._set_ticket_status(
                t.id, TicketStatus.FAILED,
                nonconforming.reason_text(tasks) + (f" ; {note}" if note else ""),
            )
            return True
        self.store.meta_set(attempts_key, int(self.store.meta_get(attempts_key, 0) or 0) + 1)
        self._note_review_started(t.id, package)
        self.store.meta_set(f"packaging.recovery.spec.{t.id}", {
            "title": package.title,
            "params": dict(package.params or {}),
            "include": list((package.params or {}).get("include") or ["app", "result"]),
            "source_package_task": package.id,
        })
        with self.store.transaction():
            for x in tasks:
                if x.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.PENDING) or x.id in (extra_cancel or set()):
                    self._set_task(
                        x, TaskStatus.CANCELLED,
                        f"contrôle qualité requis avant le packaging ({x.status}: {x.status_reason})"[:500],
                    )
        review = Task(
            ticket_id=t.id,
            title="Contrôle qualité des artefacts produits",
            capability="review.panel",
            params={"recovery_package": True},
            priority=0,
            max_attempts=1,
            created_by="engine",
        )
        self.add_tasks(
            t.id, [review], created_by="engine",
            reason="packaging refusé faute de contrôle : revue des artefacts existants, sans replanification",
        )
        self.bus.emit(
            "packaging.recovery",
            "packaging refusé (artefacts non inspectés) : contrôle des artefacts existants puis nouveau packaging",
            ticket_id=t.id,
            data={"review_task": review.id, "preserved_package_task": package.id,
                  "preserved_artifacts": sorted({a.name for a in self.store.find(Artifact, ticket_id=t.id)})[:80]},
        )
        return True

    def _flag_nonconforming(self, t: Ticket, tasks: list[Task], package: Task) -> None:
        """The correction budget is spent and the package is still refused: remember what a retry could change (the files and their
        control states) and queue the "best result" bundle, built by the orchestrator which owns the artifact files."""
        include = list((package.params or {}).get("include") or ["app", "result"])
        self.store.meta_set(f"nonconforme.fingerprint.{t.id}", nonconforming.scope_fingerprint(self.store.find(Artifact, ticket_id=t.id)))
        queue = list(self.store.meta_get(nonconforming.QUEUE_KEY, []) or [])
        if not any(q.get("ticket_id") == t.id for q in queue):
            queue.append({"ticket_id": t.id, "include": include})
            self.store.meta_set(nonconforming.QUEUE_KEY, queue)
        self.bus.emit("ticket.nonconforming", nonconforming.reason_text(tasks)[:300], ticket_id=t.id, project_id=t.project_id,
                      data={"defects": nonconforming.defects_of(tasks)})

    MAX_REOPENS = 3

    def _quality_refused(self, package: Task) -> bool:
        why = str(package.status_reason or "").lower()
        return (bool(self.store.meta_get(f"nonconforme.fingerprint.{package.ticket_id}")) or "quality control" in why
                or "contr\u00f4le qualit\u00e9" in why
                or int(self.store.meta_get(f"packaging.recovery.attempts.{package.ticket_id}", 0) or 0) >= 1)

    def retry_is_useful(self, ticket_id: str, by: str = "human") -> tuple[bool, str]:
        """A retry of a non-conforming ticket is offered only when something changed since the failure (a new version or a new
        control state of a file); otherwise it would fail at once for the same reason. A person may instead reopen it from its
        defects (a fresh review and a fresh correction cycle), at most MAX_REOPENS times."""
        want = self.store.meta_get(f"nonconforme.fingerprint.{ticket_id}")
        if not want:
            return True, ""
        if nonconforming.scope_fingerprint(self.store.find(Artifact, ticket_id=ticket_id)) != want:
            return True, ""
        if not by.startswith("usine"):
            done = int(self.store.meta_get(f"reopen.count.{ticket_id}", 0) or 0)
            if done < self.MAX_REOPENS:
                return True, f"reprise depuis les défauts : nouvelle revue puis corrections, budget remis à zéro ({self.MAX_REOPENS - done} reprise(s) restante(s))"
            return False, f"déjà {done} reprises depuis les défauts sans que les fichiers changent : une nouvelle tentative de la même demande est proposée"
        return False, "rien n'a changé depuis l'échec : le budget de corrections est épuisé et les fichiers sont identiques"

    def reopen_for_defects(self, ticket_id: str, by: str = "human") -> Task:
        """A person asks again for a ticket whose package the quality control refused (FIG09, FIG17, FIG18: the click re-ran only the
        package, with the same files, and failed with the same error). The ticket restarts from the defects: the refused package is
        kept for later, a new review of the LATEST version of every file judges them, and the corrections it asks for run with a
        fresh budget and a "change the approach" instruction. Nothing is validated by this: if the review still refuses, the ticket
        ends non-conforming again, with the new files kept. At most MAX_REOPENS times, then RetryUseless (a new attempt is offered)."""
        with self._lock:
            t = self.store.require(Ticket, ticket_id)
            tasks = self.store.find(Task, ticket_id=ticket_id)
            packages = sorted((x for x in tasks if x.capability == "deliver.package"), key=lambda x: x.updated_at)
            if not packages or any(x.status == TaskStatus.RUNNING for x in tasks):
                raise GraphError("nothing to reopen: no refused package, or a step is still running")
            package = packages[-1]
            done = int(self.store.meta_get(f"reopen.count.{ticket_id}", 0) or 0)
            if done >= self.MAX_REOPENS:
                raise RetryUseless(f"retry refused: déjà {done} reprises depuis les défauts sans changement des fichiers")
            self.store.meta_set(f"reopen.count.{ticket_id}", done + 1)
            self.store.meta_set(f"reopen.since.{ticket_id}", now().isoformat())
            for key in ("attempts", "reviews"):
                self.store.meta_set(f"packaging.recovery.{key}.{ticket_id}", 0)
            self.store.meta_set(f"packaging.recovery.covered.{ticket_id}", [])
            self.store.meta_set(f"packaging.rearm.attempts.{ticket_id}", 0)
            self.store.meta_set(f"nonconforme.fingerprint.{ticket_id}", None)
            self.store.meta_set(f"packaging.recovery.spec.{ticket_id}", {
                "title": package.title.removesuffix(" (après contrôle)"),
                "params": dict(package.params or {}),
                "include": list((package.params or {}).get("include") or ["app", "result"]),
                "source_package_task": package.id,
            })
            with self.store.transaction():
                for x in tasks:
                    if x.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.PENDING, TaskStatus.READY):
                        self._set_task(x, TaskStatus.CANCELLED,
                                       f"reprise depuis les défauts demandée par {by} ({x.status}: {x.status_reason})"[:500])
            review = Task(ticket_id=ticket_id, title="Revue de reprise : tous les fichiers, dernier état", capability="review.panel",
                          params={"wide": True, "reopened": True}, priority=0, max_attempts=1, created_by="engine")
            self.add_tasks(ticket_id, [review], created_by="engine",
                           reason=f"reprise depuis les défauts demandée par {by} : nouvelle revue, corrections au budget remis à zéro")
            if t.status in (TicketStatus.FAILED, TicketStatus.INTERRUPTED):
                self._set_ticket_status(ticket_id, TicketStatus.ACTIVE, f"reprise depuis les défauts ({by})")
            self.bus.emit("ticket.reopened_for_defects", f"reprise depuis les défauts demandée par {by} ({done + 1}/{self.MAX_REOPENS})",
                          ticket_id=ticket_id, project_id=t.project_id,
                          data={"review_task": review.id, "defects": nonconforming.defects_of(tasks)[:20]})
        self.refresh(ticket_id)
        return self.store.require(Task, package.id)

    MAX_PACKAGING_REARMS = 2

    def _rearm_stale_packaging(self, t: Ticket, tasks: list[Task], package: Task, extra_cancel: set[str] | None = None) -> bool:
        """23/12 (ticket): the package was refused for want of a control, the review then ACCEPTED (no blocker upheld, every
        artifact validated), and the ticket still failed because the recovery review had "already been tried". The reason of the refusal
        is stale: the package is run again (at most MAX_PACKAGING_REARMS times per ticket). Anything still uncontrolled keeps the failure."""
        from .builtins.deliver import latest_under, uncontrolled

        if package.status == TaskStatus.RUNNING:
            return False
        key = f"packaging.rearm.attempts.{t.id}"
        done = int(self.store.meta_get(key, 0) or 0)
        if done >= self.MAX_PACKAGING_REARMS:
            return False
        verdicts = [x for x in tasks if x.capability == "review.verdict" and x.status == TaskStatus.SUCCEEDED]
        if not verdicts:
            return False
        last = max(verdicts, key=lambda x: (int((x.outputs or {}).get("round") or 0), x.updated_at))
        out = last.outputs or {}
        if out.get("decision") != "accepted" or out.get("upheld"):
            return False
        include = list((package.params or {}).get("include") or ["app", "result"])
        latest = latest_under(self.store, t.id, include)
        if not latest or uncontrolled(latest.values()):
            return False
        self.store.meta_set(key, done + 1)
        with self.store.transaction():
            for x in tasks:
                if x.id in (extra_cancel or set()) and x.status not in TASK_FINAL:
                    self._set_task(x, TaskStatus.CANCELLED, "packaging rearmé : le contrôle qualité a accepté les artefacts")
        self.bus.emit(
            "packaging.rearmed",
            "contrôle qualité accepté et artefacts validés : le packaging refusé plus tôt est relancé",
            ticket_id=t.id,
            data={"package_task": package.id, "verdict_task": last.id, "rearm": done + 1},
        )
        # the refused package already excluded its packager: without a reset it fails at once with the OLD error ("every capable
        # component already failed", case ticket: rearmed twice, failed 2 s later, validated files and all)
        self.store.meta_set(f"nonconforme.fingerprint.{t.id}", None)  # the verdict changed the files' states: this retry is useful
        self.retry_task(package.id, reset_exclusions=True, by="usine (auto)")
        return True

    def _recover_uncontrolled_packaging(self, t: Ticket, tasks: list[Task]) -> bool | None:
        """A package refused for uninspected artifacts is NOT a bad plan.

        Keep all produced files, add a quality review on the existing artifacts, and let an accepted verdict
        request the packaging again. Never cancel the producers or replan from scratch for this failure.
        Returns None when the failure is not this case, else True when the ticket has been handled.
        """
        failed = [
            x for x in tasks
            if x.capability == "deliver.package" and x.status == TaskStatus.FAILED
            and "lack an accepted quality control" in (x.status_reason or "")
        ]
        if not failed:
            return None
        return self._begin_quality_recovery(t, tasks, failed[-1])

    def _recover_replan_for_packaging(self, t: Ticket, tasks: list[Task]) -> bool:
        """Rescue a ticket already stuck on a full replan caused only by a packaging quality-control refusal."""
        replans = [
            x for x in tasks
            if x.capability == "plan.request" and x.params.get("replan")
            and x.status in (TaskStatus.READY, TaskStatus.PENDING, TaskStatus.RUNNING)
        ]
        if not replans:
            return False
        live_other = [
            x for x in tasks
            if x.status in (TaskStatus.READY, TaskStatus.RUNNING)
            and x.capability not in ("plan.request", "review.panel", "review.expert", "review.verdict")
        ]
        if live_other:
            return False
        packages = [
            x for x in tasks
            if x.capability == "deliver.package"
            and ("lack an accepted quality control" in (x.status_reason or "")
                 or "contrôle qualité requis avant le packaging" in (x.status_reason or ""))
        ]
        if not packages:
            return False
        if any(x.capability == "review.panel" and x.status not in (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED) for x in tasks):
            return False
        if not self.store.find(Artifact, ticket_id=t.id):
            return False
        return self._begin_quality_recovery(t, tasks, packages[-1], extra_cancel={x.id for x in replans})

    def _replan(self, t: Ticket, tasks: list[Task]) -> bool:
        """14/12 (the video request: one bad step and the whole ticket failed): before a planned ticket fails, the planner gets ONE
        more go, told what failed, instead of giving up. The dead tasks are cancelled (their failure is kept in the reason) and a
        new plan.request task is added. True when a new plan was asked."""
        recovered = self._recover_uncontrolled_packaging(t, tasks)
        if recovered is not None:
            return recovered
        plans = [x for x in tasks if x.capability == "plan.request"]
        if not plans or len([x for x in plans if x.params.get("replan")]) >= self.MAX_REPLANS:
            return False
        if any(x.status != TaskStatus.SUCCEEDED for x in plans):
            return False  # the planning itself failed: a new plan would fail the same way
        # A failed software repair/verification is not a failed plan. Replanning used to
        # cancel those tasks and launch a fresh software.generate, replacing a nearly
        # working production with a regenerated one (ticket). Keep the
        # produced files, the test report and the repair history; fail explicitly so a
        # targeted retry/diagnosis can resume from them.
        made_code = any(
            x.capability in ("software.generate", "software.change") and x.status == TaskStatus.SUCCEEDED for x in tasks
        )
        failed_check = [
            x for x in tasks if x.capability in ("software.repair", "software.verify", "software.test") and x.status == TaskStatus.FAILED
        ]
        if made_code and failed_check:
            self.bus.emit(
                "repair.exhausted",
                "réparation/contrôle en échec : production et historique conservés, pas de replanification complète",
                ticket_id=t.id,
                data={
                    "failed_tasks": [x.id for x in failed_check],
                    "preserved_code_tasks": [
                        x.id for x in tasks
                        if x.capability in ("software.generate", "software.change") and x.status == TaskStatus.SUCCEEDED
                    ],
                },
            )
            return False
        made_model = any(x.capability == "media.workflow" and x.status == TaskStatus.SUCCEEDED for x in tasks)
        failed_all = [x for x in tasks if x.status == TaskStatus.FAILED]
        if made_model and failed_all and all(x.capability in _PRINT_STEPS for x in failed_all):
            self.bus.emit(
                "print.failed_kept",
                "pr\u00e9paration d'impression en \u00e9chec : le mod\u00e8le, sa revue et son historique sont conserv\u00e9s, pas de replanification compl\u00e8te",
                ticket_id=t.id,
                data={"failed_tasks": [x.id for x in failed_all]},
            )
            return False
        first = plans[0]
        failures = [f"- {x.title} [{x.capability}]: {x.status_reason}" for x in tasks if x.status == TaskStatus.FAILED]
        # 25/12: a step AFTER the media failed (not the media): the new plan must not make the images and the 3D model again
        # (FIG02: the replan redid sketches, concept art and a Hunyuan model while the Trellis2 one was fine).
        kept_media = [x.id for x in tasks if x.status == TaskStatus.SUCCEEDED and x.capability in ("media.workflow", "media.image")]
        if made_model and failed_all and not any(x.capability.startswith("media.") for x in failed_all):
            keep_params: dict[str, Any] = {"keep_media": kept_media}
        else:
            keep_params = {}
        retry: dict[str, Any] = {}
        try:
            from . import attempts

            retry = attempts.begin_retry(self.store, t, tasks, failures)
        except Exception:
            import logging

            logging.getLogger("usine.attempts").warning("attempt snapshot failed", exc_info=True)
        retry_params: dict[str, Any] = {}
        if retry:
            retry_params = {
                "alternate_pattern": (retry.get("retry") or {}).get("pattern", ""),
                "replan_from_pattern": (retry.get("baseline") or {}).get("pattern", ""),
                "compare_attempt": 2,
            }
        with self.store.transaction():
            for x in tasks:
                if x.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.PENDING):
                    self._set_task(x, TaskStatus.CANCELLED, f"replaced by a new plan ({x.status}: {x.status_reason})"[:500])
        replan = Task(
            ticket_id=t.id,
            title="Plan the work again (the first plan failed)",
            capability="plan.request",
            inputs=dict(first.inputs),
            params={**{k: v for k, v in first.params.items() if k not in ("replan", "alternate_pattern", "replan_from_pattern", "compare_attempt", "keep_media")},
                    "replan": "\n".join(failures)[:3000] or "the plan could not progress", **retry_params, **keep_params},
            priority=0,
        )
        self.add_tasks(t.id, [replan], created_by="engine", reason="first plan failed: new plan")
        return True

    def _derive_parent_status(self, t: Ticket, tasks: list[Task], children: list[Ticket]) -> Ticket:
        """Closing rules of a ticket that has children (spec section 4.3), applied after its own tasks:
        DONE only when every child is DONE (cancelled children are out of scope), FAILED only once no
        sibling can still progress, so a failure never hides the progress of the others."""
        own = _own_status([x.status for x in tasks])
        own_live = own == TicketStatus.ACTIVE
        kid = [c.status for c in children]
        kid_live = TicketStatus.ACTIVE in kid
        failed = [c for c in children if c.status == TicketStatus.FAILED]
        if own == TicketStatus.FAILED or failed:
            if own_live or kid_live:
                new, reason = TicketStatus.ACTIVE, "work in progress"
            elif failed:
                new, reason = TicketStatus.FAILED, f"child {failed[0].id} failed"
            else:
                new, reason = TicketStatus.FAILED, "no task can progress"
        elif own in (None, TicketStatus.DONE) and all(s in (TicketStatus.DONE, TicketStatus.CANCELLED) for s in kid):
            if TicketStatus.DONE in kid:
                new, reason = TicketStatus.DONE, "all children done"
            else:
                new, reason = TicketStatus.FAILED, "every child was cancelled"
        elif own_live or kid_live:
            new, reason = TicketStatus.ACTIVE, "work in progress"
        elif own == TicketStatus.WAITING_DECISION or any(s in (TicketStatus.WAITING_DECISION, TicketStatus.PAUSED) for s in kid):
            new, reason = TicketStatus.WAITING_DECISION, "waiting for a human decision"
        else:
            new, reason = TicketStatus.ACTIVE, "work in progress"
        if new != t.status:
            return self._set_ticket_status(t.id, new, reason)
        return t

    def _ticket_dependency_state(self, t: Ticket) -> tuple[list[Ticket], list[str]]:
        """(dependencies that FAILED or were CANCELLED, ids of dependencies not DONE yet)."""
        dead: list[Ticket] = []
        waiting: list[str] = []
        for dep_id in t.depends_on_tickets:
            dep = self.store.get(Ticket, dep_id)
            if dep is None:
                waiting.append(dep_id)
            elif dep.status in (TicketStatus.FAILED, TicketStatus.CANCELLED):
                dead.append(dep)
            elif dep.status != TicketStatus.DONE:
                waiting.append(dep_id)
        return dead, waiting

    def _paused_for_dependency(self, ticket_id: str) -> bool:
        """True when the last status change of the ticket was the engine pausing it for a ticket dependency
        (not a human pause)."""
        last_reason, after = None, 0
        while True:
            evs = self.store.events(after=after, ticket_id=ticket_id)
            if not evs:
                break
            for ev in evs:
                if ev.type == "ticket.status":
                    last_reason = str(ev.data.get("reason", ""))
            after = evs[-1].id or after
            if len(evs) < 500:
                break
        return bool(last_reason) and last_reason.startswith(_WAITING_FOR_TICKET)

    def _release_children(self, parent_id: str) -> None:
        """Ticket dependencies between children (spec section 4.2): a child paused while waiting for a
        sibling resumes when the sibling is DONE, and is CANCELLED when the sibling failed or was cancelled."""
        for child in self.store.find(Ticket, parent_id=parent_id):
            if not child.depends_on_tickets or child.status in (*_TICKET_FROZEN, TicketStatus.FAILED):
                continue
            dead, waiting = self._ticket_dependency_state(child)
            if dead:
                self.cancel_ticket(child.id, reason=f"dependency ticket {dead[0].id} is {dead[0].status}", by="engine")
            elif not waiting and child.status == TicketStatus.PAUSED and self._paused_for_dependency(child.id):
                self.resume(child.id, by="engine (ticket dependencies done)")

    # ================================================================== ticket hierarchy

    def validate_children(
        self,
        parent_id: str,
        specs: list[dict[str, Any]],
        max_children: int = DECOMPOSE_MAX_CHILDREN,
        max_depth: int = DECOMPOSE_MAX_DEPTH,
        max_descendants: int = DECOMPOSE_MAX_DESCENDANTS,
    ) -> list[dict[str, Any]]:
        """Check a list of child ticket specs ({key, title, request, depends_on?, priority?}) without
        writing anything. Returns the normalised specs in creation order (dependencies first).
        Raises GraphError with a human-readable reason."""
        parent = self.store.require(Ticket, parent_id)
        if parent.status == TicketStatus.CANCELLED:
            raise GraphError(f"parent ticket {parent_id} is cancelled")
        if parent.depth + 1 > min(max_depth, MAX_TICKET_DEPTH):
            raise GraphError(f"depth limit reached: ticket {parent_id} is at depth {parent.depth}, max depth is {min(max_depth, MAX_TICKET_DEPTH)}")
        if not isinstance(specs, list):
            raise GraphError("children must be a list")
        if not 2 <= len(specs) <= max_children:
            raise GraphError(f"a decomposition needs between 2 and {max_children} children, got {len(specs)}")
        out: list[dict[str, Any]] = []
        for i, sp in enumerate(specs):
            if not isinstance(sp, dict):
                raise GraphError(f"child {i} is not an object")
            key, title, req = sp.get("key"), sp.get("title"), sp.get("request")
            for name, val in (("key", key), ("title", title), ("request", req)):
                if not isinstance(val, str) or not val.strip():
                    raise GraphError(f"child {i}: {name} must be a non-empty string")
            deps = sp.get("depends_on") or []
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                raise GraphError(f"child {key!r}: depends_on must be a list of keys")
            if len(set(deps)) != len(deps):
                raise GraphError(f"child {key!r}: duplicate dependency")
            prio = sp.get("priority", parent.priority)
            if not isinstance(prio, int) or isinstance(prio, bool) or not 0 <= prio <= 9:
                raise GraphError(f"child {key!r}: priority must be an integer between 0 and 9")
            out.append({"key": key.strip(), "title": title.strip(), "request": req.strip(), "depends_on": [d.strip() for d in deps], "priority": prio})
        keys = [c["key"] for c in out]
        if len(set(keys)) != len(keys):
            dup = sorted({k for k in keys if keys.count(k) > 1})
            raise GraphError(f"duplicate child key(s): {', '.join(dup)}")
        for c in out:
            for d in c["depends_on"]:
                if d not in keys:
                    raise GraphError(f"child {c['key']!r} depends on unknown key {d!r}")
        _check_acyclic({c["key"]: c["depends_on"] for c in out})
        # duplicate guard: within the list and against open tickets of the same project
        norm = [_norm_title(c["title"]) for c in out]
        if len(set(norm)) != len(norm):
            raise GraphError("duplicate child title in the decomposition")
        open_titles = {
            _norm_title(x.title): x.id
            for x in self.store.find(Ticket, project_id=parent.project_id)
            if x.status not in (*_TICKET_FROZEN, TicketStatus.FAILED)
        }
        for c, n in zip(out, norm, strict=True):
            if n in open_titles:
                raise GraphError(f"duplicate title: {c['title']!r} matches open ticket {open_titles[n]}")
        root = parent
        while root.parent_id:
            up = self.store.get(Ticket, root.parent_id)
            if up is None:
                break
            root = up
        if self._count_descendants(root.id) + len(out) > max_descendants:
            raise GraphError(f"root ticket {root.id} would exceed {max_descendants} descendants")
        # creation order: dependencies first, original order otherwise
        ordered: list[dict[str, Any]] = []
        placed: set[str] = set()
        while len(ordered) < len(out):
            for c in out:
                if c["key"] not in placed and all(d in placed for d in c["depends_on"]):
                    ordered.append(c)
                    placed.add(c["key"])
        return ordered

    def create_children(
        self,
        parent_id: str,
        specs: list[dict[str, Any]],
        origin_task_id: str | None = None,
        author: str = "plan.decompose",
        **limits: int,
    ) -> list[str]:
        """Create one child ticket per spec (each from its own Request, through intake), linked to the
        parent, with ticket dependencies translated from keys to ids. Atomic: on any error nothing exists.
        Returns the child ticket ids in the order of `specs`."""
        with self._lock:
            ordered = self.validate_children(parent_id, specs, **limits)
            parent = self.store.require(Ticket, parent_id)
            parent_req = self.store.get(Request, parent.request_id) if parent.request_id else None
            parent_attachments = list(parent_req.attachments or []) if parent_req else []
            ids = {c["key"]: new_id("tkt") for c in ordered}
            with self.store.transaction():
                for c in ordered:
                    req = self.create_request(c["request"], project_id=parent.project_id, source="api", author=author, attachments=parent_attachments)
                    self.intake(
                        req.id,
                        title=c["title"],
                        priority=c["priority"],
                        origin_task_id=origin_task_id,
                        id=ids[c["key"]],
                        parent_id=parent.id,
                        flow=parent.flow,
                        depth=parent.depth + 1,
                        depends_on_tickets=[ids[d] for d in c["depends_on"]],
                    )
                self.bus.emit(
                    "ticket.decomposed",
                    f"{len(ordered)} child ticket(s) created",
                    ticket_id=parent.id,
                    project_id=parent.project_id,
                    task_id=origin_task_id,
                    data={"children": [ids[k] for k in (c["key"] for c in ordered)], "keys": ids},
                )
        self.refresh(parent_id)
        return [ids[str(sp["key"]).strip()] for sp in specs]

    def _count_descendants(self, ticket_id: str) -> int:
        n, frontier = 0, [ticket_id]
        while frontier:
            kids = self.store.find(Ticket, parent_id=frontier)
            n += len(kids)
            frontier = [k.id for k in kids]
        return n

    def ready_tasks(self, limit: int | None = None) -> list[Task]:
        """READY tasks of ACTIVE tickets, ordered by flow priority, then the arbitration decision.

        Ticket flow and numeric ticket priority remain the outer perimeter. Inside
        it the arbitration layer (criticality, deferability, blocked downstream
        work, declared resource cost, task priority) orders the ready work.
        """
        with self._lock:
            active = {t.id: t for t in self.store.find(Ticket, status=TicketStatus.ACTIVE)}
            if not active:
                return []
            all_tasks = self.store.find(Task, ticket_id=list(active))
            ready = [t for t in all_tasks if t.status == TaskStatus.READY]
        by_ticket: dict[str, list[Task]] = {}
        for task in all_tasks:
            by_ticket.setdefault(task.ticket_id, []).append(task)
        ready.sort(key=lambda x: arbitration.task_sort_key(x, by_ticket.get(x.ticket_id, []), active[x.ticket_id]))
        return ready[:limit] if limit else ready

    def resolve_inputs(self, task: Task) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in task.inputs.items():
            ref = _as_ref(v)
            if ref is None:
                out[k] = v
                continue
            src = self.store.require(Task, ref.from_task)
            out[k] = src.outputs if ref.key is None else src.outputs.get(ref.key)
        return out

    # ================================================================== runs

    def _input_artifact_snapshot(self, task: Task) -> list[dict[str, Any]]:
        """ART-001: typed snapshot of the artifacts referenced by a task's inputs/params before it runs."""
        ids: set[str] = set()
        ticket_artifacts = self.store.find(Artifact, ticket_id=task.ticket_id)
        all_arts = {a.id: a for a in ticket_artifacts}
        by_name: dict[str, Artifact] = {}
        for art in ticket_artifacts:
            current = by_name.get(art.name)
            if current is None or art.version > current.version:
                by_name[art.name] = art

        def add_id(value: str) -> None:
            if value in all_arts:
                ids.add(value)

        def walk(value: Any) -> None:
            if isinstance(value, str):
                for found in re.findall(r"\bart_[A-Za-z0-9]+\b", value):
                    add_id(found)
                return
            if isinstance(value, list):
                for item in value:
                    walk(item)
                return
            if not isinstance(value, dict):
                return
            if set(value) == {"from_artifacts"}:
                prefix = str(value.get("from_artifacts") or "")
                for name, art in by_name.items():
                    if name.startswith(prefix) and art.kind in ("text", "json", "code_patch", "report"):
                        ids.add(art.id)
                return
            ref = _as_ref(value)
            if ref is not None:
                source = self.store.get(Task, ref.from_task)
                if source is not None:
                    before = len(ids)
                    resolved = source.outputs if ref.key is None else source.outputs.get(ref.key)
                    walk(resolved)
                    if len(ids) == before:
                        ids.update(source.artifact_ids or [])
                return
            for child in value.values():
                walk(child)

        walk(task.inputs)
        walk(task.params)
        chosen = sorted((all_arts[i] for i in ids if i in all_arts), key=lambda a: (a.created_at, a.id))
        return [{"id": a.id, "name": a.name, "version": a.version, "kind": a.kind, "sha256": a.sha256} for a in chosen]

    def start_run(self, task_id: str, component_id: str, component_version: str = "", reason: str = "",
                  execution_kind: str = "", model: str = "") -> Run:
        with self._lock:
            task = self.store.require(Task, task_id)
            if task.status != TaskStatus.READY:
                raise GraphError(f"task {task_id} is {task.status}, not ready")
            run = Run(
                task_id=task_id,
                ticket_id=task.ticket_id,
                component_id=component_id,
                component_version=component_version,
                model=model,
                input_artifacts=self._input_artifact_snapshot(task),
                execution_kind=execution_kind,
                selection_reason=reason,
            )
            task.attempts += 1
            with self.store.transaction():
                self.store.put(run)
                self._set_task(task, TaskStatus.RUNNING, f"attempt {task.attempts} on {component_id}", emit=False)
        self.bus.emit(
            "run.started",
            f"{task.title} -> {component_id}",
            ticket_id=task.ticket_id,
            task_id=task_id,
            run_id=run.id,
            data={
                "component": component_id, "version": component_version, "model": model,
                "reason": reason, "attempt": task.attempts, "title": task.title,
                **self._agent_event_data(task),
            },
        )
        return run

    def complete_run(
        self,
        run_id: str,
        outputs: dict[str, Any] | None = None,
        artifact_ids: list[str] | None = None,
        metrics: dict[str, float] | None = None,
        new_tasks: list[Task] | None = None,
        log_tail: str = "",
        continuation: list[Task] | None = None,
        new_tickets: list[dict[str, Any]] | None = None,
        loaded_skills: list[str] | None = None,
    ) -> Task:
        with self._lock:  # one critical section: dependents must never start before the continuation is wired
            with self._lock:
                run = self.store.require(Run, run_id)
                task = self.store.require(Task, run.task_id)
                run.status = RunStatus.SUCCEEDED
                run.ended_at = now()
                run.metrics = {**(metrics or {}), "duration_s": (run.ended_at - run.started_at).total_seconds()}
                if loaded_skills is not None:
                    run.loaded_skills = list(dict.fromkeys(str(s) for s in loaded_skills if str(s)))
                run.artifact_ids = artifact_ids or []
                run.log_tail = log_tail[-4000:]
                task.outputs = outputs or {}
                task.artifact_ids = [*task.artifact_ids, *(artifact_ids or [])]
                with self.store.transaction():
                    self.store.put(run)
                    self._record_stats(run, task, success=True)
                    self._set_task(task, TaskStatus.SUCCEEDED, f"done by {run.component_id}", emit=False)
            self.bus.emit(
                "run.succeeded",
                f"{task.title} done by {run.component_id}",
                ticket_id=task.ticket_id,
                task_id=task.id,
                run_id=run.id,
                data={
                    "component": run.component_id, "metrics": run.metrics,
                    "artifacts": run.artifact_ids, "title": task.title,
                    **self._agent_event_data(task),
                },
            )
            if new_tickets:
                self.create_children(task.ticket_id, new_tickets, origin_task_id=task.id)
            if new_tasks and task.params.get("keep_media"):
                new_tasks = self._reuse_made_media(task, new_tasks)
            if new_tasks:
                for nt in new_tasks:
                    nt.created_by = f"task:{task.id}"
                self.add_tasks(task.ticket_id, new_tasks, created_by=f"task:{task.id}", reason=f"spawned by {task.title}")
            if continuation:
                self.continue_with(task.id, continuation)
            self.refresh(task.ticket_id)
            return self.store.require(Task, task.id)

    def continue_with(self, task_id: str, tasks: list[Task]) -> None:
        """Insert follow-up tasks after task_id: every unfinished task that depended on task_id now
        also waits for them. Generic way to say "not finished yet: repair, then check again"."""
        with self._lock:
            src = self.store.require(Task, task_id)
            dependents = [
                t
                for t in self.store.find(Task, ticket_id=src.ticket_id)
                if task_id in t.depends_on and t.status not in TASK_FINAL and t.status != TaskStatus.RUNNING
            ]
            for nt in tasks:
                nt.created_by = f"task:{task_id}"
            self.add_tasks(src.ticket_id, tasks, created_by=f"task:{task_id}", reason=f"follow-up of {src.title}")
            ids = [t.id for t in tasks]
            for d in dependents:
                self.update_task(
                    d.id,
                    reason=f"now waits for the follow-up of {src.title}",
                    depends_on=[*d.depends_on, *[i for i in ids if i not in d.depends_on]],
                )

    def fail_run(
        self,
        run_id: str,
        error: str,
        retry_same_component: bool = False,
        log_tail: str = "",
        failure_kind: str = "component",
        prefer_same: bool = False,
    ) -> Task:
        """failure_kind "environment" (server not starting, tool missing) does not count against the
        component's observed success rate: it is not a quality failure of the component.
        prefer_same: the component has work to take back (resume = "checkpoint"), so it gets the next attempt."""
        with self._lock:
            run = self.store.require(Run, run_id)
            task = self.store.require(Task, run.task_id)
            run.status = RunStatus.FAILED
            run.ended_at = now()
            run.error = error[-4000:]
            run.log_tail = log_tail[-4000:]
            run.metrics = {**run.metrics, "duration_s": (run.ended_at - run.started_at).total_seconds()}
            if prefer_same:
                task.component_hint = run.component_id
            if not retry_same_component and run.component_id not in task.excluded_components:
                task.excluded_components = [*task.excluded_components, run.component_id]
            if task.attempts < task.max_attempts:
                status, reason = TaskStatus.READY, f"attempt {task.attempts} failed on {run.component_id}; will retry"
            else:
                status, reason = TaskStatus.FAILED, f"{task.attempts} attempt(s) failed; last: {_short(error, 200)}"
            with self.store.transaction():
                self.store.put(run)
                if failure_kind != "environment":
                    self._record_stats(run, task, success=False)
                self._set_task(task, status, reason, emit=False)
        self.bus.emit(
            "run.failed",
            f"{task.title} failed on {run.component_id}: {_short(error, 160)}",
            ticket_id=task.ticket_id,
            task_id=task.id,
            run_id=run.id,
            data={
                "component": run.component_id, "error": _short(error, 1000),
                "task_status": status, "title": task.title, "failure_kind": failure_kind,
                **self._agent_event_data(task),
            },
        )
        self.bus.emit("task.status", reason, ticket_id=task.ticket_id, task_id=task.id, data={"to": status})
        self.refresh(task.ticket_id)
        return self.store.require(Task, task.id)

    def park_run(self, run_id: str, question: str, options: list[str | DecisionOption], recommended: int | None = None) -> Decision:
        """The component cannot go on without a human answer: close the run without consuming an
        attempt and open a decision on the task. Independent tasks keep running meanwhile."""
        with self._lock:
            run = self.store.require(Run, run_id)
            task = self.store.require(Task, run.task_id)
            run.status = RunStatus.NEEDS_DECISION
            run.ended_at = now()
            self.store.put(run)
            task.attempts = max(0, task.attempts - 1)
            self._set_task(task, TaskStatus.PENDING, "component asked a question", emit=False)
            return self.open_decision(task.ticket_id, question, options, recommended, task_id=task.id)

    def interrupt_run(self, run_id: str, reason: str) -> None:
        """The run was stopped on purpose: the step goes back to the queue, no attempt is counted."""
        with self._lock:
            run = self.store.require(Run, run_id)
            run.status = RunStatus.INTERRUPTED
            run.ended_at = now()
            run.error = reason[-500:]
            self.store.put(run)
            task = self.store.require(Task, run.task_id)
            if task.status == TaskStatus.RUNNING:
                task.attempts = max(0, task.attempts - 1)
                self._set_task(task, TaskStatus.READY, reason)
            self.bus.emit("run.interrupted", f"run {run.id} interrupted: {reason}", ticket_id=run.ticket_id, task_id=run.task_id, run_id=run.id)
            self.refresh(task.ticket_id)

    def timeout_run(self, run_id: str, reason: str) -> None:
        """Record an orchestrator watchdog timeout as a real failed run."""
        run = self.store.require(Run, run_id)
        if run.status != RunStatus.RUNNING:
            return
        task = self.fail_run(run_id, reason, failure_kind="environment")
        self.bus.emit(
            "run.timeout",
            f"{task.title} timed out on {run.component_id}",
            ticket_id=run.ticket_id,
            task_id=run.task_id,
            run_id=run.id,
            data={"component": run.component_id, "duration_s": run.metrics.get("duration_s", 0), "error": reason},
        )

    def recover(self) -> list[Run]:
        """At startup: runs left RUNNING by a crash become INTERRUPTED and their task is READY again,
        without consuming an attempt."""
        interrupted = []
        with self._lock:
            for run in self.store.find(Run, status=RunStatus.RUNNING):
                run.status = RunStatus.INTERRUPTED
                run.ended_at = now()
                self.store.put(run)
                task = self.store.get(Task, run.task_id)
                if task and task.status == TaskStatus.RUNNING:
                    task.attempts = max(0, task.attempts - 1)
                    self._set_task(task, TaskStatus.READY, "previous run interrupted (restart)")
                interrupted.append(run)
                self.bus.emit("run.interrupted", f"run {run.id} interrupted", ticket_id=run.ticket_id, task_id=run.task_id, run_id=run.id)
        return interrupted

    def _record_stats(self, run: Run, task: Task, success: bool) -> None:
        s: ComponentStats = self.store.get_stats(run.component_id, task.capability)
        s.runs += 1
        s.successes += int(success)
        s.failures += int(not success)
        s.total_duration_s += run.metrics.get("duration_s", 0.0)
        if "quality" in run.metrics:
            s.quality_total += float(run.metrics["quality"])
            s.quality_samples += 1
        s.last_parameters = dict(task.params)
        s.last_run_at = run.ended_at
        if not success:
            s.last_error = _short(run.error, 300)
        self.store.put_stats(s)

    # ================================================================== decisions

    def open_decision(
        self,
        ticket_id: str,
        question: str,
        options: list[str | DecisionOption],
        recommended: int | None = None,
        task_id: str | None = None,
    ) -> Decision:
        opts = [o if isinstance(o, DecisionOption) else DecisionOption(label=o) for o in options]
        d = Decision(ticket_id=ticket_id, task_id=task_id, question=question, options=opts, recommended=recommended)
        with self._lock:
            self.store.put(d)
            if task_id:
                task = self.store.require(Task, task_id)
                if task.status == TaskStatus.RUNNING:
                    raise GraphError("finish or fail the run before asking a decision for its task")
                if task.status not in TASK_FINAL:
                    self._set_task(task, TaskStatus.WAITING_DECISION, f"waiting for decision: {_short(question, 120)}")
        self.bus.emit(
            "decision.opened",
            question,
            ticket_id=ticket_id,
            task_id=task_id,
            decision_id=d.id,
            data={"options": [o.label for o in opts], "recommended": recommended},
        )
        self.refresh(ticket_id)
        return d

    # Zéro attente: a question nobody answers in time takes its recommendation (never a permission or an install).
    HUMAN_ONLY_PREFIXES = ("Allow ", "I cannot do")

    @classmethod
    def decision_needs_human(cls, d: Decision) -> bool:
        if d.question.startswith(cls.HUMAN_ONLY_PREFIXES):
            return True
        pick = d.options[d.recommended].label if d.recommended is not None else ""
        return pick.lower().startswith(("allow", "install"))

    def auto_answer_stale_decisions(self, delay_s: float, now_: datetime | None = None) -> list[Decision]:
        """Answer every open decision older than delay_s with its recommended option (the first one when none is
        recommended). Permissions and installs stay with the owner. Returns the decisions answered."""
        now_ = now_ or now()
        done: list[Decision] = []
        for d in self.store.find(Decision, status=DecisionStatus.OPEN):
            if (now_ - d.created_at).total_seconds() < delay_s or self.decision_needs_human(d):
                continue
            choice = d.recommended if d.recommended is not None else 0
            try:
                answered = self.answer_decision(d.id, choice=choice, by="autonomie", source="autonomy")
            except (GraphError, ValueError):
                continue  # answered by a human meanwhile
            self.bus.emit(
                "decision.auto_answered",
                f"autonomie : {d.question[:160]} -> {d.options[choice].label}",
                ticket_id=d.ticket_id, task_id=d.task_id, decision_id=d.id, source="autonomy",
                data={"choice": choice, "label": d.options[choice].label, "waited_s": int((now_ - d.created_at).total_seconds())},
            )
            done.append(answered)
        return done

    def answer_decision(
        self, decision_id: str, choice: int | None = None, text: str = "", by: str = "human", source: str = "cli"
    ) -> Decision:
        with self._lock:
            d = self.store.require(Decision, decision_id)
            if d.status != DecisionStatus.OPEN:
                raise GraphError(f"decision {decision_id} is {d.status}")
            if choice is None and not text:
                raise ValueError("an answer needs a choice or a text")
            d.answer = choice
            d.answer_text = text
            d.answered_by = by
            d.answered_at = now()
            d.status = DecisionStatus.ANSWERED
            self.store.put(d)
            if d.task_id:
                task = self.store.require(Task, d.task_id)
                answer = {
                    "question": d.question,
                    "choice": choice,
                    "label": d.options[choice].label if choice is not None else None,
                    "text": text,
                }
                task.params = {**task.params, "decisions": [*task.params.get("decisions", []), answer]}
                if task.status == TaskStatus.WAITING_DECISION:
                    self._set_task(task, TaskStatus.PENDING, "decision answered")
                else:
                    self.store.put(task)
        label = d.options[choice].label if choice is not None else text
        self.bus.emit(
            "decision.answered",
            f"{d.question} -> {label} (by {by})",
            ticket_id=d.ticket_id,
            task_id=d.task_id,
            decision_id=d.id,
            source=source,
            data={"choice": choice, "text": text, "by": by},
        )
        t = self.store.require(Ticket, d.ticket_id)
        if t.status == TicketStatus.WAITING_DECISION:
            self._set_ticket_status(t.id, TicketStatus.ACTIVE, "decision answered")
        self.refresh(d.ticket_id)
        return d

    # ================================================================== communication

    def post_message(
        self, text: str, author: str, source: str, ticket_id: str | None = None, task_id: str | None = None, project_id: str | None = None
    ) -> None:
        """A human or component message attached to its context (ticket / task / project)."""
        if ticket_id and not project_id:
            t = self.store.get(Ticket, ticket_id)
            project_id = t.project_id if t else None
        self.bus.emit(
            "message.posted",
            _short(text, 200),
            source=source,
            ticket_id=ticket_id,
            task_id=task_id,
            project_id=project_id,
            data={"author": author, "text": text},
        )

    # ================================================================== lineage (read-only)

    def lineage(self, id_: str) -> list[dict[str, Any]]:
        """Chain from a run, task, ticket or artifact up to its Request (see lineage.py)."""
        return _lineage.lineage(self.store, id_)

    def tree(self, request_id: str) -> dict[str, Any]:
        """Request -> epics -> stories -> steps, each node exactly once."""
        return _lineage.tree(self.store, request_id)

    def timeline(self, ticket_id: str) -> list[Event]:
        """Events of the ticket and its descendants, in time order."""
        return _lineage.timeline(self.store, ticket_id)

    # ================================================================== helpers

    def _set_task(self, task: Task, status: TaskStatus, reason: str, emit: bool = True) -> None:
        old = task.status
        task.status = status
        task.status_reason = reason
        self.store.put(task)
        if emit and old != status:
            self.bus.emit(
                "task.status",
                f"{task.title}: {old} -> {status} ({reason})",
                ticket_id=task.ticket_id,
                task_id=task.id,
                data={"from": old, "to": status, "reason": reason, "title": task.title},
            )

    def _dependents(self, ticket_id: str, task_id: str) -> list[Task]:
        tasks = self.store.find(Task, ticket_id=ticket_id)
        out, frontier = [], {task_id}
        while frontier:
            nxt = {t.id for t in tasks if frontier & set(t.depends_on)} - {x.id for x in out}
            out.extend(t for t in tasks if t.id in nxt)
            frontier = nxt
        return out

    def graph(self, ticket_id: str) -> dict[str, Any]:
        """Nodes and edges for the dashboard."""
        tasks = self.store.find(Task, ticket_id=ticket_id)
        return {
            "nodes": [
                {
                    "id": t.id,
                    "title": t.title,
                    "capability": t.capability,
                    "status": t.status,
                    "reason": t.status_reason,
                    "attempts": t.attempts,
                }
                for t in tasks
            ],
            "edges": [{"from": d, "to": t.id} for t in tasks for d in t.depends_on],
        }


# ====================================================================== module helpers


def _as_ref(v: Any) -> InputRef | None:
    if isinstance(v, InputRef):
        return v
    if isinstance(v, dict) and "from_task" in v and set(v) <= {"from_task", "key"}:
        return InputRef.model_validate(v)
    return None


def _refs(inputs: dict[str, Any]) -> list[InputRef]:
    return [r for r in (_as_ref(v) for v in inputs.values()) if r]


def _check_acyclic(graph: dict[str, list[str]]) -> None:
    WHITE, GREY, BLACK = 0, 1, 2
    color = dict.fromkeys(graph, WHITE)

    def visit(n: str, path: list[str]) -> None:
        color[n] = GREY
        for d in graph.get(n, []):
            if color.get(d) == GREY:
                raise GraphError("dependency cycle: " + " -> ".join([*path, n, d]))
            if color.get(d) == WHITE:
                visit(d, [*path, n])
        color[n] = BLACK

    for n in graph:
        if color[n] == WHITE:
            visit(n, [])


def _own_status(st: list[TaskStatus]) -> TicketStatus | None:
    """Ticket status implied by its own tasks only (same rules as _derive_ticket_status); None without task."""
    if not st:
        return None
    if all(s in (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED) for s in st) and TaskStatus.SUCCEEDED in st:
        return TicketStatus.DONE
    if any(s in (TaskStatus.READY, TaskStatus.RUNNING) for s in st):
        return TicketStatus.ACTIVE
    if TaskStatus.WAITING_DECISION in st:
        return TicketStatus.WAITING_DECISION
    if TaskStatus.PENDING in st:
        return TicketStatus.ACTIVE
    return TicketStatus.FAILED


def _norm_title(title: str) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in title.casefold()).split())


def _short(s: str, n: int = 100) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _jsonable(d: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.value if hasattr(v, "value") else v) for k, v in d.items()}
