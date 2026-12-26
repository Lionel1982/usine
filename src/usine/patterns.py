"""Orchestration patterns (Directive 5 — first brick).

Three explicit, selectable strategies with distinct task-graph blueprints:

- ``plan_execute``     — the historical default: plan → execute → verify → deliver.
- ``supervisor``       — a supervisor delegates to specialists, reviews their work and decides.
- ``parallel_fan_out`` — several independent attempts run in parallel, each followed by a deterministic
  falsifier, then an aggregator keeps only verified results.

The selection is stored per ticket (``store.meta``) and emitted as an append-only ``pattern.selected``
event so the dashboard/journal can show WHY a graph has this shape.
"""

from __future__ import annotations

from typing import Any

from .events import EventBus

PATTERNS: dict[str, dict[str, Any]] = {
    "plan_execute": {
        "title": "Plan & Execute",
        "summary": "Le planificateur compose un graphe, les étapes s'exécutent dans l'ordre, une vérification contrôle le résultat.",
        "blueprint": [("plan", "plan.request"), ("work", "execute"), ("verify", "verify"), ("deliver", "deliver")],
        "edges": [("plan", "work"), ("work", "verify"), ("verify", "deliver")],
        "falsifiers": "one deterministic verification after execution",
    },
    "supervisor": {
        "title": "Supervisor",
        "summary": "Un superviseur répartit le travail entre spécialistes, relit leur production puis tranche.",
        "blueprint": [("supervise", "plan.request"), ("produce", "specialist"), ("review", "specialist_review"), ("decide", "supervisor_decision"), ("deliver", "deliver")],
        "edges": [("supervise", "produce"), ("produce", "review"), ("review", "decide"), ("decide", "deliver")],
        "falsifiers": "independent specialist review before the supervisor decision",
    },
    "parallel_fan_out": {
        "title": "Parallel Fan-Out",
        "summary": "Plusieurs tentatives indépendantes explorent en parallèle ; chaque candidate passe son falsificateur déterministe ; l'agrégateur ne garde que les vérifiées.",
        "blueprint": [
            ("plan", "plan.request"),
            ("attempt_1", "candidate"), ("attempt_2", "candidate"), ("attempt_3", "candidate"),
            ("falsify_1", "falsifier"), ("falsify_2", "falsifier"), ("falsify_3", "falsifier"),
            ("aggregate", "aggregate"), ("deliver", "deliver"),
        ],
        "edges": [
            ("plan", "attempt_1"), ("plan", "attempt_2"), ("plan", "attempt_3"),
            ("attempt_1", "falsify_1"), ("attempt_2", "falsify_2"), ("attempt_3", "falsify_3"),
            ("falsify_1", "aggregate"), ("falsify_2", "aggregate"), ("falsify_3", "aggregate"),
            ("aggregate", "deliver"),
        ],
        "falsifiers": "one deterministic falsifier per parallel candidate; only verified candidates are aggregated",
    },
}
DEFAULT = "plan_execute"


def choose(request: str, explicit: str = "") -> str:
    """Explicit choice wins; otherwise simple, deterministic rules from the request wording."""
    if explicit in PATTERNS:
        return explicit
    text = (request or "").lower()
    if any(w in text for w in ("supervis", "supervisor", "hiérarchie d'agents", "hierarchie d'agents")):
        return "supervisor"
    if any(w in text for w in ("fan-out", "fan out", "fanout", "en parallèle", "en parallele", "parallel", "exploration parallèle")):
        return "parallel_fan_out"
    return DEFAULT


def blueprint(pattern: str) -> dict[str, Any]:
    """The structural template of a pattern: nodes (key, role), edges, falsifier policy."""
    if pattern not in PATTERNS:
        raise KeyError(pattern)
    p = PATTERNS[pattern]
    return {"pattern": pattern, "title": p["title"], "summary": p["summary"], "nodes": [{"key": k, "role": r} for k, r in p["blueprint"]], "edges": [{"from": a, "to": b} for a, b in p["edges"]], "falsifiers": p["falsifiers"]}


def graph_summary(pattern: str) -> dict[str, Any]:
    """Comparable structural facts: for tests and dashboard (distinct graphs for the same problem)."""
    b = blueprint(pattern)
    return {"pattern": pattern, "nodes": len(b["nodes"]), "edges": len(b["edges"]), "roles": sorted({n["role"] for n in b["nodes"]}), "falsifiers": b["falsifiers"]}


def comparison() -> dict[str, Any]:
    """ORCH-007: side-by-side structural facts of every selectable pattern."""
    return {"patterns": [{"title": PATTERNS[p]["title"], "summary": PATTERNS[p]["summary"], **graph_summary(p)}
                         for p in PATTERNS],
            "note": "These are the declared graph shapes; representative production comparisons are not implied by this report."}


def observed_performance(store: Any) -> list[dict[str, Any]]:
    """ORCH-007: observed tickets per recorded pattern (no inferred selection when none was recorded)."""
    from collections import Counter

    from .contracts import Ticket

    counts: dict[str, Counter[str]] = {}
    for ticket in store.find(Ticket):
        row = store.meta_get(f"pattern.ticket.{ticket.id}", {}) or {}
        pattern = str(row.get("pattern") or "")
        if pattern not in PATTERNS:
            continue
        counts.setdefault(pattern, Counter())["tickets"] += 1
        counts[pattern][getattr(ticket.status, "value", str(ticket.status))] += 1
    out = []
    for name, c in sorted(counts.items()):
        tickets = c.get("tickets", 0)
        done = c.get("done", 0)
        out.append({"pattern": name, "tickets": tickets, "done": done,
                    "by_status": {k: v for k, v in c.items() if k != "tickets"},
                    "done_rate": round(done / tickets, 4) if tickets else None})
    return out


def record(
    store: Any,
    ticket_id: str,
    pattern: str,
    why: str = "",
    scores: dict[str, Any] | None = None,
    team: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist the explicit pattern choice on the ticket and emit a traceable event."""
    if pattern not in PATTERNS:
        raise KeyError(pattern)
    record_row: dict[str, Any] = {"pattern": pattern, "why": why}
    if scores is not None:
        record_row["scores"] = scores
    if team is not None:
        record_row["team"] = team
    store.meta_set(f"pattern.ticket.{ticket_id}", record_row)
    EventBus(store).emit(
        "pattern.selected",
        f"pattern {pattern}: {PATTERNS[pattern]['title']}" + (f" ({why})" if why else ""),
        ticket_id=ticket_id,
        data={
            "pattern": pattern,
            "why": why,
            "graph": graph_summary(pattern),
            "scores": scores if scores is not None else {},
            "team": team if team is not None else [],
        },
    )
    return {"pattern": pattern, "title": PATTERNS[pattern]["title"], "why": why}


def pattern_of(store: Any, ticket_id: str) -> str:
    row = store.meta_get(f"pattern.ticket.{ticket_id}", {}) or {}
    return str(row.get("pattern") or DEFAULT)
