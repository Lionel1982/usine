"""Lineage: walk up from any run, task, ticket or artifact to the Request, see the tree, read a timeline.

See docs/spec-workflow-roles-and-lineage.md, section 6. Read-only helpers over the Store, exposed on
the Engine as `lineage`, `tree` and `timeline`.

The ticket hierarchy (`Ticket.parent_id`) comes from the hierarchy spec. It is read with `getattr`, so
when the field does not exist every ticket is a root (an epic) and the code still works.
"""

from __future__ import annotations

from typing import Any

from .contracts import Artifact, Event, Request, Run, Task, Ticket
from .store import Store

_MAX_WALK = 16  # safety net against a corrupted parent cycle; the real depth limit is contracts.MAX_TICKET_DEPTH

_PREFIXES = {"run": Run, "tsk": Task, "tkt": Ticket, "art": Artifact, "req": Request}


def _parent_id(t: Ticket) -> str | None:
    return getattr(t, "parent_id", None)


def _status(obj: Any) -> str:
    s = getattr(obj, "status", "")
    return str(getattr(s, "value", s) or "")


def _find_any(store: Store, id_: str) -> Any:
    model = _PREFIXES.get(id_.split("_", 1)[0])
    if model is not None:
        obj = store.get(model, id_)
        if obj is not None:
            return obj
    for m in (Run, Task, Ticket, Artifact, Request):
        obj = store.get(m, id_)
        if obj is not None:
            return obj
    raise KeyError(f"{id_} not found")


def _run_node(r: Run) -> dict[str, Any]:
    return {"level": "run", "id": r.id, "title": f"run of {r.component_id}", "role": r.component_id, "model": r.component_id,
            "status": _status(r), "reason": r.error or r.selection_reason}


def _task_node(store: Store, t: Task) -> dict[str, Any]:
    runs = store.find(Run, task_id=t.id)
    model = runs[-1].component_id if runs else t.component_hint
    return {"level": "step", "id": t.id, "title": t.title, "role": t.capability, "model": model,
            "status": _status(t), "reason": t.status_reason, "origin_task_id": getattr(t, "origin_task_id", None)}


def _ticket_node(t: Ticket) -> dict[str, Any]:
    level = "story" if _parent_id(t) else "epic"
    return {"level": level, "id": t.id, "title": t.title, "role": level, "model": None, "status": _status(t), "reason": ""}


def _request_node(r: Request) -> dict[str, Any]:
    return {"level": "request", "id": r.id, "title": r.text, "role": "need", "model": None, "status": _status(r), "reason": ""}


def _artifact_node(a: Artifact) -> dict[str, Any]:
    return {"level": "artifact", "id": a.id, "title": a.name, "role": a.kind, "model": None, "status": "", "reason": ""}


def lineage(store: Store, id_: str) -> list[dict[str, Any]]:
    """Chain from the given object up to its Request, starting with the object itself.
    Typical order: run -> step -> story -> epic -> request. An artifact goes through its run and task."""
    obj = _find_any(store, id_)
    chain: list[dict[str, Any]] = []
    task_id: str | None = None
    ticket_id: str | None = None
    if isinstance(obj, Artifact):
        chain.append(_artifact_node(obj))
        if obj.run_id and (run := store.get(Run, obj.run_id)):
            chain.append(_run_node(run))
            task_id = obj.task_id or run.task_id
        else:
            task_id = obj.task_id
        ticket_id = obj.ticket_id
    elif isinstance(obj, Run):
        chain.append(_run_node(obj))
        task_id, ticket_id = obj.task_id, obj.ticket_id
    elif isinstance(obj, Task):
        task_id = obj.id
    elif isinstance(obj, Ticket):
        ticket_id = obj.id
    elif isinstance(obj, Request):
        return [_request_node(obj)]
    if task_id and (task := store.get(Task, task_id)):
        chain.append(_task_node(store, task))
        ticket_id = task.ticket_id
    request_id: str | None = None
    seen: set[str] = set()
    while ticket_id and ticket_id not in seen and len(seen) < _MAX_WALK:
        seen.add(ticket_id)
        ticket = store.get(Ticket, ticket_id)
        if ticket is None:
            break
        chain.append(_ticket_node(ticket))
        request_id = request_id or ticket.request_id
        ticket_id = _parent_id(ticket)
        if ticket_id is None:
            request_id = ticket.request_id or request_id
    if request_id and (req := store.get(Request, request_id)):
        chain.append(_request_node(req))
    return chain


def descendants(store: Store, ticket_id: str) -> list[Ticket]:
    """The ticket and every ticket under it (breadth first, each once)."""
    children = _children_map(store)
    root = store.require(Ticket, ticket_id)
    out, seen, frontier = [root], {root.id}, [root.id]
    while frontier:
        nxt = []
        for tid in frontier:
            for c in children.get(tid, []):
                if c.id not in seen:
                    seen.add(c.id)
                    out.append(c)
                    nxt.append(c.id)
        frontier = nxt
    return out


def _children_map(store: Store) -> dict[str, list[Ticket]]:
    out: dict[str, list[Ticket]] = {}
    for t in store.find(Ticket, order="id"):
        p = _parent_id(t)
        if p:
            out.setdefault(p, []).append(t)
    return out


def tree(store: Store, request_id: str) -> dict[str, Any]:
    """Request -> epics -> stories -> steps. Every ticket and every step appears exactly once.
    Root tickets are the request's tickets without a parent (or whose parent is outside the request)."""
    req = store.require(Request, request_id)
    children = _children_map(store)
    own = store.find(Ticket, order="id", request_id=request_id)
    own_ids = {t.id for t in own}
    roots = [t for t in own if not _parent_id(t) or _parent_id(t) not in own_ids]
    seen: set[str] = set()

    def node(t: Ticket) -> dict[str, Any]:
        seen.add(t.id)
        steps = []
        for task in store.find(Task, order="id", ticket_id=t.id):
            n = _task_node(store, task)
            n["runs"] = len(store.find(Run, task_id=task.id))
            steps.append(n)
        n = _ticket_node(t)
        n["steps"] = steps
        n["children"] = [node(c) for c in children.get(t.id, []) if c.id not in seen]
        return n

    root = _request_node(req)
    root["children"] = [node(t) for t in roots if t.id not in seen]
    return root


def timeline(store: Store, ticket_id: str, page: int = 500) -> list[Event]:
    """Events of the ticket and of all its descendants, in time order (ties broken by event id)."""
    events: dict[int, Event] = {}
    for t in descendants(store, ticket_id):
        after = 0
        while True:
            batch = store.events(after=after, ticket_id=t.id, limit=page)
            for e in batch:
                events[e.id] = e
            if len(batch) < page:
                break
            after = batch[-1].id
    return sorted(events.values(), key=lambda e: (e.ts, e.id))
