"""Overview triage (16 Dec 2026): what needs the user, grouped by ROOT cause, and what the graphics card can take.

Pure functions (no I/O, no clock): the web layer feeds them the data it already has and the page draws the result.
Rule of the review that started this: the Overview must NOT make the user watch the factory; it says first what needs
a person, once per cause, and says "nothing to do" when that is true.

  triage(problems, special, decisions, code) -> {"level": ok|attention|problem, "headline", "items": [...]}
  gpu_availability(gpu, special, bench)       -> {"state", "label", "free_mb", "loaded", "waiting", "risk"}
"""

from __future__ import annotations

import re
from typing import Any

REASON_MAX = 200

# order on screen: a human answer first (it unblocks work), then what is broken, then what only waits for a click
_KIND_ORDER = {"decision": 0, "task_failed": 1, "special_failed": 2, "code_blocked": 3, "to_validate": 4}

_DEP_RE = re.compile(r"^dependency '(.+)' is (failed|blocked|cancelled)")


def _one_line(text: Any, limit: int = REASON_MAX) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


# ------------------------------------------------------------------ what needs a person


def _root_of(task: dict[str, Any], by_id: dict[str, dict[str, Any]], seen: set[str] | None = None) -> dict[str, Any]:
    """Follow `depends_on` through dead tasks to the task that actually failed (or the last one we know of)."""
    seen = seen or set()
    if task["id"] in seen:
        return task
    seen.add(task["id"])
    if task.get("status") == "failed":
        return task
    for dep in task.get("depends_on") or []:
        parent = by_id.get(dep)
        if parent is not None and parent.get("status") in ("failed", "blocked"):
            return _root_of(parent, by_id, seen)
    return task


def _task_items(problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {p["id"]: p for p in problems}
    groups: dict[str, list[dict[str, Any]]] = {}
    for p in problems:
        root = _root_of(p, by_id)
        groups.setdefault(root["id"], []).append(p)
    items = []
    for root_id, members in groups.items():
        root = by_id[root_id]
        blocked = [m for m in members if m["id"] != root_id]
        items.append(
            {
                "kind": "task_failed",
                "ticket_id": root.get("ticket_id"),
                "ticket_title": root.get("ticket_title", ""),
                "root_task": root_id,
                "title": root.get("title", ""),
                "capability": root.get("capability", ""),
                "reason": _one_line(root.get("status_reason", "")),
                "blocked_count": len(blocked),
                "href": f"#/tickets/{root.get('ticket_id')}",
            }
        )
    items.sort(key=lambda i: (-i["blocked_count"], i["root_task"]))
    return items


def _decision_items(decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "kind": "decision",
            "ticket_id": d.get("ticket_id"),
            "ticket_title": d.get("ticket_title", ""),
            "decision_id": d.get("id"),
            "title": _one_line(str(d.get("question", "")).split("\n", 1)[0], 140),
            "reason": "",
            "blocked_count": 0,
            "href": f"#/tickets/{d.get('ticket_id')}",
        }
        for d in decisions
    ]


def _code_items(code: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = []
    for c in code or []:
        project = c.get("project", "")
        to_validate = c.get("a_valider") or []
        if to_validate:
            items.append(
                {
                    "kind": "to_validate",
                    "ticket_id": None,
                    "project": project,
                    "title": f"{len(to_validate)} ticket(s) à valider",
                    "reason": ", ".join(str(t.get("id") if isinstance(t, dict) else t) for t in to_validate[:6]),
                    "count": len(to_validate),
                    "blocked_count": 0,
                    "href": f"#/valider/{project}",
                }
            )
        for t in c.get("bloques") or []:
            items.append(
                {
                    "kind": "code_blocked",
                    "ticket_id": None,
                    "project": project,
                    "title": f"{t.get('id')} {t.get('titre', '')}".strip(),
                    "reason": _one_line(t.get("raison", "")),
                    "blocked_count": 0,
                    "href": f"#/code/{project}/{t.get('id')}",
                }
            )
    return items


def _special_items(special: list[dict[str, Any]], already: set[str]) -> list[dict[str, Any]]:
    items = []
    for r in special or []:
        if r.get("status") != "failed" or r.get("ticket_id") in already:
            continue
        items.append(
            {
                "kind": "special_failed",
                "ticket_id": r.get("ticket_id"),
                "ticket_title": r.get("title", ""),
                "title": _one_line(r.get("title") or r.get("request"), 120),
                "reason": _one_line(r.get("cause") or r.get("cause_detail") or "échec"),
                "blocked_count": 0,
                "href": f"#/tickets/{r.get('ticket_id')}",
            }
        )
    return items


def triage(
    problems: list[dict[str, Any]],
    special: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    code: list[dict[str, Any]],
) -> dict[str, Any]:
    """What needs the user, once per cause. level: ok (nothing), attention (a person must answer or click), problem (broken)."""
    tasks = _task_items(problems or [])
    in_problem = {i["ticket_id"] for i in tasks}
    items = _decision_items(decisions or []) + tasks + _special_items(special or [], in_problem) + _code_items(code or [])
    items.sort(key=lambda i: _KIND_ORDER[i["kind"]])  # stable: the order inside a kind is kept
    broken = [i for i in items if i["kind"] in ("task_failed", "special_failed", "code_blocked")]
    level = "problem" if broken else "attention" if items else "ok"
    n = len(items)
    headline = (
        "Rien à faire : l'usine tourne seule."
        if level == "ok"
        else f"{n} sujet{'s' if n > 1 else ''} à traiter" + (f", dont {len(broken)} en panne" if broken else "")
    )
    return {"level": level, "headline": headline, "items": items}


# ------------------------------------------------------------------ the graphics card

# free memory under which a second model cannot be loaded next to the current one (the card is 16 GB; a 30b model takes ~14.5)
LOW_FREE_MB = 2500
MEDIUM_FREE_MB = 6000
_MEDIA_FR = {"video": "une vidéo", "image": "une image", "workflow": "un workflow ComfyUI"}


def gpu_availability(gpu: dict[str, Any] | None, special: list[dict[str, Any]], bench: dict[str, Any] | None) -> dict[str, Any]:
    """One answer to « can an agent use the card now? ». state: free | busy | media | reserved | bench | unknown."""
    card = (gpu or {}).get("card")
    waiting = [r.get("title") or r.get("request", "")[:60] for r in special or [] if r.get("state") in ("waiting_gpu", "queued")]
    if not card:
        return {"state": "unknown", "label": "Carte graphique illisible", "free_mb": None, "loaded": [], "waiting": waiting, "risk": "unknown"}
    free = max(0, int(card["total_mb"]) - int(card["used_mb"]))
    loaded = [m["name"] for m in (gpu or {}).get("models") or []]
    media = (gpu or {}).get("media")
    lease = (gpu or {}).get("lease")
    big_kinds = {p.get("kind") for p in (gpu or {}).get("programs") or [] if int(p.get("vram_mb") or 0) >= 1500 and p.get("kind") in ("model", "comfy")}
    if media:
        if media.get("externe"):
            state, label = "media", f"ComfyUI travaille pour un programme extérieur : « {media.get('titre') or media.get('ticket_id') or '?'} »"
        else:
            who = f" : « {media['titre']} »" if media.get("titre") else ""
            state, label = "media", f"ComfyUI fabrique {_MEDIA_FR.get(media.get('sorte'), 'un média')} pour l'usine{who}"
    elif lease:
        state, label = "reserved", f"Réservée par {lease.get('owner', 'un autre programme')}"
    elif bench:
        state, label = "bench", "Mesure des modèles en cours"
    elif loaded or free < LOW_FREE_MB:
        state, label = "busy", f"Occupée par {', '.join(loaded)}" if loaded else "Mémoire presque pleine"
    else:
        state, label = "free", "Disponible"
    if {"model", "comfy"} <= big_kinds:
        risk = "conflict"  # a model and ComfyUI both hold the card: one of them will be evicted or crash
    elif free < LOW_FREE_MB:
        risk = "high"
    elif free < MEDIUM_FREE_MB and loaded:
        risk = "medium"
    else:
        risk = "none"
    return {"state": state, "label": label, "free_mb": free, "loaded": loaded, "waiting": waiting, "risk": risk}
