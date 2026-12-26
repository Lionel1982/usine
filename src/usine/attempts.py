"""PLAN-004: change strategy after a failed attempt and compare both attempts.

When the engine asks for a replan, the first attempt is snapshotted (pattern,
tasks, criteria, cost) and the replacement plan receives a different pattern.
At the end of the ticket the two attempts are compared on the same required
criteria contract, with tokens, seconds and task outcomes reported alongside.
The comparison is evidence, not an automatic proof that one pattern is
universally better.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from . import meta, patterns
from .contracts import Run, Task, Ticket, TicketStatus, now
from .events import EventBus

KEY = "attempt.compare:"
HISTORY = "attempt.history:"  # + ticket id: [{pattern, cause, remedy}] of the attempts already made
INDEX = "attempt.compare.index"
SCHEMA = "usine.attempt_comparison@1"


def _next_pattern(previous: str) -> str:
    """A deterministic, genuinely different orchestration pattern."""
    choices = [name for name in patterns.PATTERNS if name != previous]
    return "supervisor" if "supervisor" in choices else (choices[0] if choices else previous)


def _criteria(store: Any, ticket_id: str) -> dict[str, Any]:
    progress = meta.load_progress(store, ticket_id) or {}
    criteria = [c for c in (progress.get("criteria") or []) if isinstance(c, dict)]
    required = [c for c in criteria if c.get("required", True)]
    satisfied = [c for c in required if str(c.get("status") or "") == "satisfied"]
    missing = [str(c.get("id") or "") for c in required if str(c.get("status") or "") != "satisfied"]
    basis = sorted((str(c.get("id") or ""), str(c.get("text") or ""), bool(c.get("required", True))) for c in required)
    fingerprint = hashlib.sha256(json.dumps(basis, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return {
        "required": len(required), "satisfied": len(satisfied),
        "satisfied_ids": [str(c.get("id") or "") for c in satisfied],
        "unsatisfied_ids": missing, "fingerprint": fingerprint,
    }


def _cost(store: Any, ticket_id: str, task_ids: list[str] | set[str]) -> dict[str, Any]:
    wanted = set(task_ids)
    runs = [r for r in store.find(Run, ticket_id=ticket_id) if r.task_id in wanted]
    prompt = sum(float((r.metrics or {}).get("prompt_tokens") or 0) for r in runs)
    output = sum(float((r.metrics or {}).get("output_tokens") or 0) for r in runs)
    seconds = 0.0
    for run in runs:
        value = (run.metrics or {}).get("duration_s")
        if value not in (None, ""):
            seconds += float(value)
        elif run.started_at and run.ended_at:
            seconds += max(0.0, (run.ended_at - run.started_at).total_seconds())
    return {
        "runs": len(runs), "prompt_tokens": int(prompt), "output_tokens": int(output),
        "tokens": int(prompt + output), "run_seconds": round(seconds, 2),
    }


def _task_rows(tasks: list[Task]) -> list[dict[str, Any]]:
    return [{
        "id": t.id, "title": t.title, "capability": t.capability,
        "status": getattr(t.status, "value", str(t.status)),
        "status_reason": str(t.status_reason or "")[:400],
    } for t in tasks]


def begin_retry(store: Any, ticket: Ticket, tasks: list[Task], failures: list[str] | str) -> dict[str, Any]:
    """Snapshot attempt 1 and choose another pattern for the retry."""
    existing = store.meta_get(KEY + ticket.id)
    if isinstance(existing, dict) and not existing.get("comparison"):
        return existing
    old_pattern = patterns.pattern_of(store, ticket.id)
    # 23/12: diagnose before retrying. Changing the pattern only fits a wrong plan; a busy card, a missing model or a spent budget
    # is not the method's fault, and a pattern already tried on this ticket is not tried twice.
    from . import diagnosis

    diag = diagnosis.diagnose(failures)
    history = list(store.meta_get(HISTORY + ticket.id, []) or [])
    tried = [h["pattern"] for h in history if h.get("pattern")]
    if diag["change_pattern"]:
        new_pattern = diagnosis.choose_pattern(old_pattern, tried, list(patterns.PATTERNS))
    else:
        new_pattern = old_pattern
    store.meta_set(HISTORY + ticket.id, [*history, {"pattern": old_pattern, "cause": diag["cause"], "remedy": diag["remedy"]}][-10:])
    baseline_tasks = _task_rows(tasks)
    baseline_ids = [row["id"] for row in baseline_tasks]
    reason = failures if isinstance(failures, str) else "\n".join(str(x) for x in failures)
    stamp = now().isoformat()
    row = {
        "schema": SCHEMA, "ticket_id": ticket.id, "created_at": stamp,
        "baseline": {
            "attempt": 1, "outcome": "failed", "pattern": old_pattern,
            "tasks": baseline_tasks, "task_ids": baseline_ids,
            "criteria": _criteria(store, ticket.id),
            "cost": _cost(store, ticket.id, baseline_ids),
        },
        "retry": {
            "attempt": 2, "pattern": new_pattern, "started_at": stamp,
            "reason": reason[:2000],
            "why": (f"changer de stratégie après l'échec du pattern {old_pattern}" if diag["change_pattern"]
                    else f"même méthode ({old_pattern}) : la cause n'est pas le plan ({diag['cause']})"),
            "diagnosis": diag,
        },
        "comparison": None,
    }
    store.meta_set(KEY + ticket.id, row)
    index = list(store.meta_get(INDEX, []) or [])
    if ticket.id not in index:
        index.append(ticket.id)
        store.meta_set(INDEX, index)
    EventBus(store).emit(
        "attempt.strategy_changed",
        (f"essai 2 : pattern {new_pattern} après l'échec de {old_pattern}" if diag["change_pattern"]
         else f"essai 2 : même pattern {old_pattern}, cause diagnostiquée : {diag['cause']} ({diag['advice']})"),
        ticket_id=ticket.id,
        data={"from": old_pattern, "to": new_pattern, "reason": reason[:600], "diagnosis": diag},
    )
    return row


def build_comparison(store: Any, ticket: Ticket, row: dict[str, Any]) -> dict[str, Any]:
    """Compare attempt 2 (the live tasks after the snapshot) with attempt 1."""
    baseline = row.get("baseline") or {}
    baseline_ids = set(baseline.get("task_ids") or [])
    tasks = store.find(Task, ticket_id=ticket.id)
    retry_tasks = [t for t in tasks if t.id not in baseline_ids]
    retry_ids = {t.id for t in retry_tasks}
    current_criteria = _criteria(store, ticket.id)
    before = baseline.get("criteria") or {}
    same_basis = before.get("fingerprint") == current_criteria.get("fingerprint")
    outcome = getattr(ticket.status, "value", str(ticket.status))
    statuses: dict[str, int] = {}
    for task in retry_tasks:
        status = getattr(task.status, "value", str(task.status))
        statuses[status] = statuses.get(status, 0) + 1
    criteria_delta = int(current_criteria.get("satisfied") or 0) - int(before.get("satisfied") or 0)
    if not same_basis:
        verdict = "not_comparable"
    elif outcome == "done" and criteria_delta >= 0:
        verdict = "retry_better"
    elif outcome == "done":
        verdict = "mixed"
    elif criteria_delta > 0:
        verdict = "mixed"
    elif criteria_delta < 0:
        verdict = "baseline_better"
    else:
        verdict = "inconclusive"
    retry = {
        "attempt": 2, "pattern": (row.get("retry") or {}).get("pattern", ""),
        "outcome": outcome, "tasks": _task_rows(retry_tasks),
        "task_statuses": statuses, "criteria": current_criteria,
        "cost": _cost(store, ticket.id, retry_ids),
    }
    why = {
        "retry_better": "le second essai atteint les critères requis et le ticket aboutit",
        "baseline_better": "le second essai satisfait moins de critères requis que le premier",
        "mixed": "le second essai progresse sur les critères mais le ticket n'est pas done, ou inverse",
        "equal": "aucune différence sur les critères requis",
        "inconclusive": "le second essai n'améliore pas les critères requis et n'aboutit pas",
        "not_comparable": "le contrat de critères requis a changé entre les deux essais",
    }[verdict]
    return {
        "schema": SCHEMA, "ticket_id": ticket.id, "created_at": now().isoformat(),
        "comparison_basis": {
            "scale": "mêmes critères obligatoires du Goal/Progress Ledger",
            "criteria_fingerprint": current_criteria.get("fingerprint"),
            "baseline_fingerprint": before.get("fingerprint"), "same_required_criteria": same_basis,
        },
        "baseline": baseline, "retry": retry,
        "criteria_delta": criteria_delta, "verdict": verdict, "why": why,
    }


def collect_finished(host: Any) -> list[dict[str, Any]]:
    """Finalise pending comparisons for terminal tickets. Idempotent."""
    store = getattr(getattr(host, "engine", None), "store", None) or getattr(host, "store", None)
    if store is None:
        return []
    out: list[dict[str, Any]] = []
    for ticket_id in list(store.meta_get(INDEX, []) or []):
        row = store.meta_get(KEY + ticket_id)
        if not isinstance(row, dict) or row.get("comparison"):
            continue
        ticket = store.get(Ticket, ticket_id)
        if ticket is None or ticket.status not in (TicketStatus.DONE, TicketStatus.FAILED, TicketStatus.CANCELLED):
            continue
        comparison = build_comparison(store, ticket, row)
        row["comparison"] = comparison
        store.meta_set(KEY + ticket_id, row)
        EventBus(store).emit(
            "attempt.compared",
            f"essai 2 ({comparison['retry'].get('pattern')}) : {comparison['verdict']} — {comparison['why']}",
            ticket_id=ticket_id,
            data={"verdict": comparison["verdict"], "criteria_delta": comparison["criteria_delta"],
                  "baseline_pattern": (comparison.get("baseline") or {}).get("pattern"),
                  "retry_pattern": (comparison.get("retry") or {}).get("pattern")},
        )
        artifacts = getattr(host, "artifacts", None)
        if artifacts is not None:
            try:
                artifacts.put_json("attempts/comparison.json", comparison, ticket_id=ticket_id)
            except Exception:
                pass
        out.append(comparison)
    return out


def comparison(store: Any, ticket_id: str) -> dict[str, Any] | None:
    row = store.meta_get(KEY + ticket_id)
    return row.get("comparison") if isinstance(row, dict) else None


def transcript(store: Any, ticket_id: str, home: str | None = None) -> dict[str, Any]:
    """ORCH-009: durable, readable per-attempt record (no transient run output only)."""
    from . import explain

    explanation = explain.ticket_explanation(store, ticket_id, home)
    runs = {r.id: r for r in store.find(Run, ticket_id=ticket_id)}
    rows: list[dict[str, Any]] = []
    for step in explanation.get("steps") or []:
        for number, short in enumerate(step.get("attempts") or [], 1):
            run = runs.get(short.get("id"))
            if run is None:
                continue
            rows.append({
                "task_id": step["id"], "task_title": step.get("title", ""), "attempt": number,
                "run_id": run.id, "component_id": run.component_id, "status": short.get("status"),
                "started_at": short.get("started_at"), "ended_at": short.get("ended_at"),
                "duration_s": short.get("duration_s"),
                "prompt_tokens": short.get("prompt_tokens"), "output_tokens": short.get("output_tokens"),
                "error": short.get("error", ""), "log_tail": str(run.log_tail or "")[-4000:],
                "selection_reason": str(run.selection_reason or "")[:1000],
                "execution_kind": run.execution_kind, "artifact_ids": list(run.artifact_ids or []),
                "input_artifacts": list(getattr(run, "input_artifacts", None) or []),
            })
    return {
        "schema": "usine.attempts_transcript@1", "ticket_id": ticket_id,
        "task_count": len(explanation.get("steps") or []), "attempt_count": len(rows), "attempts": rows,
    }
