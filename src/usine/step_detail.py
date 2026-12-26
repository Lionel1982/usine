"""Detail of one step (22/12, the owner: « voir des choses plus précises sur ce qui est en cours, ce qui se fait vraiment,
sur quoi je pourrai agir »).

One function reads what the factory really knows about a step, from the places where it is already written (the task and its
runs, the events, the model call journal `logs/llm_calls.jsonl`, the progress file and the live log of the run, the artifacts,
the owner's remarks and the attached controllers) and says which actions are possible NOW, with the reason when one is not.
Nothing here writes: actions stay in the engine (retry, cancel) and in `skip`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import attach, followup
from .contracts import Artifact, Run, RunStatus, Task, TaskStatus, Ticket

CALL_WINDOW = 400_000  # bytes read at the end of the model call journal
LIVE_LOG_BYTES = 6000
FINAL = {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED}
STEP_EVENTS = {"task.status", "task.waiting", "run.started", "run.succeeded", "run.failed", "run.interrupted", "run.timeout", "plan.changed", "task.created"}


def live_log_path(home: Path, run_id: str) -> Path:
    return Path(home) / "progress" / f"{run_id}.log"


def _tail(path: Path, nbytes: int) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - nbytes))
            raw = f.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="replace")
    return text if size <= nbytes else text.split("\n", 1)[-1]


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def model_calls(home: Path, task: Task, since: float | None) -> list[dict[str, Any]]:
    """Model calls of this step: the journal names the caller « <role> <task title> » (cut at 120 characters)."""
    raw = _tail(Path(home) / "logs" / "llm_calls.jsonl", CALL_WINDOW)
    key = task.title[:70]
    out = []
    for line in raw.splitlines():
        try:
            c = json.loads(line)
        except ValueError:
            continue
        who = str(c.get("qui") or "")
        if key not in who or (since is not None and float(c.get("t") or 0) < since - 2):
            continue
        out.append(
            {
                "at": c.get("t"),
                "role": who.split(" ", 1)[0],
                "model": c.get("modele"),
                "seconds": c.get("secondes"),
                "load_s": c.get("chargement_s"),
                "tokens_in": c.get("entree"),
                "tokens_out": c.get("sortie"),
                "ok": c.get("ok", True),
                "error": c.get("erreur"),
                "end": c.get("fin"),
                "cut": bool(c.get("coupee")),
            }
        )
    return out[-40:]


def skippable(store: Any, task: Task) -> tuple[bool, str]:
    """A step can be skipped when nothing that comes after it reads what it would have produced."""
    if task.status in FINAL or task.status == TaskStatus.RUNNING:
        return False, "elle est déjà terminée ou en cours" if task.status != TaskStatus.RUNNING else "elle tourne : attends la fin ou arrête la demande"
    users = []
    for t in store.find(Task, ticket_id=task.ticket_id):
        if t.id != task.id and t.status != TaskStatus.CANCELLED and task.id in json.dumps([t.inputs, t.params], default=str):
            users.append(t.title)
    if users:
        return False, f"« {users[0][:60]} » lit son résultat" + (f" (et {len(users) - 1} autre(s))" if len(users) > 1 else "")
    return True, ""


def actions(store: Any, task: Task, runs: list[Run], ticket: Ticket | None) -> list[dict[str, Any]]:
    paused = ticket is not None and str(ticket.status) == "paused"
    running = task.status == TaskStatus.RUNNING
    can_retry = not running
    ok_skip, why_skip = skippable(store, task)
    out = [
        {"id": "retry", "label": "Relancer l'étape", "enabled": can_retry, "why": "" if can_retry else "elle tourne en ce moment",
         "hint": "Repart à zéro : les essais sont remis à 0, les composants écartés sont de nouveau permis."},
        {"id": "skip", "label": "Sauter l'étape", "enabled": ok_skip, "why": why_skip,
         "hint": "La marque faite sans la lancer ; les étapes suivantes continuent."},
        {"id": "cancel", "label": "Abandonner l'étape", "enabled": not running and task.status not in FINAL, "why": "" if not running and task.status not in FINAL else ("elle tourne : suspends la demande" if running else "elle est déjà terminée"),
         "hint": "Les étapes qui en dépendent seront bloquées."},
        {"id": "note", "label": "Donner une consigne", "enabled": True, "why": "",
         "hint": "Lue par tous les modèles de cette demande dès leur prochain appel, avec ta remarque sur cette étape."},
        {"id": "pause", "label": "Reprendre la demande" if paused else "Suspendre la demande", "enabled": ticket is not None, "why": "",
         "hint": "L'étape en cours finit ou est coupée sans compter d'essai ; rien de nouveau ne démarre." if not paused else "L'usine reprend là où elle s'est arrêtée."},
    ]
    return out


def build(store: Any, registry: Any, home: str | Path, task_id: str) -> dict[str, Any]:
    home = Path(home)
    task = store.require(Task, task_id)
    ticket = store.get(Ticket, task.ticket_id)
    all_tasks = store.find(Task, ticket_id=task.ticket_id)
    by_id = {t.id: t for t in all_tasks}
    runs = sorted(store.find(Run, task_id=task_id), key=lambda r: r.started_at)
    last = runs[-1] if runs else None
    manifest = registry.components.get(last.component_id) if last else None
    config = (manifest.execution.config if manifest is not None else {}) or {}

    since = last.started_at.timestamp() if last else None
    calls = model_calls(home, task, since) if (last and task.status in (TaskStatus.RUNNING, TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.READY)) else []
    live_log = _tail(live_log_path(home, last.id), LIVE_LOG_BYTES) if last else ""
    progress = _read_json(home / "progress" / f"{last.id}.json") if last and task.status == TaskStatus.RUNNING else None

    run_rows = []
    for r in runs:
        run_rows.append(
            {
                "id": r.id,
                "component": r.component_id,
                "status": str(r.status),
                "started_at": r.started_at.isoformat(),
                "ended_at": r.ended_at.isoformat() if r.ended_at else None,
                "seconds": r.metrics.get("duration_s"),
                "llm_calls": r.metrics.get("llm_calls"),
                "tokens_in": r.metrics.get("prompt_tokens"),
                "tokens_out": r.metrics.get("output_tokens"),
                "why": r.selection_reason,
                "error": r.error,
                "log_tail": r.log_tail[-1500:] if r.status != RunStatus.SUCCEEDED or r is last else "",
            }
        )

    arts = [a for a in store.find(Artifact, task_id=task_id)]
    events = [e for e in store.events(ticket_id=task.ticket_id, limit=1000) if e.task_id == task_id and e.type in STEP_EVENTS][-25:]
    notes = followup.notes_for(store, {task_id}).get(task_id, [])
    att = attach.for_ticket(store, task.ticket_id).get(task_id, [])
    dependents = [t for t in all_tasks if task_id in t.depends_on and t.status != TaskStatus.CANCELLED]
    waiting = None
    for e in events:
        if e.type == "task.waiting":
            waiting = (e.data or {}).get("reason", e.summary)
        elif e.type in ("run.started", "task.status"):
            waiting = None
    files = []
    for key in ("files", "changed_files", "files_changed", "touched", "modified"):
        v = task.outputs.get(key)
        if isinstance(v, list):
            files += [str(x if not isinstance(x, dict) else x.get("path") or x.get("name") or x) for x in v]
        elif isinstance(v, dict):
            files += [str(k) for k in v]
    return {
        "task": {
            "id": task.id, "title": task.title, "capability": task.capability, "status": str(task.status), "reason": task.status_reason,
            "attempts": task.attempts, "max_attempts": task.max_attempts, "created_by": task.created_by, "excluded": task.excluded_components,
            "component_hint": task.component_hint, "updated_at": task.updated_at.isoformat(), "ticket_id": task.ticket_id,
            "justification": task.justification, "success_criteria": task.success_criteria, "expected_outputs": task.expected_outputs,
        },
        "now": {
            "running": task.status == TaskStatus.RUNNING,
            "component": last.component_id if last else None,
            "model": config.get("model") or (calls[-1]["model"] if calls else None),
            "since": last.started_at.isoformat() if last and task.status == TaskStatus.RUNNING else None,
            "progress": progress,
            "waiting": waiting if task.status == TaskStatus.READY else None,
            "live_log": live_log,
            "calls": calls,
            "calls_totals": {
                "n": len(calls), "tokens_in": sum(c["tokens_in"] or 0 for c in calls), "tokens_out": sum(c["tokens_out"] or 0 for c in calls),
                "seconds": round(sum(c["seconds"] or 0 for c in calls), 1), "load_s": round(sum(c["load_s"] or 0 for c in calls), 1),
                "failed": sum(1 for c in calls if not c["ok"] or c["cut"]),
            },
        },
        "runs": run_rows,
        "depends_on": [{"id": i, "title": by_id[i].title, "status": str(by_id[i].status)} for i in task.depends_on if i in by_id],
        "dependents": [{"id": t.id, "title": t.title, "status": str(t.status)} for t in dependents],
        "artifacts": [{"id": a.id, "name": a.name, "kind": a.kind, "size": a.size_bytes, "version": a.version} for a in arts][:60],
        "files": files[:60],
        "outputs_keys": sorted(task.outputs)[:30],
        "events": [{"at": e.ts.isoformat(), "type": e.type, "summary": e.summary, "data": e.data} for e in events],
        "notes": notes,
        "attachments": att,
        "actions": actions(store, task, runs, ticket),
        "ticket": {"id": ticket.id, "title": ticket.title, "status": str(ticket.status)} if ticket else None,
    }


def skip(engine: Any, task_id: str, by: str = "human") -> Task:
    """Mark a step as done without running it; refused when a later step reads what it would have produced."""
    task = engine.store.require(Task, task_id)
    ok, why = skippable(engine.store, task)
    if not ok:
        raise ValueError(f"cette étape ne peut pas être sautée : {why}")
    with engine._lock:
        engine._set_task(task, TaskStatus.SUCCEEDED, f"skipped by {by}")
    engine.refresh(task.ticket_id)
    return engine.store.require(Task, task_id)
