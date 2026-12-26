"""Improvement proposals — separate from the candidate deliverable until the Judge arbitrates.

A proposal records an observed gap, its justification, a proposed task, a business criticality and a lifecycle:
proposed -> accepted|rejected -> scheduled -> verified (+ deferred / obsolete / impossible).

The meta-planner may propose at *any* time (including after packaging): proposing writes only this registry and
emits ``improvement.proposed``; it never creates a production task or touches the candidate's artifacts.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from .contracts import Task, TaskStatus, new_id
from .events import EventBus

CRITICALITIES = ("bloquante", "haute", "normale", "faible")
_ALIASES = {"blocking": "bloquante", "high": "haute", "normal": "normale", "medium": "normale", "low": "faible"}
_STATES = ("proposed", "accepted", "rejected", "scheduled", "verified", "deferred", "obsolete", "superseded", "impossible")


def _key(tid: str) -> str:
    return f"improvements.ticket.{tid}"


def _h(value: Any, n: int = 10) -> str:
    raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:n]


def normalize_criticality(value: Any, *, required: bool = False) -> str:
    """Business criticality, never a numeric task priority."""
    text = str(value or "").strip().lower()
    text = _ALIASES.get(text, text)
    if text in CRITICALITIES:
        return "bloquante" if required else text
    return "bloquante" if required else "normale"


def load(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    rows = store.meta_get(_key(ticket_id), [])
    return rows if isinstance(rows, list) else []


def _save(store: Any, ticket_id: str, items: list[dict[str, Any]]) -> None:
    store.meta_set(_key(ticket_id), items)


def find(store: Any, ticket_id: str, proposal_id: str) -> dict[str, Any] | None:
    return next((p for p in load(store, ticket_id) if p.get("id") == proposal_id), None)


def pending(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    return [p for p in load(store, ticket_id) if p.get("status") == "proposed"]


def active_gap_keys(store: Any, ticket_id: str) -> set[str]:
    """Gaps already represented by an unfinalised proposal (do not propose them again)."""
    return {str(p.get("gap_key")) for p in load(store, ticket_id)
            if p.get("status") in ("proposed", "accepted", "scheduled", "deferred") and p.get("gap_key")}


def prior_gap_count(store: Any, ticket_id: str, gap_key: str) -> int:
    return sum(1 for p in load(store, ticket_id) if p.get("gap_key") == gap_key)


def propose(store: Any, ticket_id: str, *, gap_key: str, title: str, objective: str, justification: str,
            task: Task | dict[str, Any], criticality: Any = None, required: bool = False, kind: str = "",
            expected_value: str = "", expected_evidence: list[str] | None = None, success_condition: str = "",
            success_check: dict[str, Any] | None = None, criterion_id: str | None = None,
            evidence_ids: list[Any] | None = None, affected: list[str] | None = None,
            created_by: str = "meta-planner") -> dict[str, Any]:
    """Record a proposal only. Idempotent while an equivalent proposal is still active."""
    items = load(store, ticket_id)
    for old in items:
        if old.get("gap_key") == gap_key and old.get("status") in ("proposed", "accepted", "scheduled", "deferred"):
            return old
    count = sum(1 for p in items if p.get("gap_key") == gap_key)
    pid = "imp_" + _h(f"{ticket_id}|{gap_key}|{count}")
    spec = task.model_dump(mode="json") if isinstance(task, Task) else dict(task)
    # Serialise datetimes only; the spec is deliberately kept as data until the proposal is scheduled.
    spec = json.loads(json.dumps(spec, ensure_ascii=False, default=str))
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    record = {
        "id": pid, "ticket_id": ticket_id, "title": title[:200], "objective": objective[:4000],
        "gap_key": gap_key, "kind": kind, "justification": justification[:2000],
        "criticality": normalize_criticality(criticality, required=bool(required)), "required": bool(required),
        "criterion_id": criterion_id, "evidence_ids": [str(x) for x in (evidence_ids or [])],
        "affected": list(affected or [])[:100], "expected_value": expected_value[:2000],
        "expected_evidence": list(expected_evidence or [])[:50], "success_condition": success_condition[:2000],
        "success_check": dict(success_check or {}), "task": spec, "created_by": created_by,
        "status": "proposed", "decision": "", "decision_reason": "", "decided_at": "",
        "created_at": now, "updated_at": now, "target_version": None, "task_ids": [], "scheduled_at": "",
    }
    items.append(record)
    _save(store, ticket_id, items)
    EventBus(store).emit("improvement.proposed", f"Proposition d'amélioration : {record['title']}", ticket_id=ticket_id,
                         data={"proposal_id": pid, "gap_key": gap_key, "criticality": record["criticality"],
                               "required": record["required"], "justification": record["justification"][:500],
                               "status": "proposed"})
    return record


def arbitrate(store: Any, ticket_id: str, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the Judge's decisions to pending proposals only. Unknown/duplicate ids are ignored."""
    items = load(store, ticket_id)
    by_id = {p["id"]: p for p in items}
    changed = []
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    for d in decisions:
        p = by_id.get(str(d.get("id") or d.get("proposal_id") or ""))
        if p is None or p.get("status") != "proposed":
            continue
        accepted = d.get("accepted")
        if accepted is None:
            accepted = str(d.get("decision") or "").lower() in ("accepted", "acceptee", "acceptée", "accepted ")
        p["decision"] = "accepted" if accepted else "rejected"
        p["status"] = "accepted" if accepted else "rejected"
        p["decision_reason"] = str(d.get("reason") or d.get("justification") or "")[:2000]
        p["decided_at"] = p["updated_at"] = now
        if accepted and d.get("criticality"):
            p["criticality"] = normalize_criticality(d.get("criticality"), required=bool(p.get("required")))
        changed.append(p)
        EventBus(store).emit("improvement.arbitrated", f"Proposition {p['decision']} : {p['title']}", ticket_id=ticket_id,
                             data={"proposal_id": p["id"], "decision": p["decision"], "criticality": p["criticality"],
                                   "reason": p["decision_reason"][:500]})
    if changed:
        _save(store, ticket_id, items)
    return changed


def defer(store: Any, ticket_id: str, proposal_ids: list[str], reason: str = "") -> list[dict[str, Any]]:
    """An accepted non-urgent proposal waits for a later production cycle; it does not block this delivery."""
    items = load(store, ticket_id)
    out = []
    for p in items:
        if p.get("id") in proposal_ids and p.get("status") == "accepted":
            p["status"] = "deferred"
            p["decision_reason"] = (p.get("decision_reason") + (" — " if p.get("decision_reason") else "") + (reason or "différée sans bloquer la livraison actuelle"))[:2000]
            p["updated_at"] = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
            out.append(p)
            EventBus(store).emit("improvement.deferred", f"Proposition différée : {p['title']}", ticket_id=ticket_id,
                                 data={"proposal_id": p["id"], "reason": p["decision_reason"][:500]})
    if out:
        _save(store, ticket_id, items)
    return out


def mark(store: Any, ticket_id: str, proposal_ids: list[str], status: str, **extra: Any) -> list[dict[str, Any]]:
    if status not in _STATES:
        raise ValueError(f"unknown improvement status {status!r}")
    items = load(store, ticket_id)
    out = []
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    for p in items:
        if p.get("id") in proposal_ids:
            p["status"] = status
            p["updated_at"] = now
            p.update(extra)
            out.append(p)
    if out:
        _save(store, ticket_id, items)
    return out


MAX_IMPROVEMENT_ROUNDS = 3  # delivery versions made from accepted improvements, per ticket (version 1 is the original plan)
_DEAD_TASKS = {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.BLOCKED}


def rounds_exhausted(store: Any, ticket_id: str) -> bool:
    return len(versions(store, ticket_id)) - 1 >= MAX_IMPROVEMENT_ROUNDS


def reconcile_scheduled(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    """24/12 (ticket): a proposal must never stay "scheduled" with no task able to run. Those whose tasks
    were all cancelled, failed or blocked (or no longer exist) become "impossible", with the reason and an event."""
    items = load(store, ticket_id)
    scheduled = [p for p in items if p.get("status") == "scheduled"]
    if not scheduled:
        return []
    tasks = {t.id: t for t in store.find(Task, ticket_id=ticket_id)}
    dead = []
    for p in scheduled:
        linked = [tasks.get(i) for i in p.get("task_ids") or []]
        if not linked or all(t is None or t.status in _DEAD_TASKS for t in linked):
            dead.append(p["id"])
    if not dead:
        return []
    out = mark(store, ticket_id, dead, "impossible", impossible_reason="aucune tâche exécutable (annulées, échouées ou absentes)")
    for p in out:
        EventBus(store).emit("improvement.orphaned", f"Amélioration sans tâche exécutable : {p['title']}", ticket_id=ticket_id,
                             data={"proposal_id": p["id"], "task_ids": p.get("task_ids") or []})
    return out


def unexecuted_note(store: Any, ticket_id: str) -> str:
    """"améliorations non exécutées : <short list>" for the failure reason, or ''."""
    titles = [str(p.get("title") or p["id"])[:60] for p in load(store, ticket_id)
              if p.get("status") == "impossible" and p.get("impossible_reason")]
    if not titles:
        return ""
    return "améliorations non exécutées : " + " ; ".join(titles[:3]) + (f" (+{len(titles) - 3})" if len(titles) > 3 else "")


def schedule_accepted(store: Any, ticket_id: str, *, after_task_id: str, round_: int = 1) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Turn accepted blocking/high proposals into ONE coherent next version.

    Reuses all unaffected tasks/artifacts: only the proposed production task(s), a fresh package and a fresh review
    are added. Normal/low accepted proposals stay deferred and never delay the current delivery.
    """
    items = load(store, ticket_id)
    urgent = [p for p in items if p.get("status") == "accepted" and p.get("criticality") in ("bloquante", "haute")]
    if not urgent:
        return [], None
    ensure_current(store, ticket_id)
    existing = list(store.find(Task, ticket_id=ticket_id))
    base_wave = max([int(t.wave or 0) for t in existing] or [0]) + 1
    version = next_version(store, ticket_id)
    improvement_tasks: list[dict[str, Any]] = []
    package_id = new_id("tsk")
    redundant: dict[str, str] = {}  # proposal id -> package task that covers it
    for p in urgent:
        spec = dict(p.get("task") or {})
        if spec.get("capability") == "deliver.package":
            # a proposal whose only task is a package is covered by the new version's package: no duplicate, no orphan
            redundant[p["id"]] = package_id
            continue
        spec["ticket_id"] = ticket_id
        spec["id"] = spec.get("id") or new_id("tsk")
        spec["title"] = spec.get("title") or p["title"]
        spec["capability"] = spec.get("capability") or "builtin.plan.research"
        spec["created_by"] = "meta-planner"
        spec["justification"] = f"Proposition {p['id']} acceptée par le Juge ({p['criticality']}) : {p.get('decision_reason') or p.get('justification') or ''}"[:4000]
        spec["depends_on"] = list(dict.fromkeys([*(spec.get("depends_on") or []), after_task_id]))
        spec["wave"] = base_wave
        spec["priority"] = 0
        spec.setdefault("params", {})["criticality"] = "obligatoire" if p["criticality"] == "bloquante" else "importante"
        spec["params"].setdefault("deferable", p["criticality"] != "bloquante")
        spec["params"].setdefault("criticality_why", f"amélioration acceptée par le Juge ({p['criticality']}) : {p.get('title', '')}")
        spec["proposal_id"] = p["id"]
        spec["delivery_version"] = version
        improvement_tasks.append(spec)
    package = {
        "id": package_id, "ticket_id": ticket_id, "title": f"Rassembler le livrable — version {version}",
        "capability": "deliver.package", "depends_on": [t["id"] for t in improvement_tasks] or [after_task_id], "priority": 1,
        "wave": base_wave, "created_by": "meta-planner",
        "delivery_version": version,
        "justification": f"Nouveau packaging après intégration des améliorations de la version {version}",
        "params": {"include": ["app", "result"], "improvement_version": version},
    }
    review_id = new_id("tsk")
    review = {
        "id": review_id, "ticket_id": ticket_id, "title": f"Juge — version {version}",
        "capability": "review.panel", "depends_on": [package_id], "priority": 1, "wave": base_wave,
        "created_by": "meta-planner",
        "delivery_version": version,
        "justification": f"Revue du livrable cohérent de la version {version}",
        "params": {"round": round_ + 1, "version": version},
    }
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    ids = [p["id"] for p in urgent]
    for p in items:
        if p["id"] in ids:
            p["status"] = "scheduled"
            p["target_version"] = version
            p["scheduled_at"] = p["updated_at"] = now
            p["task_ids"] = [spec["id"] for spec in improvement_tasks if spec.get("proposal_id") == p["id"]] or (
                [redundant[p["id"]]] if p["id"] in redundant else [])
    _save(store, ticket_id, items)
    row = record_version(store, ticket_id, status="scheduled", proposals=ids, package_task_id=package_id,
                         review_task_id=review_id, reason="améliorations acceptées : bloquante / haute")
    for p in urgent:
        EventBus(store).emit("improvement.scheduled", f"Proposition programmée en version {version} : {p['title']}",
                             ticket_id=ticket_id, data={"proposal_id": p["id"], "version": version,
                                                       "task_ids": p.get("task_ids") or []})
    return [*improvement_tasks, package, review], row


def verify_scheduled(store: Any, ticket_id: str, *, review_task_id: str = "", version: int | None = None) -> list[dict[str, Any]]:
    """A version was accepted on real evidence: its scheduled improvements become verified (not before)."""
    items = load(store, ticket_id)
    out = []
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    for p in items:
        if p.get("status") == "scheduled" and (version is None or int(p.get("target_version") or 0) == version):
            p["status"] = "verified"
            p["verified_at"] = p["updated_at"] = now
            out.append(p)
            EventBus(store).emit("improvement.verified", f"Amélioration vérifiée sur le livrable : {p['title']}",
                                 ticket_id=ticket_id, data={"proposal_id": p["id"], "version": p.get("target_version"),
                                                           "review_task_id": review_task_id})
    if out:
        _save(store, ticket_id, items)
    return out


# ---------------------------------------------------------------- deliverable versions (lightweight, reuse artifacts)

def versions(store: Any, ticket_id: str) -> list[dict[str, Any]]:
    rows = store.meta_get(f"delivery.versions.{ticket_id}", [])
    return rows if isinstance(rows, list) else []


def _save_versions(store: Any, ticket_id: str, rows: list[dict[str, Any]]) -> None:
    store.meta_set(f"delivery.versions.{ticket_id}", rows)


def next_version(store: Any, ticket_id: str) -> int:
    rows = versions(store, ticket_id)
    return max([int(v.get("version") or 0) for v in rows] or [1]) + 1


def ensure_current(store: Any, ticket_id: str, *, review_task_id: str = "", package_artifact: str = "") -> dict[str, Any]:
    """V1 is the candidate produced by the original plan; record it once, never overwrite its evidence."""
    rows = versions(store, ticket_id)
    if rows:
        return rows[-1]
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    row = {"version": 1, "status": "candidate", "proposals": [], "review_task_id": review_task_id,
           "package_artifact": package_artifact, "created_at": now, "updated_at": now, "parent_version": None}
    _save_versions(store, ticket_id, [row])
    return row


def record_version(store: Any, ticket_id: str, *, status: str, proposals: list[str], package_task_id: str = "",
                   review_task_id: str = "", reason: str = "") -> dict[str, Any]:
    rows = versions(store, ticket_id)
    ver = next_version(store, ticket_id)
    now = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    row = {"version": ver, "status": status, "proposals": proposals, "package_task_id": package_task_id,
           "review_task_id": review_task_id, "created_at": now, "updated_at": now, "parent_version": rows[-1]["version"] if rows else 1,
           "reason": reason}
    rows.append(row)
    _save_versions(store, ticket_id, rows)
    EventBus(store).emit("delivery.version.created", f"Version {ver} du livrable : {status}", ticket_id=ticket_id,
                         data={"version": ver, "status": status, "proposals": proposals, "reason": reason})
    return row


def set_version_status(store: Any, ticket_id: str, version: int, status: str, **extra: Any) -> dict[str, Any] | None:
    rows = versions(store, ticket_id)
    row = next((v for v in rows if int(v.get("version") or 0) == version), None)
    if row is None:
        return None
    row["status"] = status
    row["updated_at"] = __import__("datetime").datetime.now(__import__("datetime").UTC).isoformat()
    row.update(extra)
    _save_versions(store, ticket_id, rows)
    EventBus(store).emit("delivery.version.updated", f"Version {version} : {status}", ticket_id=ticket_id,
                         data={"version": version, "status": status})
    return row


def summary(store: Any, ticket_id: str) -> dict[str, Any]:
    """Read-only API payload for the dashboard/API."""
    return {"proposals": load(store, ticket_id), "versions": versions(store, ticket_id)}
