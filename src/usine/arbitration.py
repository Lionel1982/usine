"""PLAN-003 / ORCH-001: make task arbitration depend on more than numbers.

The numeric ticket/task priorities remain in place. This module adds a small,
deterministic decision layer on top of them: business criticality, whether a
task may be deferred, how many other tasks it unblocks, and whether it is
resource-heavy. Its description is exposed by ``explain`` and emitted on start
so the choice is observable and can be judged against the result.
"""

from __future__ import annotations

from typing import Any

from .flows import order_rank

_CRITICALITY = {
    "obligatoire": "obligatoire", "obligatoire_avant_livraison": "obligatoire",
    "required": "obligatoire", "requise": "obligatoire", "requis": "obligatoire",
    "blocking": "obligatoire", "bloquante": "obligatoire", "critique": "obligatoire",
    "importante": "importante", "important": "importante", "high": "importante", "haute": "importante",
    "facultative": "facultative", "facultatif": "facultative", "optional": "facultative",
    "optionnelle": "facultative", "low": "facultative", "faible": "facultative",
}
_RANK = {"obligatoire": 0, "normale": 1, "importante": 1, "facultative": 2}


def normalise_criticality(value: Any) -> str:
    """Return obligatoire / importante / facultative / normale."""
    key = str(value or "").strip().lower()
    return _CRITICALITY.get(key, "normale")


def blocking_counts(tasks: list[Any]) -> dict[str, int]:
    """How many tasks, directly or transitively, depend on each task."""
    dependents: dict[str, list[str]] = {str(t.id): [] for t in tasks}
    for task in tasks:
        for dep in task.depends_on or []:
            dependents.setdefault(str(dep), []).append(str(task.id))
    out: dict[str, int] = {}
    for task in tasks:
        seen: set[str] = set()
        stack = list(dependents.get(str(task.id), []))
        while stack:
            current = stack.pop()
            if current in seen or current == str(task.id):
                continue
            seen.add(current)
            stack.extend(dependents.get(current, []))
        out[str(task.id)] = len(seen)
    return out


def describe(task: Any, all_tasks: list[Any], ticket: Any) -> dict[str, Any]:
    """Human-readable and comparable facts behind an arbitration decision."""
    params = task.params or {}
    raw = params.get("criticality")
    if raw:
        criticality = normalise_criticality(raw)
    elif params.get("required_for_delivery") is True:
        criticality = "obligatoire"
    elif params.get("deferable") is True:
        criticality = "importante"
    else:
        criticality = "normale"
    deferable = bool(params.get("deferable")) if "deferable" in params else criticality in ("importante", "facultative")
    blocking = blocking_counts(all_tasks).get(str(task.id), 0)
    req = task.requirements
    costs: list[str] = []
    if getattr(req, "gpu_vram_mb", 0):
        costs.append(f"GPU {req.gpu_vram_mb} Mo")
    if getattr(req, "exclusive", None):
        costs.append("verrous " + ", ".join(req.exclusive))
    if getattr(req, "network", False):
        costs.append("réseau")
    if getattr(req, "cpu_slots", 1) and req.cpu_slots > 1:
        costs.append(f"{req.cpu_slots} CPU")
    if str(params.get("resource_cost") or "").lower() in ("eleve", "élevé", "high", "haute"):
        costs.append("coût déclaré élevé")
    cost_rank = 1 if costs else 0
    priority_rank = int(getattr(task, "priority", 5))
    ticket_priority = int(getattr(ticket, "priority", 5))
    key = (order_rank(str(getattr(ticket, "flow", "project"))), ticket_priority,
           _RANK[criticality], priority_rank, int(deferable), -blocking, cost_rank, str(task.id))
    pieces = [f"criticité {criticality}"]
    if criticality == "normale" and not raw:
        pieces = ["criticité par défaut (normale)"]
    if deferable:
        pieces.append("différable")
    else:
        pieces.append("non différée")
    if blocking:
        pieces.append(f"débloque {blocking} tâche(s)")
    if costs:
        pieces.append("ressources : " + ", ".join(costs))
    piece_why = str(params.get("criticality_why") or "").strip()
    if piece_why:
        pieces.append(piece_why)
    pieces.append(f"priorité ticket {ticket_priority}, priorité tâche {priority_rank}")
    return {
        "task_id": str(task.id), "title": task.title, "capability": task.capability,
        "criticality": criticality, "criticality_rank": _RANK[criticality],
        "deferable": deferable, "blocking_count": blocking,
        "resource_cost": "élevée" if costs else "faible", "resource_reasons": costs,
        "ticket_priority": ticket_priority, "task_priority": priority_rank,
        "why": "; ".join(pieces), "sort_key": list(key),
    }


def task_sort_key(task: Any, all_tasks: list[Any], ticket: Any) -> tuple[Any, ...]:
    return tuple(describe(task, all_tasks, ticket)["sort_key"])


def describe_all(tasks: list[Any], ticket: Any) -> list[dict[str, Any]]:
    return [describe(task, tasks, ticket) for task in tasks]


def recommend_component(
    candidates: list[dict[str, Any]],
    token_threshold: int = 0,
    seconds_threshold: int = 0,
) -> dict[str, Any]:
    """PLAN-003: a bounded recommendation between deterministic components and heavier models.

    ``candidates`` is a list of candidate components, each ``{"id": ..., "deterministic": bool,
    "expected_tokens": int, "expected_seconds": int}``. A deterministic component has no model
    cost; a non-deterministic one is a model whose expected cost may exceed the thresholds.

    The recommendation is bounded on purpose: the default (first) candidate is replaced by a
    deterministic alternative only when a model's expected cost clearly exceeds a threshold AND a
    deterministic alternative actually exists. Otherwise the default is kept — a threshold must
    never become an implicit policy without an alternative and a recorded reason.
    """
    if not candidates:
        return {"component_id": None, "deterministic": None, "reason": "aucun composant candidat", "avoided": None}
    default = candidates[0]
    deterministic = [c for c in candidates if c.get("deterministic")]
    models = [c for c in candidates if not c.get("deterministic")]
    model = models[0] if models else None

    def cost(entry: dict[str, Any]) -> tuple[int, int]:
        return int(entry.get("expected_tokens") or 0), int(entry.get("expected_seconds") or 0)

    over = False
    if model is not None:
        tokens, seconds = cost(model)
        over = (token_threshold > 0 and tokens > token_threshold) or (seconds_threshold > 0 and seconds > seconds_threshold)

    if deterministic and model is not None and over:
        pick = deterministic[0]
        tokens, seconds = cost(model)
        return {
            "component_id": pick["id"],
            "deterministic": True,
            "reason": (
                f"préférer le composant déterministe {pick['id']} : le modèle {model['id']} coûterait "
                f"{tokens} jetons / {seconds} s (au-delà de {token_threshold} jetons / {seconds_threshold} s)"
            ),
            "avoided": {"id": model["id"], "expected_tokens": tokens, "expected_seconds": seconds},
        }

    return {
        "component_id": default["id"],
        "deterministic": bool(default.get("deterministic")),
        "reason": (
            "seuil non atteint ou pas d'alternative déterministe : conserver le composant par défaut "
            f"{default['id']}"
        ),
        "avoided": None,
    }
