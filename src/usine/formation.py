"""FORM-001: form the agents a plan needs but the factory does not have yet.

The staffing decision names the professions a request requires. When a role has no
agent profile (``profile_backed`` is false) and is not ambiguous, the factory opens an
initial profile for it: a *hypothesis* sheet bound to the capabilities the plan really
uses, with the capabilities the catalogue cannot serve recorded as gaps. Nothing is
claimed as mastery; the evidence loop in ``agent_profiles`` does the actual training
when the agent's missions are observed. Generic, deterministic, no model call, never
blocks the plan.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

MAX_FORMED_PER_PLAN = 3


def _slug(value: str) -> str:
    plain = unicodedata.normalize("NFKD", str(value or "").lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:40].strip("_")


def _roles(decision: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in [decision.get("primary") or {}, *(decision.get("complementary") or [])] if isinstance(r, dict)]


def _free_agent_id(home: str | Path, base: str) -> str:
    from . import agent_profiles

    candidate = base
    n = 2
    while agent_profiles._versions(home, candidate):
        candidate = f"{base}_{n}"
        n += 1
    return candidate


def form_missing_agents(
    home: str | Path | None, decision: dict[str, Any], request: str = "", *, ticket_id: str = "",
    limit: int = MAX_FORMED_PER_PLAN,
) -> list[dict[str, Any]]:
    """Create an initial profile for each unbacked role. Returns one row per formed agent."""
    from . import agent_profiles

    if not home or not isinstance(decision, dict):
        return []
    blocked = {a.get("profession_id") for a in decision.get("ambiguities") or [] if isinstance(a, dict)}
    unavailable = {str(r.get("capability")) for r in decision.get("required_capabilities") or []
                   if isinstance(r, dict) and r.get("state") != "ready"}
    formed: list[dict[str, Any]] = []
    for role in _roles(decision):
        if len(formed) >= limit:
            break
        if role.get("profile_backed") or role.get("agent_id"):
            continue
        title = str(role.get("title") or "").strip()
        profession = _slug(role.get("profession_id") or title)
        if not title or not profession or profession in blocked or role.get("profession_id") in blocked:
            continue
        caps = [str(c) for c in role.get("capabilities") or [] if str(c).strip()]
        if not caps:
            continue  # nothing to ground the sheet on: do not invent a profession
        gaps = [c for c in caps if c in unavailable]
        why = str(role.get("why") or "").strip()
        mandate = why or ("Assurer ce métier pour la demande : " + " ".join(str(request or "").split())[:160]).strip()
        try:
            agent_id = _free_agent_id(home, ("agent_" + profession)[:60])
            profile = agent_profiles.create_initial(
                home, agent_id, profession_id=profession, title=title[:80], mandate=mandate[:240],
                specialties=[profession.replace("_", "-")], required_capabilities=caps, gaps=gaps,
            )
        except (ValueError, OSError):
            continue
        formed.append({
            "agent_id": agent_id, "profession_id": profession, "title": profile["profession"]["title"],
            "capabilities": caps, "gaps": gaps, "source_ticket_id": ticket_id,
        })
    return formed
