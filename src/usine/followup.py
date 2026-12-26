"""Going further on what was delivered (16/12, owner: "add pictures to each creature" wrote on a delivered game did
nothing).

A delivered ticket is frozen, so what is asked on it becomes a new version: a new ticket that starts with the files of
the delivery and is planned from the instruction. Nothing already made is made again. Versions are chained
(v1 -> v2 -> v3) and stay in the same project.
"""

from __future__ import annotations

import re
import threading
from datetime import UTC
from typing import Any

from .contracts import Artifact, Request, RequestStatus, Task, Ticket, TicketStatus

KEY = "followups"  # new ticket id -> {"of": previous id, "root": first id, "version": n}
ABANDONED = "followups.abandoned"  # ticket id -> {"at", "by": the version that went on from an older one, "note"}
NOTES = "followups.notes"  # ticket id -> [{"at", "text", "restart": bool}] what the owner said about a version
# Exports et vues de contrôle : jamais recopiés comme du code source dans la version suivante.
NOT_CARRIED = ("delivery.zip", "project.zip", "test-report.txt", "inputs/", "discovered/", "preuves/")
EXCERPT = 1500
EXCERPTS = 6000
_LOCK = threading.Lock()


def links(store: Any) -> dict[str, dict[str, Any]]:
    return store.meta_get(KEY, {}) or {}


def versions(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    """Every version of the same work, oldest first. Empty when the ticket was never followed up."""
    all_ = links(store)
    root = all_.get(ticket_id, {}).get("root", ticket_id)
    chain = [(1, root), *sorted((v["version"], k) for k, v in all_.items() if v["root"] == root)]
    if len(chain) == 1:
        return []
    gone = store.meta_get(ABANDONED, {}) or {}
    out = []
    for n, tid in chain:
        t = store.get(Ticket, tid)
        if t is not None:
            out.append({"version": n, "ticket_id": tid, "title": t.title, "status": str(t.status), "of": all_.get(tid, {}).get("of"), "abandoned": gone.get(tid)})
    return out


def note(store: Any, ticket_id: str, text: str, restart: bool = False) -> None:
    """What the owner says about a version, kept with it (the consigne of a restart is kept too)."""
    from datetime import datetime

    with _LOCK:
        notes = store.meta_get(NOTES, {}) or {}
        notes.setdefault(ticket_id, []).append({"at": datetime.now(UTC).isoformat(), "text": text.strip(), "restart": restart})
        store.meta_set(NOTES, notes)


def notes_for(store: Any, keys: set[str]) -> dict[str, list[dict[str, Any]]]:
    """What the owner said about steps and files (keys are task or artifact ids)."""
    return {k: v for k, v in (store.meta_get(NOTES, {}) or {}).items() if k in keys}


def remarks_text(store: Any, ticket_id: str) -> str:
    """The owner's remarks on this request's steps and files, as an instruction block every model step reads (18/12)."""
    saved = store.meta_get(NOTES, {}) or {}
    if not saved:
        return ""
    # A new version is still the same work: the remarks written on the versions it comes from (its "of" ancestors)
    # are transmitted too. Without them a V2 silently forgot what the owner had said about a step or a file.
    all_, chain, cur, seen = links(store), [], ticket_id, set()
    while cur and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        cur = (all_.get(cur) or {}).get("of")
    labels: dict[str, str] = {}
    for tid in chain:
        labels |= {t.id: t.title for t in store.find(Task, ticket_id=tid)}
        labels |= {a.id: a.name for a in store.find(Artifact, ticket_id=tid)}
    lines = [f"- about « {labels[k]} »: {n['text']}" for k, ns in saved.items() if k in labels for n in ns if not n.get("restart")]
    if not lines:
        return ""
    return "THE OWNER'S REMARKS ON THIS WORK (they are instructions: take them into account, they win over your own taste):\n" + "\n".join(lines[-12:])


def notes(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    return (store.meta_get(NOTES, {}) or {}).get(ticket_id, [])


def delivered_files(artifacts: Any, ticket_id: str) -> dict[str, Artifact]:
    """The latest version of each file of a ticket, without its packaging."""
    latest: dict[str, Artifact] = {}
    for a in artifacts.store.find(Artifact, ticket_id=ticket_id):
        if a.name.startswith(NOT_CARRIED) or a.metadata.get("deleted"):
            continue
        if a.name not in latest or a.version > latest[a.name].version:
            latest[a.name] = a
    return dict(sorted(latest.items()))


def request_text(artifacts: Any, old: Ticket, files: dict[str, Artifact], instruction: str, version: int) -> str:
    """What the planner reads: the instruction first, then what already exists."""
    left, excerpts = EXCERPTS, []
    for name, a in files.items():
        if left <= 0 or a.mime.startswith(("image/", "video/", "audio/")) or "test" in name or name.endswith((".css", ".md")):
            continue
        try:
            body = artifacts.path(a).read_text(encoding="utf-8")[: min(EXCERPT, left)]
        except UnicodeDecodeError:  # not a text
            continue
        left -= len(body)
        excerpts.append(f"=== {name} ===\n{body}")
    program = sorted({n.split("/")[0] for n in files if n.startswith("app/")})
    how = (
        "\nThe program is under app/. To give it pictures: one media.image step per picture, with params "
        '{"save_as": "app/assets/<name>", "prompt": "<what it shows>"}; then one software.change step (params '
        '{"project": "app", "instruction": "..."}) that uses them (inside the code the picture is assets/<name>, relative '
        'to app/); then software.test; then deliver.package with params '
        '{"include": ["app"]}.'
        if program
        else ""
    )
    return (
        f"{instruction.strip()}\n\n"
        f"This is version {version} of “{old.title}”, already delivered. Its files are already in this ticket: "
        f"{', '.join(files) or 'none'}. Change or complete them: do not start over and do not make again what exists.{how}\n\n"
        + ("\n\n".join(excerpts))
    ).strip()


def is_program(files: Any) -> bool:
    return any(n.startswith("app/") for n in files)


def start(engine: Any, artifacts: Any, ticket_id: str, instruction: str, author: str = "web", steps: Any = None, restart: bool = False) -> Ticket:
    """steps: a function (new ticket id -> tasks) when what to do is already known; else the planner decides.

    restart (18/12, owner): go on from THIS version, whichever it is. The new version takes its files and plan, the instruction
    is its brief, and every later version is set aside (kept on screen, faded, paused if it was still running)."""
    store = engine.store
    old = store.require(Ticket, ticket_id)
    if old.status != TicketStatus.DONE and not restart:
        raise ValueError("only a delivered request gets a new version; write to it while it is in progress")
    if not instruction.strip():
        raise ValueError("say what to add or change")
    with _LOCK:
        all_ = links(store)
        root = all_.get(old.id, {}).get("root", old.id)
        # the next version goes on from the latest delivered one, not from an older version clicked by mistake,
        # and never from a branch that was abandoned by a restart (its status can still be "done").
        done = [v for v in versions(store, old.id) if v["status"] == "done" and not v["abandoned"]]
        base = old if restart else (store.require(Ticket, done[-1]["ticket_id"]) if done else old)
        version = 1 + max([1] + [v["version"] for v in all_.values() if v["root"] == root])
        files = delivered_files(artifacts, base.id)
        first = store.require(Ticket, root) if store.get(Ticket, root) else base
        text = request_text(artifacts, first, files, instruction, version)
        if restart:
            plan = [f"- {t.title} ({t.status})" for t in sorted(store.find(Task, ticket_id=base.id), key=lambda t: t.created_at) if t.capability != "plan.request"]
            text += f"\n\nThe plan of the version this one goes on from (v{all_.get(base.id, {}).get('version', 1)}), to keep what still fits:\n" + "\n".join(plan[:40])
        # what the user reads stays their words; the files and excerpts are for the models (goal and plan)
        shown = f"{instruction.strip()}\n\nSuite de « {first.title} » (version {version}) : les fichiers livrés sont repris."
        # 18/12 (the owner: « je dois relancer moi-même alors qu'aucun résultat satisfaisant »): the owner's ORIGINAL attachments go on with
        # the request. A new version of a 3D model had only .glb files, no picture: the planner asked for the photo again and waited.
        # Every type follows (CSV, PDF, sound, model...), not only images: a V2 that loses the owner's source data cannot continue it.
        originals: list[str] = []
        for rid in (first.request_id, base.request_id):
            r0 = store.get(Request, rid) if rid else None
            for i in (r0.attachments if r0 else []):
                if i not in originals and store.get(Artifact, i) is not None:
                    originals.append(i)
        req = engine.create_request(shown, project_id=base.project_id, source="web", author=author, attachments=originals)
        engine.set_request_status(req.id, RequestStatus.ANALYZING)
        new = engine.create_ticket(
            f"v{version} : {first.title}"[:90],
            request_id=req.id,
            project_id=base.project_id,
            goal=text,
            priority=base.priority,
            flow=base.flow,
            kind=base.kind,
        )
        # the delivery is put in the new ticket BEFORE any step exists, so no step can run without it
        copies = [
            artifacts.put_bytes(
                name, artifacts.path(a).read_bytes(), filename=artifacts.path(a).name, ticket_id=new.id, kind=a.kind, mime=a.mime
            )
            for name, a in files.items()
        ]
        all_[new.id] = {"of": base.id, "root": root, "version": version}
        store.meta_set(KEY, all_)
        if restart:
            _set_aside(engine, store, base, new.id, instruction)
        # Every delivered artifact is an available input for the new plan. The
        # previous filter exposed only images/videos, so a V2 containing a GLB
        # silently regenerated media and then rendered the wrong model. Programs
        # keep their existing special handling, but media continuations must see
        # GLB, images and renders together so the Planner can preserve identity.
        attached = [] if is_program(files) else list(dict.fromkeys(originals + [c.id for c in copies]))
        engine.activate(new.id)
        plan = Task(
            ticket_id=new.id,
            title="Understand what to add and plan it",
            capability="plan.request",
            inputs={"request": text, "project_id": base.project_id, "attachments": attached, "line": "code" if is_program(files) else "", "followup": True},
            priority=0,
        )
        engine.add_tasks(new.id, steps(new.id) if steps else [plan], created_by="intake", reason="new version")
    if restart:
        note(store, base.id, instruction, restart=True)
    engine.bus.emit("ticket.followup", f"version {version} of {first.title[:60]} started", ticket_id=base.id, data={"new": new.id})
    return store.require(Ticket, new.id)


def original_prompt(store: Any, ticket_id: str) -> str:
    """The words the owner first wrote for this request (what « Annuler tout et recommencer » shows again, editable)."""
    t = store.require(Ticket, ticket_id)
    req = store.get(Request, t.request_id) if t.request_id else None
    text = ((req.text if req else "") or t.goal or t.title).strip()
    return re.sub(r"\n\nSuite de « .* » \(version \d+\) : les fichiers livrés sont repris\.\s*$", "", text, flags=re.S).strip()  # added by start()


def start_over(engine: Any, ticket_id: str, prompt: str, author: str = "web", abandon: bool = True) -> Ticket:
    """18/12 (the owner: « annuler tout et recommencer avec le prompt d'origine »): a new ticket takes the same request again from zero,
    through the normal circuit (plan, then steps), with the prompt as the owner wants it now. Nothing of the old run is carried
    over: no file, no plan. The old one stays on screen as an abandoned version, chained to the new one (v1 -> v2).
    Whatever the old one was still doing must be stopped BEFORE (web.py), so it does not compete for the card."""
    store = engine.store
    old = store.require(Ticket, ticket_id)
    prompt = prompt.strip()
    if not prompt:
        raise ValueError("le prompt est vide")
    req0 = store.get(Request, old.request_id) if old.request_id else None
    # the production line the first plan was given (image, video, 3D...), so the same circuit is taken again
    plans = sorted((t for t in store.find(Task, ticket_id=old.id) if t.capability == "plan.request" and not t.inputs.get("followup")), key=lambda t: t.created_at)
    line = next((str(t.inputs.get("line") or "") for t in plans if t.inputs.get("line")), "")
    with _LOCK:
        all_ = links(store)
        root = all_.get(old.id, {}).get("root", old.id)
        version = 1 + max([1] + [v["version"] for v in all_.values() if v["root"] == root])
        title = re.sub(r"^v\d+ : ", "", old.title)
        req = engine.create_request(prompt, project_id=old.project_id, source="web", author=author, attachments=list(req0.attachments) if req0 else [])
        new = engine.intake(req.id, title=f"v{version} : {title}"[:90], priority=old.priority, line=line, flow=old.flow, kind=old.kind)
        all_[new.id] = {"of": old.id, "root": root, "version": version}
        store.meta_set(KEY, all_)
        from datetime import datetime

        if abandon:  # a non-conforming result is NOT abandoned: it stays a failure on its own, the new try is linked to it
            gone = store.meta_get(ABANDONED, {}) or {}
            gone[old.id] = {"at": datetime.now(UTC).isoformat(), "by": new.id, "from": old.id, "note": "annulée, refaite depuis zéro"}
            store.meta_set(ABANDONED, gone)
    engine.bus.emit("ticket.followup", f"« {title[:60]} » recommencée à zéro (v{version})", ticket_id=old.id, data={"new": new.id, "start_over": True})
    return store.require(Ticket, new.id)


def _set_aside(engine: Any, store: Any, base: Ticket, new_id_: str, instruction: str) -> None:
    """The versions after the one we go on from are abandoned: still there, but faded, and no more work is done on them."""
    from datetime import datetime

    keep = links(store).get(base.id, {}).get("version", 1)
    gone = store.meta_get(ABANDONED, {}) or {}
    # Restarting from a version that is still alive (active, on hold, waiting for an answer) replaces it: it must stop
    # working, otherwise the old version and the new one both run and the factory keeps trying to finish the old one.
    # A delivered version stays as it was (the history shows it as the one the new version comes from).
    if base.status not in (TicketStatus.DONE, TicketStatus.CANCELLED, TicketStatus.FAILED):
        gone[base.id] = {"at": datetime.now(UTC).isoformat(), "by": new_id_, "from": base.id, "note": instruction.strip()[:300]}
        try:
            engine.pause(base.id, by="restart")
        except Exception:  # a version that cannot be paused is only marked
            pass
    for v in versions(store, base.id):
        if v["version"] <= keep or v["ticket_id"] == new_id_ or v["ticket_id"] in gone:
            continue
        gone[v["ticket_id"]] = {"at": datetime.now(UTC).isoformat(), "by": new_id_, "from": base.id, "note": instruction.strip()[:300]}
        if v["status"] in ("active", "waiting_decision", "draft"):
            try:
                engine.pause(v["ticket_id"], by="restart")
            except Exception:  # a version that cannot be paused is only marked
                pass
    store.meta_set(ABANDONED, gone)


def lineage(store: Any, artifacts: Any, ticket_id: str) -> dict[str, Any]:
    """Every version of the same work with its plan, its files and what the owner said, for the combined view."""
    from .contracts import Task as _Task

    vs = versions(store, ticket_id) or [{"version": 1, "ticket_id": ticket_id, "title": store.require(Ticket, ticket_id).title, "status": str(store.require(Ticket, ticket_id).status), "of": None, "abandoned": None}]
    out = []
    for v in vs:
        tid = v["ticket_id"]
        tasks = sorted(store.find(_Task, ticket_id=tid), key=lambda t: t.created_at)
        shown = [t for t in tasks if not t.params.get("superseded")]
        arts = [a for a in store.find(Artifact, ticket_id=tid) if not a.metadata.get("deleted") and not a.name.startswith(NOT_CARRIED)]
        out.append(
            v
            | {
                "notes": notes(store, tid),
                "tasks": [{"id": t.id, "title": t.title, "capability": t.capability, "status": str(t.status), "depends_on": t.depends_on, "wave": 0} for t in shown],
                "artifacts": [{"id": a.id, "name": a.name, "task_id": a.task_id, "mime": a.mime, "version": a.version} for a in arts],
            }
        )
    return {"current": ticket_id, "versions": out}
