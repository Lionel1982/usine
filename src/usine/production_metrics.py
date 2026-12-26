"""Read-only production metrics for the Usine dashboard and GitHub snapshots.

The report deliberately keeps facts apart: a finished ticket is not a delivered quality result,
criteria cannot be evaluated without a Progress Ledger, and token/GPU costs are only reported
when providers actually recorded them.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import meta, outcome, patterns, product, review
from .contracts import (
    Artifact,
    Decision,
    Project,
    Run,
    Task,
    Ticket,
    TicketStatus,
    now,
)

SCHEMA = "usine.production_metrics@1"
TERMINAL = {TicketStatus.DONE, TicketStatus.FAILED, TicketStatus.CANCELLED}
EXECUTED = {TicketStatus.DONE, TicketStatus.FAILED}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _duration_s(start: Any, end: Any) -> float | None:
    try:
        return max(0.0, (end - start).total_seconds())
    except (AttributeError, TypeError):
        return None


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    index = min(len(values) - 1, max(0, math.ceil(q * len(values)) - 1))
    return round(values[index], 2)


def _rate(part: int, total: int) -> float | None:
    return round(part / total, 4) if total else None


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f} %"


def _review_state(store: Any, ticket_id: str) -> dict[str, Any]:
    state = review.view(store, ticket_id) or {}
    verdicts = [v for v in state.get("verdicts") or [] if isinstance(v, dict) and v.get("status") == "succeeded"]
    last = max(verdicts, key=lambda v: int(v.get("round") or 0)) if verdicts else None
    return {
        "decision": last.get("decision") if last else None,
        "upheld_blocks": len(last.get("upheld") or []) if last else 0,
        "rejected_blocks": len(last.get("rejected") or []) if last else 0,
        "opinions": len(state.get("opinions") or []),
    }


def _ticket_row(
    ticket: Ticket, tasks: list[Task], runs: list[Run], decisions: list[Decision],
    artifacts: list[Artifact], store: Any, at: datetime,
) -> dict[str, Any]:
    progress = meta.load_progress(store, ticket.id)
    ledger = meta.load_goal(store, ticket.id)
    has_blueprint = any(a.name == product.BLUEPRINT_NAME for a in artifacts)
    criteria = progress.get("criteria") if isinstance(progress, dict) else None
    criteria_rows = [c for c in criteria or [] if isinstance(c, dict)]
    required = [c for c in criteria_rows if c.get("required", True)]
    satisfied = [c for c in required if c.get("status") == "satisfied"]
    satisfied_without_evidence = [c for c in satisfied if not c.get("evidence_ids")]
    task_ids = {t.id for t in tasks}
    artifact_ids = {a.id for a in artifacts}
    evidence_scope = (
        {ticket.id, ticket.request_id or ""}
        | task_ids | artifact_ids
        | {r.id for r in runs} | {d.id for d in decisions}
        | {str(c.get("id") or "") for c in criteria_rows}
        | {str(getattr(e, "id", "") or "") for e in store.events(ticket_id=ticket.id, limit=10000)}
    )
    evidence_scope.discard("")
    satisfied_with_unlinked_evidence = [
        c for c in satisfied
        if any(str(eid) not in evidence_scope for eid in (c.get("evidence_ids") or []))
    ]
    reviews = _review_state(store, ticket.id)
    criteria_met = bool(progress is not None and len(required) > 0 and len(satisfied) == len(required)
                        and progress.get("criteria_all_satisfied") and not satisfied_without_evidence
                        and not satisfied_with_unlinked_evidence)
    review_accepted = reviews["decision"] == "accepted" and reviews["upheld_blocks"] == 0
    verified_done = ticket.status == TicketStatus.DONE and criteria_met and review_accepted
    result = outcome.classify(
        ticket.status, deliverables=outcome.deliverable_facts(artifacts), criteria_evaluable=progress is not None,
        required_total=len(required), required_satisfied=len(satisfied), criteria_met=criteria_met,
        review_decision=reviews["decision"], upheld_blocks=reviews["upheld_blocks"],
        owner_accepted=outcome._owner(store, ticket.id),
    )
    missing_artifacts = sorted({aid for t in tasks for aid in (t.artifact_ids or []) if aid not in artifact_ids})
    orphan_artifacts = sorted({a.id for a in artifacts if a.task_id and a.task_id not in task_ids})
    warnings: list[str] = []
    if has_blueprint and ledger is not None and not ledger.get("blueprint_id"):
        warnings.append("goal_ledger_not_linked_to_blueprint")
    if ticket.status == TicketStatus.DONE and progress is None:
        warnings.append("done_without_progress_ledger")
    if criteria_rows and len(satisfied) < len(required):
        warnings.append("required_criteria_unsatisfied")
    if reviews["upheld_blocks"]:
        warnings.append("upheld_review_blocks")
    if satisfied_without_evidence:
        warnings.append("required_criteria_without_evidence")
    if satisfied_with_unlinked_evidence:
        warnings.append("required_criteria_evidence_unlinked")
    if ticket.status == TicketStatus.DONE and not artifacts:
        warnings.append("done_without_artifact")
    if missing_artifacts:
        warnings.append("task_artifact_reference_missing")
    if orphan_artifacts:
        warnings.append("artifact_task_reference_missing")
    task_statuses = Counter(getattr(t.status, "value", str(t.status)) for t in tasks)
    run_statuses = Counter(getattr(r.status, "value", str(r.status)) for r in runs)
    token_prompt = sum(float((r.metrics or {}).get("prompt_tokens") or 0) for r in runs)
    token_output = sum(float((r.metrics or {}).get("output_tokens") or 0) for r in runs)
    run_seconds = 0.0
    for run in runs:
        seconds = (run.metrics or {}).get("duration_s")
        if seconds is None:
            seconds = _duration_s(run.started_at, run.ended_at or at) or 0.0
        run_seconds += float(seconds or 0)
    finished = ticket.updated_at if ticket.status in TERMINAL else at
    duration = _duration_s(ticket.created_at, finished)
    return {
        "ticket_id": ticket.id, "title": ticket.title[:160], "project_id": ticket.project_id,
        "status": getattr(ticket.status, "value", str(ticket.status)),
        "created_at": _iso(ticket.created_at), "finished_at": _iso(ticket.updated_at) if ticket.status in TERMINAL else None,
        "duration_s": round(duration, 2) if duration is not None else None,
        "tasks_total": len(tasks), "tasks_by_status": dict(task_statuses),
        "runs_total": len(runs), "runs_by_status": dict(run_statuses),
        "prompt_tokens": int(token_prompt), "output_tokens": int(token_output),
        "tokens_total": int(token_prompt + token_output), "run_seconds": round(run_seconds, 2),
        "criteria_evaluable": progress is not None,
        "criteria_required_total": len(required), "criteria_required_satisfied": len(satisfied),
        "criteria_all_satisfied": bool(progress.get("criteria_all_satisfied")) if isinstance(progress, dict) else None,
        "review_decision": reviews["decision"], "upheld_blocks": reviews["upheld_blocks"],
        "verified_done": verified_done, "review_accepted": review_accepted,
        "parent_id": ticket.parent_id,
        "outcome": result["outcome"], "outcome_label": result["label"], "outcome_reason": result["reason"],
        "success": result["success"],
        "criteria_satisfied_without_evidence": len(satisfied_without_evidence),
        "criteria_satisfied_with_unlinked_evidence": len(satisfied_with_unlinked_evidence),
        "artifacts_total": len(artifacts), "missing_artifact_references": missing_artifacts,
        "orphan_artifacts": orphan_artifacts,
        "human_decisions": len(decisions),
        "human_decisions_open": sum(1 for d in decisions if getattr(d.status, "value", str(d.status)) == "open"),
        "blueprint_present": has_blueprint, "goal_ledger_present": ledger is not None,
        "goal_blueprint_id": ledger.get("blueprint_id") if ledger else None,
        "warnings": warnings,
    }


def _combine_split_outcomes(rows: list[dict[str, Any]]) -> None:
    """A split request (parent with sub-tickets) is judged by its children: its own `done` only means they finished."""
    by_id = {r["ticket_id"]: r for r in rows}
    kids: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r.get("parent_id") in by_id:
            kids[r["parent_id"]].append(r)

    def resolve(row: dict[str, Any], seen: frozenset[str]) -> dict[str, Any]:
        own = {"outcome": row["outcome"], "label": row["outcome_label"], "reason": row["outcome_reason"], "success": row["success"]}
        children = [resolve(k, seen | {row["ticket_id"]}) for k in kids.get(row["ticket_id"], []) if k["ticket_id"] not in seen]
        if not children:
            return own
        merged = outcome.combine(children, own)
        row.update({"outcome": merged["outcome"], "outcome_label": merged["label"],
                    "outcome_reason": merged["reason"], "success": merged["success"]})
        return merged

    for r in rows:
        if r["ticket_id"] in kids and not r.get("_resolved"):
            resolve(r, frozenset())


def collect(store: Any, *, at: datetime | None = None, since_days: int | None = None, home: str | Path | None = None) -> dict[str, Any]:
    """Aggregate existing ticket/task/run/ledger facts. Never writes to the database."""
    at = at or now()
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    cutoff = at - timedelta(days=since_days) if since_days else None
    tickets = [t for t in store.find(Ticket) if cutoff is None or t.created_at >= cutoff]
    ids = {t.id for t in tickets}
    tasks = [t for t in store.find(Task) if t.ticket_id in ids]
    runs = [r for r in store.find(Run) if r.ticket_id in ids]
    decisions = [d for d in store.find(Decision) if d.ticket_id in ids]
    artifacts = [a for a in store.find(Artifact) if a.ticket_id in ids]
    projects = {p.id: p.name for p in store.find(Project)}
    tasks_by = defaultdict(list)
    runs_by = defaultdict(list)
    decisions_by = defaultdict(list)
    artifacts_by = defaultdict(list)
    for task in tasks:
        tasks_by[task.ticket_id].append(task)
    for run in runs:
        runs_by[run.ticket_id].append(run)
    for decision in decisions:
        decisions_by[decision.ticket_id].append(decision)
    for artifact in artifacts:
        artifacts_by[artifact.ticket_id].append(artifact)

    rows = [_ticket_row(t, tasks_by[t.id], runs_by[t.id], decisions_by[t.id], artifacts_by[t.id], store, at) for t in tickets]
    _combine_split_outcomes(rows)
    memory_report = None
    if home:
        try:
            from . import memory
            reuse_uses = memory.reuse_events(home)
            reuse_ids = {str(e.get("ticket_id") or "") for e in reuse_uses} & ids
            groups = {}
            for key, selected in (("with_reuse", [r for r in rows if r["ticket_id"] in reuse_ids]),
                                  ("without_reuse", [r for r in rows if r["ticket_id"] not in reuse_ids])):
                done_count = sum(1 for r in selected if r["status"] == "done")
                durations = [r["duration_s"] for r in selected if r.get("duration_s") is not None]
                planning_values = []
                for row in selected:
                    planning_tasks = {x.id for x in tasks_by[row["ticket_id"]] if x.capability == "plan.request"}
                    if not planning_tasks:
                        continue
                    seconds = 0.0
                    measured = False
                    for run in runs_by[row["ticket_id"]]:
                        if run.task_id not in planning_tasks:
                            continue
                        value = (run.metrics or {}).get("duration_s")
                        if value in (None, ""):
                            value = _duration_s(run.started_at, run.ended_at or at)
                        if value is not None:
                            seconds += float(value)
                            measured = True
                    if measured:
                        planning_values.append(seconds)
                groups[key] = {
                    "tickets": len(selected), "done": done_count, "done_rate": _rate(done_count, len(selected)),
                    "median_duration_s": round(statistics.median(durations), 2) if durations else None,
                    "planning_tickets": len(planning_values),
                    "median_planning_s": round(statistics.median(planning_values), 2) if planning_values else None,
                }
            memory_report = {"experiences": len(memory.load(home)), "reuse_events": len(reuse_uses),
                             "reused_tickets": len(reuse_ids), "groups": groups,
                             "caveat": "observed association, not a causal effect; only reuses traced by the Planner are counted"}
        except Exception:
            memory_report = None
    by_status = Counter(r["status"] for r in rows)
    done = by_status.get("done", 0)
    verified_done = sum(1 for r in rows if r["verified_done"])
    done_not_verified = done - verified_done
    failed = by_status.get("failed", 0)
    cancelled = by_status.get("cancelled", 0)
    closed = done + failed + cancelled
    executed = done + failed
    durations = [r["duration_s"] for r in rows if r["status"] in ("done", "failed") and r["duration_s"] is not None]
    evaluable = [r for r in rows if r["criteria_evaluable"]]
    required_total = sum(r["criteria_required_total"] for r in evaluable)
    required_satisfied = sum(r["criteria_required_satisfied"] for r in evaluable)
    task_status = Counter()
    run_status = Counter()
    for row in rows:
        task_status.update(row["tasks_by_status"])
        run_status.update(row["runs_by_status"])
    capability = defaultdict(lambda: {"tasks": 0, "succeeded": 0, "failed": 0, "cancelled": 0})
    for task in tasks:
        entry = capability[task.capability]
        entry["tasks"] += 1
        state = getattr(task.status, "value", str(task.status))
        if state in ("succeeded", "failed", "cancelled"):
            entry[state] += 1
    components = defaultdict(lambda: {"runs": 0, "succeeded": 0, "failed": 0, "duration_s": 0.0})
    for run in runs:
        entry = components[run.component_id]
        entry["runs"] += 1
        state = getattr(run.status, "value", str(run.status))
        if state in ("succeeded", "failed"):
            entry[state] += 1
        seconds = (run.metrics or {}).get("duration_s")
        if seconds is None:
            seconds = _duration_s(run.started_at, run.ended_at or at) or 0.0
        entry["duration_s"] += float(seconds or 0)
    decision_status = Counter(getattr(d.status, "value", str(d.status)) for d in decisions)
    verdicts = Counter(r["review_decision"] for r in rows if r["review_decision"])
    data_warnings = Counter(w for r in rows for w in r["warnings"])
    by_project = []
    for pid in sorted({r["project_id"] or "sans-projet" for r in rows}):
        group = [r for r in rows if (r["project_id"] or "sans-projet") == pid]
        by_project.append({
            "project_id": None if pid == "sans-projet" else pid, "name": projects.get(pid, pid),
            "tickets": len(group), "done": sum(1 for r in group if r["status"] == "done"),
            "failed": sum(1 for r in group if r["status"] == "failed"),
            "cancelled": sum(1 for r in group if r["status"] == "cancelled"),
            "active": sum(1 for r in group if r["status"] not in ("done", "failed", "cancelled")),
        })
    by_project.sort(key=lambda x: (-x["tickets"], x["project_id"] or ""))
    days = defaultdict(lambda: Counter())
    for ticket in tickets:
        days[ticket.created_at.date().isoformat()]["created"] += 1
    for row in rows:
        if row["status"] in ("done", "failed", "cancelled"):
            day = (row["finished_at"] or "")[:10]
            if day:
                days[day][row["status"]] += 1
    by_day = [{"day": day, **dict(counts)} for day, counts in sorted(days.items())]
    runs_by_task = defaultdict(list)
    for run in runs:
        runs_by_task[run.task_id].append(run)
    skill_by = defaultdict(lambda: {"tasks": 0, "succeeded": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0, "run_seconds": 0.0})
    skill_groups = {
        "with_skills": {"tasks": 0, "succeeded": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0, "run_seconds": 0.0},
        "without_skills": {"tasks": 0, "succeeded": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0, "run_seconds": 0.0},
    }

    def _task_metrics(task: Any) -> tuple[int, int, float]:
        prompt = sum(float((r.metrics or {}).get("prompt_tokens") or 0) for r in runs_by_task.get(task.id, []))
        output = sum(float((r.metrics or {}).get("output_tokens") or 0) for r in runs_by_task.get(task.id, []))
        seconds = 0.0
        for run in runs_by_task.get(task.id, []):
            value = (run.metrics or {}).get("duration_s")
            if value is None:
                value = _duration_s(run.started_at, run.ended_at or at) or 0.0
            seconds += float(value or 0)
        return int(prompt), int(output), seconds

    for task in tasks:
        params = task.params if isinstance(task.params, dict) else {}
        skills = params.get("skills") if isinstance(params.get("skills"), list) else []
        group = "with_skills" if skills else "without_skills"
        skill_groups[group]["tasks"] += 1
        skill_groups[group]["succeeded"] += int(str(task.status) == "succeeded")
        skill_groups[group]["failed"] += int(str(task.status) == "failed")
        prompt, output, seconds = _task_metrics(task)
        skill_groups[group]["prompt_tokens"] += prompt
        skill_groups[group]["output_tokens"] += output
        skill_groups[group]["run_seconds"] += seconds
        for skill in skills:
            s = str(skill)
            entry = skill_by[s]
            entry["tasks"] += 1
            entry["succeeded"] += int(str(task.status) == "succeeded")
            entry["failed"] += int(str(task.status) == "failed")
            entry["prompt_tokens"] += prompt
            entry["output_tokens"] += output
            entry["run_seconds"] += seconds
    skill_report = {
        "tasks_with_skills": skill_groups["with_skills"]["tasks"],
        "tasks_without_skills": skill_groups["without_skills"]["tasks"],
        "groups": {k: {**dict(v), "success_rate": _rate(v["succeeded"], v["tasks"])} for k, v in skill_groups.items()},
        "by_skill": [{"skill": k, **v, "success_rate": _rate(v["succeeded"], v["tasks"])}
                     for k, v in sorted(skill_by.items(), key=lambda kv: (-kv[1]["tasks"], kv[0]))[:25]],
    }
    component_capability = defaultdict(lambda: {"runs": 0, "succeeded": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0})
    task_by_id = {t.id: t for t in tasks}
    for run in runs:
        task = task_by_id.get(run.task_id)
        if task is None:
            continue
        entry = component_capability[(str(task.capability), str(run.component_id or ""))]
        entry["runs"] += 1
        entry["succeeded"] += int(str(run.status) == "succeeded")
        entry["failed"] += int(str(run.status) == "failed")
        entry["prompt_tokens"] += int(float((run.metrics or {}).get("prompt_tokens") or 0))
        entry["output_tokens"] += int(float((run.metrics or {}).get("output_tokens") or 0))
    by_capability_component = [
        {"capability": k[0], "component": k[1], **v, "success_rate": _rate(v["succeeded"], v["runs"])}
        for k, v in sorted(component_capability.items(), key=lambda kv: (-kv[1]["runs"], kv[0]))[:40]
    ]
    model_capability = defaultdict(lambda: {"runs": 0, "succeeded": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0})
    for run in runs:
        task = task_by_id.get(run.task_id)
        model = str(getattr(run, "model", "") or "").strip()
        if task is None or not model:
            continue
        entry = model_capability[(str(task.capability), model)]
        entry["runs"] += 1
        entry["succeeded"] += int(str(run.status) == "succeeded")
        entry["failed"] += int(str(run.status) == "failed")
        entry["prompt_tokens"] += int(float((run.metrics or {}).get("prompt_tokens") or 0))
        entry["output_tokens"] += int(float((run.metrics or {}).get("output_tokens") or 0))
    model_performance = [
        {"capability": k[0], "model": k[1], **v, "success_rate": _rate(v["succeeded"], v["runs"])}
        for k, v in sorted(model_capability.items(), key=lambda kv: (-kv[1]["runs"], kv[0]))[:40]
    ]
    loaded_skill_stats = defaultdict(lambda: {"runs": 0, "succeeded": 0, "failed": 0, "prompt_tokens": 0, "output_tokens": 0})
    loaded_skill_runs = 0
    for run in runs:
        names = list(dict.fromkeys(str(n) for n in (getattr(run, "loaded_skills", None) or []) if str(n)))
        if not names:
            continue
        loaded_skill_runs += 1
        for name in names:
            entry = loaded_skill_stats[name]
            entry["runs"] += 1
            entry["succeeded"] += int(str(run.status) == "succeeded")
            entry["failed"] += int(str(run.status) == "failed")
            entry["prompt_tokens"] += int(float((run.metrics or {}).get("prompt_tokens") or 0))
            entry["output_tokens"] += int(float((run.metrics or {}).get("output_tokens") or 0))
    skill_report["runs_with_loaded_skills"] = loaded_skill_runs
    skill_report["loaded_by_skill"] = [
        {"skill": k, **v, "success_rate": _rate(v["succeeded"], v["runs"])}
        for k, v in sorted(loaded_skill_stats.items(), key=lambda kv: (-kv[1]["runs"], kv[0]))[:25]
    ]
    requirement_domains: dict[str, Counter[str]] = defaultdict(Counter)
    try:
        from . import meta as meta_ledger
        for ticket in tickets:
            progress = meta_ledger.load_progress(store, ticket.id) or {}
            for criterion in progress.get("criteria") or []:
                if not isinstance(criterion, dict) or not criterion.get("required", True):
                    continue
                domain = str(criterion.get("domain") or criterion.get("type") or criterion.get("kind") or "untyped")
                requirement_domains[domain]["total"] += 1
                if criterion.get("status") == "satisfied":
                    requirement_domains[domain]["satisfied"] += 1
    except Exception:
        requirement_domains = defaultdict(Counter)
    requirements_by_domain = [
        {"domain": k, **dict(v), "satisfied": int(v.get("satisfied", 0)), "rate": _rate(v.get("satisfied", 0), v["total"])}
        for k, v in sorted(requirement_domains.items(), key=lambda kv: (-kv[1]["total"], kv[0]))
    ]
    concurrent_events: list[tuple[str, int]] = []
    for ticket in tickets:
        start = _iso(ticket.created_at)
        end = _iso(ticket.updated_at) if ticket.status in TERMINAL else _iso(at)
        if start and end:
            concurrent_events += [(start, 1), (end, -1)]
    level = peak = 0
    for _, delta in sorted(concurrent_events, key=lambda x: (x[0], x[1])):
        level += delta
        peak = max(peak, level)
    improvement_status: Counter[str] = Counter()
    improvement_versions = 0
    improvement_tickets: set[str] = set()
    try:
        from . import improvements

        for ticket in tickets:
            items = improvements.load(store, ticket.id)
            versions = improvements.versions(store, ticket.id)
            if items or versions:
                improvement_tickets.add(ticket.id)
            for item in items:
                improvement_status[str(item.get("status") or "unknown")] += 1
            improvement_versions += len(versions)
    except Exception:
        pass
    plan_tasks = [t for t in tasks if t.capability == "plan.request"]
    plan_counts = Counter(t.ticket_id for t in plan_tasks)
    retried_tasks = [t for t in tasks if int(getattr(t, "attempts", 0) or 0) > 1]
    unknowns_total = sum(len(getattr(t, "unknowns", None) or []) for t in tickets)
    tickets_with_unknowns = sum(1 for t in tickets if getattr(t, "unknowns", None))
    process = {
        "unknowns_total": unknowns_total,
        "tickets_with_unknowns": tickets_with_unknowns,
        "plan_requests": len(plan_tasks),
        "tickets_replanned": sum(1 for n in plan_counts.values() if n > 1),
        "max_plan_requests_for_one_ticket": max(plan_counts.values(), default=0),
        "tasks_retried": len(retried_tasks),
        "max_task_attempts": max((int(getattr(t, "attempts", 0) or 0) for t in tasks), default=0),
    }
    signals: list[dict[str, Any]] = []
    if data_warnings.get("goal_ledger_not_linked_to_blueprint"):
        signals.append({"code": "goal_ledger_not_linked_to_blueprint", "severity": "high", "count": data_warnings["goal_ledger_not_linked_to_blueprint"],
                        "detail": "Goal Ledgers exist without a Blueprint link: conformance cannot be measured for these tickets."})
    if data_warnings.get("done_without_progress_ledger"):
        signals.append({"code": "done_without_progress_ledger", "severity": "high", "count": data_warnings["done_without_progress_ledger"],
                        "detail": "Tickets are done without a Progress Ledger: execution state does not prove conformance."})
    if data_warnings.get("required_criteria_unsatisfied"):
        signals.append({"code": "required_criteria_unsatisfied", "severity": "high", "count": data_warnings["required_criteria_unsatisfied"],
                        "detail": "Tickets have required criteria unsatisfied in the latest Progress Ledger."})
    if data_warnings.get("required_criteria_without_evidence"):
        signals.append({"code": "required_criteria_without_evidence", "severity": "high", "count": data_warnings["required_criteria_without_evidence"],
                        "detail": "Satisfied required criteria carry no evidence id: they cannot prove conformance."})
    if data_warnings.get("required_criteria_evidence_unlinked"):
        signals.append({"code": "required_criteria_evidence_unlinked", "severity": "high", "count": data_warnings["required_criteria_evidence_unlinked"],
                        "detail": "Satisfied required criteria cite missing or foreign evidence ids: they cannot prove conformance."})
    if data_warnings.get("upheld_review_blocks"):
        signals.append({"code": "upheld_review_blocks", "severity": "medium", "count": data_warnings["upheld_review_blocks"],
                        "detail": "The latest Judge verdict still upholds review blocks."})
    if done_not_verified:
        signals.append({"code": "done_without_verified_conformance", "severity": "high", "count": done_not_verified,
                        "detail": "Tickets are technically done but lack all required criteria satisfied and an accepted review without upheld blocks."})
    weak_caps = []
    for name, entry in capability.items():
        if entry["tasks"] >= 3:
            rate = entry["succeeded"] / entry["tasks"]
            if rate < 0.7:
                weak_caps.append({"capability": name, "rate": round(rate, 4), **entry})
    weak_caps.sort(key=lambda x: (x["rate"], -x["tasks"]))
    signals.extend({
        "code": "weak_capability", "severity": "medium", "count": x["tasks"] - x["succeeded"], **x,
        "detail": f"{x['succeeded']} succeeded, {x['failed']} failed, {x['tasks'] - x['succeeded'] - x['failed']} not completed on {x['tasks']} tasks.",
    } for x in weak_caps[:5])

    totals = {
        "tickets": len(rows), "by_status": dict(by_status), "closed": closed, "executed": executed,
        "done": done, "failed": failed, "cancelled": cancelled,
        "done_over_executed": _rate(done, executed), "done_over_closed": _rate(done, closed),
        "verified_done": verified_done, "done_not_verified": done_not_verified,
        "verified_done_rate": _rate(verified_done, done),
        # outcome: execution, deliverable, verification and success are counted apart (see outcome.py)
        "by_outcome": {k: sum(1 for r in rows if r["outcome"] == k) for k in outcome.OUTCOMES},
        "succeeded": sum(1 for r in rows if r["success"]),
        "failed_production": sum(1 for r in rows if r["outcome"] == outcome.FAILED),
        "success_rate_over_executed": _rate(sum(1 for r in rows if r["success"]), sum(
            1 for r in rows if r["outcome"] not in (outcome.IN_PROGRESS, outcome.CANCELLED))),
        "done_not_succeeded": sum(1 for r in rows if r["status"] == "done" and not r["success"]),
        "projects": len({r["project_id"] for r in rows if r["project_id"]}),
        "tickets_with_warnings": sum(1 for r in rows if r["warnings"]),
    }
    quality = {
        "progress_ledgers": sum(1 for r in rows if r["criteria_evaluable"]),
        "goal_ledgers": sum(1 for r in rows if r["goal_ledger_present"]),
        "blueprints": sum(1 for r in rows if r["blueprint_present"]),
        "criteria_required_total": required_total, "criteria_required_satisfied": required_satisfied,
        "criteria_satisfaction_rate": _rate(required_satisfied, required_total),
        "tickets_all_required_criteria_satisfied": sum(1 for r in evaluable if r["criteria_all_satisfied"]),
        "review_decisions": dict(verdicts),
        "tickets_with_upheld_blocks": sum(1 for r in rows if r["upheld_blocks"]),
    }
    work = {
        "tasks": len(tasks), "tasks_by_status": dict(task_status),
        "task_success_rate": _rate(task_status.get("succeeded", 0), len(tasks)),
        "task_decided_success_rate": _rate(task_status.get("succeeded", 0), task_status.get("succeeded", 0) + task_status.get("failed", 0)),
        "runs": len(runs), "runs_by_status": dict(run_status),
        "run_seconds": round(sum(r["run_seconds"] for r in rows), 2),
        "prompt_tokens": sum(r["prompt_tokens"] for r in rows), "output_tokens": sum(r["output_tokens"] for r in rows),
        "tokens_total": sum(r["tokens_total"] for r in rows),
        "human_decisions": len(decisions), "human_decisions_by_status": dict(decision_status),
    }
    time_ = {
        "executed_tickets_with_duration": len(durations),
        "median_duration_s": round(statistics.median(durations), 2) if durations else None,
        "p90_duration_s": _quantile(durations, 0.9),
    }
    return {
        "schema": SCHEMA, "generated_at": _iso(at), "window": {"since_days": since_days, "cutoff": _iso(cutoff) if cutoff else None},
        "totals": totals, "quality": quality, "work": work, "time": time_,
        "data_quality": {"warning_counts": dict(data_warnings), "tickets_with_warnings": [r["ticket_id"] for r in rows if r["warnings"]]},
        "signals": signals,
        "by_project": by_project, "by_day": by_day,
        "skills": skill_report,
        "memory": memory_report,
        "by_capability_component": by_capability_component,
        "requirements_by_domain": requirements_by_domain,
        "concurrency": {"max_overlapping_tickets": peak, "tickets": len(tickets)},
        "improvements": {"proposals_by_status": dict(improvement_status), "versions": improvement_versions,
                         "tickets": len(improvement_tickets)},
        "patterns": {"declared": patterns.comparison(), "observed": patterns.observed_performance(store)},
        "process": process,
        "by_capability": [{"capability": k, **v, "success_rate": _rate(v["succeeded"], v["tasks"]), "decided_success_rate": _rate(v["succeeded"], v["succeeded"] + v["failed"])} for k, v in sorted(capability.items(), key=lambda kv: (-kv[1]["tasks"], kv[0]))[:25]],
        "by_component": [{"component": k, **v, "success_rate": _rate(v["succeeded"], v["runs"]), "decided_success_rate": _rate(v["succeeded"], v["succeeded"] + v["failed"])} for k, v in sorted(components.items(), key=lambda kv: (-kv[1]["runs"], kv[0]))[:25]],
        "model_performance": model_performance,
        "tickets": sorted(rows, key=lambda r: r["created_at"] or "", reverse=True),
    }


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join("" if x is None else str(x).replace("|", "\\|").replace("\n", " ") for x in row) + " |")
    return "\n".join(lines)


def render_markdown(report: dict[str, Any]) -> str:
    t, q, w, tm = report["totals"], report["quality"], report["work"], report["time"]
    lines = [
        "# Usine — production metrics", "",
        f"_Generated {report['generated_at']} — schema `{report['schema']}`._", "",
        "## How to read this", "",
        "- **done** is a technical execution state. It does not mean the product conforms to the request or is good quality.",
        "- **outcome** separates execution finished, deliverable produced, deliverable verified, production succeeded and production failed (see `outcome.py`). Only *succeeded* is a success.",
        "- **criteria satisfaction** is reported only where a Progress Ledger exists; absent ledgers are counted as not evaluable.",
        "- Tokens, run seconds and human decisions are shown only when the underlying runs/records contain them. No monetary cost is inferred.",
        "", "## Snapshot", "",
        _table(["Measure", "Value"], [
            ["Tickets", t["tickets"]], ["Done", t["done"]], ["Failed", t["failed"]], ["Cancelled", t["cancelled"]],
            ["Production succeeded (verified deliverable, criteria proven, review accepted)", t["succeeded"]],
            ["Production failed (failed, empty deliverable, refused review, off brief)", t["failed_production"]],
            ["Deliverable verified, brief not demonstrated", t["by_outcome"]["verified"]],
            ["Deliverable produced, not verified", t["by_outcome"]["produced"]],
            ["Execution finished, no deliverable", t["by_outcome"]["executed"]],
            ["Done but not a success", t["done_not_succeeded"]],
            ["Success / finished tickets", _pct(t["success_rate_over_executed"])],
            ["Done with verified conformance", t["verified_done"]],
            ["Done without verified conformance", t["done_not_verified"]],
            ["Done / (done + failed)", _pct(t["done_over_executed"])],
            ["Done / all closed tickets", _pct(t["done_over_closed"])],
            ["Projects with at least one ticket", t["projects"]],
            ["Tickets with at least one warning", t["tickets_with_warnings"]],
        ]),
        "", "## Delivery and quality", "",
        _table(["Measure", "Value"], [
            ["Blueprint artefacts", q["blueprints"]], ["Goal Ledgers", q["goal_ledgers"]],
            ["Progress Ledgers (evaluable)", q["progress_ledgers"]],
            ["Required criteria satisfied", f"{q['criteria_required_satisfied']} / {q['criteria_required_total']}"],
            ["Required-criteria satisfaction", _pct(q["criteria_satisfaction_rate"])],
            ["Tickets with all required criteria satisfied", q["tickets_all_required_criteria_satisfied"]],
            ["Tickets with upheld review blocks", q["tickets_with_upheld_blocks"]],
            ["Last review decisions", ", ".join(f"{k}: {v}" for k, v in sorted(q["review_decisions"].items())) or "n/a"],
        ]),
        "", "## Work and consumption", "",
        _table(["Measure", "Value"], [
            ["Tasks", w["tasks"]],
            ["Tasks succeeded / failed / all", f"{w['tasks_by_status'].get('succeeded', 0)} / {w['tasks_by_status'].get('failed', 0)} / {w['tasks']}"],
            ["Task success over all tasks", _pct(w["task_success_rate"])],
            ["Run seconds reported or derived", w["run_seconds"]], ["Runs", w["runs"]],
            ["Prompt tokens", w["prompt_tokens"]], ["Output tokens", w["output_tokens"]], ["Total tokens", w["tokens_total"]],
            ["Human decisions", w["human_decisions"]],
            ["Median duration, executed tickets (s)", tm["median_duration_s"]],
            ["P90 duration, executed tickets (s)", tm["p90_duration_s"]],
        ]),
    ]
    if report.get("requirements_by_domain"):
        lines += ["", "## Requirements by domain", "", _table(
            ["Domain", "Required", "Satisfied", "Rate"],
            [[r["domain"], r["total"], r.get("satisfied", 0), _pct(r.get("rate"))] for r in report["requirements_by_domain"]],
        )]
    concurrency = report.get("concurrency") or {}
    if concurrency.get("max_overlapping_tickets"):
        lines += ["", f"Observed ticket overlap peak: **{concurrency['max_overlapping_tickets']}** active/live tickets at once (materialised production windows, not a scheduling proof)."]
    imp = report.get("improvements") or {}
    if imp.get("proposals_by_status") or imp.get("versions"):
        statuses = ", ".join(f"{k}: {v}" for k, v in sorted((imp.get("proposals_by_status") or {}).items()))
        lines += ["", "## Improvement proposals (observed)", "",
                  f"Tickets with improvement proposals: **{imp.get('tickets', 0)}**; proposals: {statuses or 'none'}; versions: **{imp.get('versions', 0)}**."]
    pat = report.get("patterns") or {}
    declared = (pat.get("declared") or {})
    if declared:
        lines += ["", "## Patterns", "",
                  _table(["Pattern", "Nodes", "Edges", "Summary"],
                         [[p.get("pattern"), p.get("nodes"), p.get("edges"), p.get("summary")] for p in declared.get("patterns", [])]),
                  "", str(declared.get("note") or "")]
        observed = pat.get("observed") or []
        if observed:
            lines += ["", "### Observed per recorded pattern", "",
                      _table(["Pattern", "Tickets", "Done", "Done rate"],
                             [[o.get("pattern"), o.get("tickets"), o.get("done"), _pct(o.get("done_rate"))] for o in observed])]
    pr = report.get("process") or {}
    if pr:
        lines += ["", "## Process signals", "", _table(
            ["Signal", "Value"],
            [["Unknowns declared", pr.get("unknowns_total", 0)],
             ["Tickets with declared unknowns", pr.get("tickets_with_unknowns", 0)],
             ["Plan requests", pr.get("plan_requests", 0)],
             ["Tickets replanned", pr.get("tickets_replanned", 0)],
             ["Max plan requests for one ticket", pr.get("max_plan_requests_for_one_ticket", 0)],
             ["Tasks retried", pr.get("tasks_retried", 0)],
             ["Max task attempts", pr.get("max_task_attempts", 0)]],
        )]
    if report["signals"]:
        lines += ["", "## Signals to improve", ""]
        for signal in report["signals"]:
            title = {
                "goal_ledger_not_linked_to_blueprint": "Goal Ledgers not linked to their Blueprint",
                "done_without_progress_ledger": "Done tickets without a Progress Ledger",
                "done_without_verified_conformance": "Done tickets without verified conformance",
                "required_criteria_unsatisfied": "Required criteria still unsatisfied",
                "required_criteria_without_evidence": "Required criteria without evidence",
                "required_criteria_evidence_unlinked": "Required criteria with unlinked evidence",
                "upheld_review_blocks": "Reviews still uphold blocks",
                "weak_capability": f"Weak capability: {signal.get('capability')}",
            }.get(signal["code"], signal["code"])
            detail = signal.get("detail") or f"{signal.get('succeeded', 0)} succeeded, {signal.get('failed', 0)} failed on {signal.get('tasks', 0)} tasks"
            lines.append(f"- **{title}** ({signal.get('count', signal.get('failed', 0))}): {detail}")
    lines += ["", "## By project", "", _table(
        ["Project", "Tickets", "Done", "Failed", "Cancelled", "Active"],
        [[p["name"], p["tickets"], p["done"], p["failed"], p["cancelled"], p["active"]] for p in report["by_project"]],
    )]
    if report["by_capability"]:
        lines += ["", "## Most used capabilities", "", _table(
            ["Capability", "Tasks", "Succeeded", "Failed", "Success / all tasks"],
            [[c["capability"], c["tasks"], c["succeeded"], c["failed"], _pct(c.get("success_rate"))] for c in report["by_capability"][:15]],
        )]
    if report["by_component"]:
        lines += ["", "## Components", "", _table(
            ["Component", "Runs", "Succeeded", "Failed", "Other (interrupted/running)", "Run seconds"],
            [[c["component"], c["runs"], c["succeeded"], c["failed"], c["runs"] - c["succeeded"] - c["failed"], round(c["duration_s"], 1)] for c in report["by_component"][:15]],
        )]
    if report.get("model_performance"):
        lines += ["", "## Observed model results by capability", "",
                  "Only runs with a recorded model name are counted; these are observations, not a causal ranking.", "",
                  _table(["Capability", "Model", "Runs", "Succeeded", "Failed", "Success rate", "Prompt tokens", "Output tokens"],
                         [[m["capability"], m["model"], m["runs"], m["succeeded"], m["failed"], _pct(m.get("success_rate")),
                           m["prompt_tokens"], m["output_tokens"]] for m in report["model_performance"][:15]])]
    if report.get("by_capability_component"):
        lines += ["", "## Observed component results by capability", "", _table(
            ["Capability", "Component", "Runs", "Succeeded", "Failed", "Success rate", "Prompt tokens", "Output tokens"],
            [[c["capability"], c["component"], c["runs"], c["succeeded"], c["failed"], _pct(c.get("success_rate")), c["prompt_tokens"], c["output_tokens"]]
             for c in report["by_capability_component"][:15]],
        )]
    sk = report.get("skills") or {}
    if sk.get("by_skill") or sk.get("tasks_with_skills"):
        lines += ["", "## Skill usage (observed)", "",
                  "Only tasks whose plan/params explicitly recorded a `skills` list are grouped here. Success is technical task status; these are observed associations, not a causal gain claim.",
                  "", _table(["Group", "Tasks", "Succeeded", "Failed", "Success rate"],
                             [["With declared skill(s)", sk["groups"]["with_skills"]["tasks"], sk["groups"]["with_skills"]["succeeded"], sk["groups"]["with_skills"]["failed"], _pct(sk["groups"]["with_skills"].get("success_rate"))],
                              ["Without declared skill", sk["groups"]["without_skills"]["tasks"], sk["groups"]["without_skills"]["succeeded"], sk["groups"]["without_skills"]["failed"], _pct(sk["groups"]["without_skills"].get("success_rate"))]])]
        lines += ["", _table(["Skill", "Tasks", "Succeeded", "Failed", "Success rate", "Prompt tokens", "Output tokens"],
                             [[s["skill"], s["tasks"], s["succeeded"], s["failed"], _pct(s.get("success_rate")), s["prompt_tokens"], s["output_tokens"]] for s in sk.get("by_skill", [])[:12]])]
    if sk.get("loaded_by_skill"):
        lines += ["", "## Skills actually loaded on demand (observed runs)", "",
                  "Only runs whose prompt builder recorded the approved skills it injected are counted here; declared skills are shown above separately.", "",
                  _table(["Skill", "Runs", "Succeeded", "Failed", "Success rate", "Prompt tokens", "Output tokens"],
                         [[s["skill"], s["runs"], s["succeeded"], s["failed"], _pct(s.get("success_rate")), s["prompt_tokens"], s["output_tokens"]] for s in sk["loaded_by_skill"][:12]])]
    if not sk.get("by_skill") and not sk.get("tasks_with_skills") and not sk.get("loaded_by_skill"):
        lines += ["", "## Skill usage", "",
                  "**No SKILL.md document was recorded as loaded.** The planner has not selected any skill document for a task (`params.skills` and `loaded_skills` are empty), so this report cannot say which skill documents shaped a run. This is not zero use of capabilities: the skills registry keeps per-capability execution counters (Skills page), and the per-capability tables above come from the runs themselves."]
    mem = report.get("memory")
    if mem:
        lines += ["", "## Memory usage (observed)", "",
                  f"{mem['experiences']} experience(s) stored; {mem['reuse_events']} traced reuse offer(s) on {mem['reused_tickets']} ticket(s). These are observed associations, not a causal gain claim.",
  "", _table(["Group", "Tickets", "Done", "Done rate", "Median duration (s)", "Planning measured", "Median planning (s)"],
  [[key, g["tickets"], g["done"], _pct(g["done_rate"]), g["median_duration_s"], g.get("planning_tickets", 0), g.get("median_planning_s")] for key, g in mem["groups"].items()])]
    attention = [r for r in report["tickets"] if r["warnings"]][:20]
    if attention:
        lines += ["", "## Tickets needing attention", "", _table(
            ["Ticket", "Status", "Title", "Warnings"],
            [[r["ticket_id"], r["status"], r["title"], ", ".join(r["warnings"])] for r in attention],
        )]
    lines += ["", "---", "_Generated by `usine metrics`; read-only report from the Usine database._", ""]
    return "\n".join(lines)


def export(store: Any, out_dir: str | Path, *, at: datetime | None = None, since_days: int | None = None, home: str | Path | None = None) -> dict[str, str]:
    """Write JSON, Markdown and a daily immutable-looking snapshot to the output directory."""
    report = collect(store, at=at, since_days=since_days, home=home)
    out = Path(out_dir)
    (out / "snapshots").mkdir(parents=True, exist_ok=True)
    latest_json = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    (out / "latest.json").write_text(latest_json, encoding="utf-8")
    (out / "latest.md").write_text(render_markdown(report), encoding="utf-8")
    day = (report["generated_at"] or "unknown")[:10]
    snap = out / "snapshots" / f"{day}.json"
    snap.write_text(latest_json, encoding="utf-8")
    return {"json": str(out / "latest.json"), "markdown": str(out / "latest.md"), "snapshot": str(snap)}
