"""ORCH-005: a read-only, evidence-linked explanation of one ticket's orchestration."""

from __future__ import annotations

from typing import Any


def ticket_explanation(store: Any, ticket_id: str, home: str | None = None) -> dict[str, Any]:
    from . import agent_profiles, arbitration, improvements, meta, patterns
    from . import attempts as attempt_comparison
    from .contracts import Artifact, Run, Task, Ticket

    ticket = store.require(Ticket, ticket_id)
    tasks = sorted(store.find(Task, ticket_id=ticket_id), key=lambda t: (t.created_at, t.id))
    goal = meta.load_goal(store, ticket_id) or {}
    pattern_row = store.meta_get(f"pattern.ticket.{ticket_id}", {}) or {}
    pattern = patterns.pattern_of(store, ticket_id)
    agents: dict[str, dict[str, Any]] = {}
    steps: list[dict[str, Any]] = []
    artifacts_by_id = {a.id: a for a in store.find(Artifact, ticket_id=ticket_id)}
    arbitration_by_task = {t.id: arbitration.describe(t, tasks, ticket) for t in tasks}
    for task in tasks:
        params = task.params or {}
        agent_id = str(params.get("agent_id") or "")
        methods = params.get("agent_methods") or params.get("methods") or []
        if isinstance(methods, str):
            methods = [methods]
        if agent_id and agent_id not in agents:
            try:
                profile = agent_profiles.load_profile(home, agent_id) if home else {}
            except Exception:
                profile = {}
            identity = agent_profiles.agent_identity(profile, home=home) if profile else {"name": "", "role": ""}
            agents[agent_id] = {
                "agent_id": agent_id, "revision": profile.get("revision"), "status": profile.get("status"),
                "profession": (profile.get("profession") or {}).get("title", ""),
                "agent_name": identity["name"], "agent_role": identity["role"],
            }
        attempts = sorted(store.find(Run, task_id=task.id), key=lambda r: (str(r.started_at or ""), r.id))
        attempt_rows = []
        for r in attempts:
            seconds = (r.metrics or {}).get("duration_s")
            if seconds is None and r.started_at and r.ended_at:
                seconds = (r.ended_at - r.started_at).total_seconds()
            attempt_rows.append({
                "id": r.id, "status": getattr(r.status, "value", str(r.status)),
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "ended_at": r.ended_at.isoformat() if r.ended_at else None,
                "duration_s": round(float(seconds), 3) if seconds is not None else None,
                "prompt_tokens": int(float((r.metrics or {}).get("prompt_tokens") or 0)),
                "output_tokens": int(float((r.metrics or {}).get("output_tokens") or 0)),
                "error": str(getattr(r, "error", "") or "")[:500],
            })
        step_cost = {
            "attempts": len(attempt_rows),
            "duration_s": round(sum(float(x["duration_s"] or 0) for x in attempt_rows), 3),
            "prompt_tokens": sum(x["prompt_tokens"] for x in attempt_rows),
            "output_tokens": sum(x["output_tokens"] for x in attempt_rows),
        }
        decision = arbitration_by_task.get(task.id, {})
        steps.append({
            "id": task.id, "title": task.title, "capability": task.capability,
            "status": getattr(task.status, "value", str(task.status)), "created_by": task.created_by,
            "why": task.justification or task.status_reason or "étape planifiée par le Planner",
            "agent_id": agent_id, "methods": list(methods), "depends_on": list(task.depends_on or []),
            "criteria": list(task.criterion_ids or []), "wave": task.wave,
            "priority": task.priority, "origin_task_id": task.origin_task_id,
            "criticality": decision.get("criticality"), "deferable": decision.get("deferable"),
            "blocking_count": decision.get("blocking_count"), "resource_cost": decision.get("resource_cost"),
            "arbitration_why": decision.get("why", ""),
            "attempts": attempt_rows, "cost": step_cost,
        })
    criteria = goal.get("success_criteria") or []
    progress = meta.load_progress(store, ticket_id) or {}
    try:
        improvement_summary = improvements.summary(store, ticket_id)
    except Exception:
        improvement_summary = {"proposals": [], "versions": []}
    staffing_rows = [event for event in store.events(ticket_id=ticket_id, limit=20000)
                     if getattr(event, "type", "") == "staffing.decided"]
    staffing_summary = getattr(staffing_rows[-1], "data", None) if staffing_rows else None
    criteria_out = []
    for c in criteria:
        cid, bid = c.get("id"), c.get("blueprint_criterion_id")
        linked = [t for t in tasks if cid in (t.criterion_ids or []) or (bid and bid in (t.criterion_ids or []))]
        artifact_names = sorted({artifacts_by_id[a].name for t in linked for a in (t.artifact_ids or []) if a in artifacts_by_id})
        criteria_out.append({"id": cid, "text": c.get("text"), "required": c.get("required", True),
                             "status": c.get("status"), "evidence_ids": c.get("evidence_ids") or [],
                             "task_ids": [t.id for t in linked], "artifacts": artifact_names})
    return {
        "ticket_id": ticket_id, "title": ticket.title, "status": getattr(ticket.status, "value", str(ticket.status)),
        "pattern": {"id": pattern, "why": pattern_row.get("why") or "pattern par défaut", "graph": patterns.graph_summary(pattern)},
        "original_goal": goal.get("original_goal") or ticket.goal or ticket.title,
        "unknowns": list(ticket.unknowns or []), "acceptance": list(ticket.acceptance or []),
        "planning": {"plan_requests": sum(1 for t in tasks if t.capability == "plan.request"),
                     "replanned": sum(1 for t in tasks if t.capability == "plan.request") > 1},
        "criteria": criteria_out,
        "criteria_counts": (progress.get("counts") or {}),
        "agents": list(agents.values()), "steps": steps,
        "improvements": improvement_summary,
        "staffing": staffing_summary,
        "attempt_comparison": attempt_comparison.comparison(store, ticket_id),
    }
