"""The owner's own verdict: "accepted with reserve" (the owner, 26/12).

The strict chain (every criterion proved, the judge accepting, no blocker upheld) answers "is it conforming?". It cannot say what
the owner decides: a figurine whose feet are too small can still be a success to the person who asked for it (the elf adventurer,
ComfyUI_00114.glb: judged "evolution" = one more round, yet the owner considers it done). The owner's explicit acceptance is therefore
a recorded decision, never a silent upgrade:

  * the files that are really there (latest version of each) move to ``accepted`` bound to their sha256, by "owner:<name>";
  * what the judge or the criteria still reproached is kept as the RESERVES of the acceptance and shown with the outcome;
  * the outcome becomes "succeeded" with ``with_reserve`` true: counted as a success, labelled as one that carries reserves;
  * a file that is empty or not the format its extension announces can never be accepted (the owner cannot accept a broken file);
  * the packaging then runs normally on the accepted files, so the delivery is real.

Nothing here lowers a control: the verdicts, the defects and the criteria stay on record as they were.
"""

from __future__ import annotations

from typing import Any

from . import lifecycle as LC
from . import nonconforming
from .builtins.deliver import latest_under
from .contracts import Task, TaskStatus, Ticket, TicketStatus
from .engine import GraphError
from .filetype import invalid_artifact_reason

KEY = "owner_acceptance.{}"
_OPEN = (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.PENDING, TaskStatus.READY, TaskStatus.WAITING_DECISION)


def get(store: Any, ticket_id: str) -> dict[str, Any] | None:
    """The recorded acceptance of this ticket, or None."""
    try:
        d = store.meta_get(KEY.format(ticket_id))
    except Exception:
        return None
    return d if isinstance(d, dict) and d.get("by") else None


def accept(engine: Any, artifacts: Any, ticket_id: str, by: str = "owner", note: str = "") -> dict[str, Any]:
    """Record the owner's acceptance with reserve and let the delivery go through. Raises GraphError when it cannot be accepted."""
    store = engine.store
    with engine._lock:
        t = store.require(Ticket, ticket_id)
        if t.status in (TicketStatus.DONE, TicketStatus.CANCELLED):
            raise GraphError("ce ticket est d\u00e9j\u00e0 clos")
        tasks = store.find(Task, ticket_id=ticket_id)
        if any(x.status == TaskStatus.RUNNING for x in tasks):
            raise GraphError("une \u00e9tape tourne encore : attends sa fin avant d'accepter")
        package = next(iter(sorted((x for x in tasks if x.capability == "deliver.package"), key=lambda x: x.updated_at, reverse=True)), None)
        include = list(((package.params if package else {}) or {}).get("include") or ["app", "result"])
        files = latest_under(store, ticket_id, include)
        if not files:
            raise GraphError("aucun fichier \u00e0 accepter : rien n'a \u00e9t\u00e9 produit")
        broken = []
        for name, a in sorted(files.items()):
            why = "fichier vide" if int(a.size_bytes or 0) <= 0 else invalid_artifact_reason(artifacts, a)
            if why:
                broken.append(f"{name} ({why})")
        if broken:
            raise GraphError("un fichier invalide ne peut pas \u00eatre accept\u00e9 : " + " ; ".join(broken[:5]))
        who = f"owner:{by}"
        reason = ("accept\u00e9 par le propri\u00e9taire avec r\u00e9serve" + (f" : {note}" if note else ""))[:300]
        accepted = []
        with store.transaction():
            for name, a in sorted(files.items()):
                sha = LC.file_sha256(artifacts.path(a)) or a.sha256
                md = dict(a.metadata or {})
                if LC.state_of(md) not in (LC.VALIDATED, LC.ACCEPTED):
                    md = LC.transition(md, LC.VALIDATED, sha256=sha, by=who, reason=reason)
                md = LC.transition(md, LC.ACCEPTED, sha256=sha, by=who, reason=reason)
                a.metadata = md
                store.put(a)
                accepted.append(f"{name}@v{a.version}")
        reserves = [d for d in nonconforming.defects_of(tasks)][:20]
        try:  # what the judge asked to improve (an "evolution" verdict) is a reserve too
            from . import improvements

            reserves += [str(p.get("title") or p.get("objective") or "")[:300] for p in improvements.load(store, ticket_id)
                         if p.get("status") in ("accepted", "scheduled", "pending") and (p.get("title") or p.get("objective"))][:10]
        except Exception:
            pass
        record = {"by": by, "note": note[:500], "reserves": reserves, "files": accepted,
                  "at": __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()}
        store.meta_set(KEY.format(ticket_id), record)
        for x in tasks:  # what was still waiting on a verdict the owner has just made is moot
            if x.status in _OPEN and x.capability != "deliver.package":
                engine._set_task(x, TaskStatus.CANCELLED, f"accept\u00e9 par le propri\u00e9taire ({x.status}: {x.status_reason})"[:300])
        for x in tasks:
            if x.status in _OPEN and x.capability == "deliver.package":
                engine._set_task(x, TaskStatus.CANCELLED, "accept\u00e9 par le propri\u00e9taire : le paquet est refait sur les fichiers accept\u00e9s")
        new_package = Task(ticket_id=ticket_id, title="Rassembler le r\u00e9sultat (accept\u00e9 par le propri\u00e9taire)", capability="deliver.package",
                           params=dict((package.params if package else {}) or {"include": include}), priority=0, max_attempts=1, created_by="owner")
        engine.add_tasks(ticket_id, [new_package], created_by="owner", reason="acceptation du propri\u00e9taire : livraison des fichiers accept\u00e9s")
        if t.status in (TicketStatus.FAILED, TicketStatus.INTERRUPTED, TicketStatus.PAUSED):
            engine._set_ticket_status(ticket_id, TicketStatus.ACTIVE, f"accept\u00e9 par le propri\u00e9taire ({by})")
        engine.bus.emit("ticket.owner_accepted", f"accept\u00e9 par {by} avec r\u00e9serve : {len(accepted)} fichier(s)", ticket_id=ticket_id,
                        project_id=t.project_id, data={"files": accepted, "reserves": reserves, "note": note[:300]})
    engine.refresh(ticket_id)
    return record
