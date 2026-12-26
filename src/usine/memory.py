"""Mémoire cumulative inter-runs (Directive 6 — première brique, sans dépendance externe).

Après un ticket `done`, ``remember()`` extrait une expérience : demande, pattern d'orchestration, compétences
(outils) qui ont réussi, artefacts livrés. ``recall()`` compare une nouvelle demande aux expériences par
cosinus sur un vecteur lexical léger (sac de mots normalisé, sans embeddings lourds) et renvoie les runs
similaires, leurs compétences réutilisables et un compte de réutilisation.

Persistance : ``<home>/memory/experiences.jsonl`` (append-only, une ligne JSON par run livré).
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_PUNCT = re.compile(r"[^a-z0-9]+")
_STOP = {"le", "la", "les", "de", "des", "du", "un", "une", "et", "en", "a", "au", "aux", "pour", "par", "sur", "dans", "quel", "quelle", "est", "the", "of", "to", "and", "for", "with", "an", "on", "in"}


def _file(home: str | Path) -> Path:
    return Path(home) / "memory" / "experiences.jsonl"


def _reuse_file(home: str | Path) -> Path:
    return Path(home) / "memory" / "reuse.jsonl"


def tokens(text: str) -> Counter[str]:
    plain = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode("ascii")
    return Counter(w for w in _PUNCT.split(plain) if len(w) > 1 and w not in _STOP)


def vector(text: str) -> dict[str, float]:
    counts = tokens(text)
    norm = math.sqrt(sum(v * v for v in counts.values())) or 1.0
    return {k: v / norm for k, v in counts.items()}


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    return sum(v * b.get(k, 0.0) for k, v in a.items())


def load(home: str | Path) -> list[dict[str, Any]]:
    path = _file(home)
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def reuse_events(home: str | Path) -> list[dict[str, Any]]:
    path = _reuse_file(home)
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def record_reuse(store: Any, home: str | Path, ticket_id: str, reuse: dict[str, Any]) -> dict[str, Any] | None:
    """Persist which recalled skills/artifacts were offered to a planner (traceable, deduplicated)."""
    if not reuse or not reuse.get("matched_runs"):
        return None
    rows = reuse_events(home)
    skills = sorted(str(x) for x in reuse.get("reused_skills") or [])
    artifacts = sorted(str(x) for x in reuse.get("reused_artifacts") or [])
    matches = [str(m.get("ticket_id") or "") for m in reuse.get("matches") or []]
    if any(r.get("ticket_id") == ticket_id and r.get("reused_skills") == skills
           and r.get("reused_artifacts") == artifacts and r.get("matched_ticket_ids") == matches for r in rows):
        return None
    entry = {
        "ticket_id": ticket_id, "at": datetime.now(UTC).isoformat(), "matched_runs": int(reuse.get("matched_runs") or 0),
        "reused_skills": skills, "reused_artifacts": artifacts, "matched_ticket_ids": matches,
    }
    path = _reuse_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    try:
        from .events import EventBus

        EventBus(store).emit("memory.reused", f"mémoire : {entry['matched_runs']} run(s) rappelé(s), {len(skills)} compétence(s) proposée(s)",
                             ticket_id=ticket_id, data=entry)
    except Exception:
        pass
    return entry


def stats(home: str | Path) -> dict[str, Any]:
    """Small counters shown in the dashboard; they describe recorded facts, not a claimed gain."""
    experiences = load(home)
    events = reuse_events(home)
    return {
        "experiences": len(experiences),
        "reuse_events": len(events),
        "tickets_with_reuse": len({str(e.get("ticket_id") or "") for e in events if e.get("ticket_id")}),
        "matched_runs": sum(int(e.get("matched_runs") or 0) for e in events),
        "distinct_skills": sorted({s for e in events for s in (e.get("reused_skills") or [])}),
        "reused_skill_mentions": sum(len(e.get("reused_skills") or []) for e in events),
    }


def collect_finished(host: Any) -> list[dict[str, Any]]:
    """MEM-001: record every delivered ticket in cumulative memory; idempotent per ticket."""
    store = getattr(getattr(host, "engine", None), "store", None)
    home = getattr(host, "home", None) or getattr(getattr(host, "settings", None), "home", None)
    if store is None or not home:
        return []
    from .contracts import Ticket, TicketStatus

    seen = {str(e.get("ticket_id")) for e in load(home)}
    out = []
    for ticket in store.find(Ticket, status=TicketStatus.DONE):
        if ticket.id in seen:
            continue
        entry = remember(store, home, ticket.id)
        if entry:
            out.append(entry)
    return out


def remember(store: Any, home: str | Path, ticket_id: str) -> dict[str, Any] | None:
    """Après un run livré : enregistre l'expérience réutilisable (idempotent par ticket)."""
    from . import patterns
    from .contracts import Artifact, Task, Ticket, TicketStatus

    ticket = store.require(Ticket, ticket_id)
    if str(ticket.status) != str(TicketStatus.DONE):
        return None
    from . import outcome

    if not outcome.teaches(store, ticket_id):  # 23/12: a done ticket is not a success; a failed run is no precedent
        return None
    existing = load(home)
    if any(e.get("ticket_id") == ticket_id for e in existing):
        return next(e for e in existing if e.get("ticket_id") == ticket_id)
    tasks = [t for t in store.find(Task, ticket_id=ticket_id) if str(t.status) == "succeeded"]
    capabilities = sorted({t.capability for t in tasks if t.capability != "plan.request"})
    artifacts = sorted({a.name for a in store.find(Artifact, ticket_id=ticket_id) if not (a.metadata or {}).get("deleted")})
    experience = {
        "ticket_id": ticket_id,
        "title": ticket.title,
        "request": (ticket.goal or ticket.title)[:4000],
        "pattern": patterns.pattern_of(store, ticket_id),
        "capabilities": capabilities,
        "artifacts": artifacts,
    }
    path = _file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(experience, ensure_ascii=False) + "\n")
    return experience


def recall(home: str | Path, request: str, limit: int = 3, min_score: float = 0.15) -> list[dict[str, Any]]:
    """Runs passés similaires, triés par cosinus décroissant (score seuil pour éviter le bruit)."""
    q = vector(request)
    rows = []
    for e in load(home):
        score = cosine(q, vector(e.get("request", "") + " " + e.get("title", "")))
        if score >= min_score:
            rows.append({**e, "score": round(score, 4)})
    rows.sort(key=lambda r: (-r["score"], r["ticket_id"]))
    return rows[:limit]


def reuse_summary(home: str | Path, request: str, limit: int = 3) -> dict[str, Any]:
    """Ce qu'un nouveau run peut réutiliser : runs, compétences et artefacts des expériences similaires."""
    matches = recall(home, request, limit=limit)
    skills = sorted({c for e in matches for c in e.get("capabilities", [])})
    artifacts = sorted({a for e in matches for a in e.get("artifacts", [])})
    return {"matched_runs": len(matches), "reused_skills": skills, "reused_artifacts": artifacts, "matches": matches}
