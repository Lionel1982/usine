"""Things dropped on a step of the work plan (18/12, owner: « je devrais pouvoir drag and drop un controleur sur une étape
de mon plan de travail, le relier à un élément pour qu'il se dise : ok, ça maintenant il faut que je le fasse »).

One generic mechanism: a KIND says which agents can be dropped and which steps they become. Only "controleur" exists
today. To add another kind (« modeleur 3D » attached to a character picture, with the instruction to model it in 3D...),
write a function (ctx -> list of step dicts) and add it to KINDS: the screen, the API and the record need no change.

An attachment is a link: (kind, agent, instruction) -> (a step and/or a produced file). It becomes ordinary steps of the
task graph, so the engine, the logs and the screen treat them like any other step.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import followup, review
from .contracts import Artifact, Task, TaskStatus, Ticket, TicketStatus, new_id

KEY = "attachments"  # step id -> [{id, kind, agent, text, at, step, ticket, files}]


@dataclass
class Ctx:
    ticket_id: str  # where the new steps will live (the ticket itself, or the next version when it is delivered)
    agent: str
    text: str
    target_title: str
    files: list[str]
    after: list[str]  # steps the new ones wait for


def _controleur(c: Ctx) -> list[dict[str, Any]]:
    """The agent looks at the step's result against the owner's instruction (an expert opinion of the review)."""
    look = f"the step « {c.target_title} »" + (f" and its files ({', '.join(c.files)})" if c.files else "")
    focus = f"{c.text.strip()} (attached by the owner to {look}: control it and say what is wrong or missing)" if c.text.strip() else f"does {look} do what was asked"
    step = review._task(c.ticket_id, c.agent, review.EXPERT, list(c.after), expert={"name": c.agent, "focus": focus}, round=1, target={"title": c.target_title, "files": c.files})
    return [step]


KINDS: dict[str, dict[str, Any]] = {
    "controleur": {
        "label": "Contrôleur",
        "hint": "Contrôle le résultat d'une étape ou d'un fichier avec ta consigne.",
        "agents": [
            {"name": "Expert graphiste", "focus": "look: does the picture show what was asked, without defects"},
            {"name": "Expert modeleur 3D", "focus": "is the 3D model coloured, UV-mapped, textured, clean and usable"},
            {"name": "Expert UI", "focus": "usability: can a person understand and use the screen"},
            {"name": "Game designer", "focus": "rules, balance, is it fun to play"},
            {"name": "Testeur", "focus": "does it do what was asked, including unusual cases"},
            {"name": "Relecteur", "focus": "does the result answer the request"},
        ],
        "build": _controleur,
    },
}


def catalogue() -> dict[str, Any]:
    return {k: {x: v for x, v in spec.items() if x != "build"} for k, spec in KINDS.items()}


def records(store: Any) -> dict[str, list[dict[str, Any]]]:
    return store.meta_get(KEY, {}) or {}


def for_ticket(store: Any, ticket_id: str) -> dict[str, list[dict[str, Any]]]:
    tasks = {t.id for t in store.find(Task, ticket_id=ticket_id)}
    return {k: v for k, v in records(store).items() if k in tasks}


def attach(engine: Any, artifacts: Any, ticket_id: str, kind: str, agent: str, text: str = "", task_id: str | None = None, artifact_id: str | None = None) -> dict[str, Any]:
    store = engine.store
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    agent = (agent or "").strip()[:60]
    if not agent:
        raise ValueError("which agent?")
    ticket = store.require(Ticket, ticket_id)
    target = store.require(Task, task_id) if task_id else None
    if target is not None and target.ticket_id != ticket_id:
        raise ValueError("this step is not part of this request")
    art = store.require(Artifact, artifact_id) if artifact_id else None
    if target is None and art is not None and art.task_id:
        target = store.get(Task, art.task_id)
    if target is None and art is None:
        raise ValueError("drop it on a step or on a file")
    files = [art.name] if art else sorted({a.name for a in store.find(Artifact, ticket_id=ticket_id) if a.task_id == target.id and not a.metadata.get("deleted")})
    title = target.title if target else art.name
    after = [target.id] if target and target.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED) else []
    record = {"id": new_id("att"), "kind": kind, "agent": agent, "text": text.strip(), "at": datetime.now(UTC).isoformat(), "files": files, "ticket": ticket_id}
    build = KINDS[kind]["build"]
    if ticket.status == TicketStatus.DONE:
        # a delivered request is frozen: the attachment is made in its next version, which starts from the delivery
        made: list[dict[str, Any]] = []

        def steps(new: str) -> list[Task]:
            made.extend(build(Ctx(new, agent, text, title, files, [])))
            return [Task.model_validate({**s, "ticket_id": new}) for s in made]

        new_ticket = followup.start(engine, artifacts, ticket_id, f"{agent} : {text.strip() or 'contrôle'} (sur « {title} »)", author="web", steps=steps)
        record |= {"ticket": new_ticket.id, "step": made[0]["id"] if made else None}
    else:
        made = build(Ctx(ticket_id, agent, text, title, files, after))
        engine.add_tasks(ticket_id, [Task.model_validate({**s, "ticket_id": ticket_id}) for s in made], created_by="human", reason=f"{kind} attached by the owner")
        record |= {"step": made[0]["id"] if made else None}
    key = target.id if target else art.task_id or art.id
    allr = records(store)
    allr.setdefault(key, []).append(record)
    store.meta_set(KEY, allr)
    return record
