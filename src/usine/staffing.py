"""PLAN-002: turn a request into a staffing decision, not just a title match.

The decision names the primary profession, the capabilities to mobilise, possible
complementary professions, missing capabilities and the providers that can exercise
them. It is validated against the real agent profiles and the capability catalogue.
An absent profile or provider is reported as such; several profiles for the same
profession are reported as an ambiguity and never silently collapsed to one agent.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any


def _ascii(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").lower())
    return text.encode("ascii", "ignore").decode("ascii")


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _ascii(value)).strip("_")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        values = []
    return list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))


def profession_catalogue(home: str | Path | None) -> list[dict[str, Any]]:
    """Summarise the declared professions/agents without claiming any mastery."""
    if not home:
        return []
    from . import agent_profiles

    groups: dict[str, dict[str, Any]] = {}
    for profile in agent_profiles.list_profiles(home):
        profession = profile.get("profession") or {}
        key = _norm(profession.get("id") or profession.get("title") or profile.get("agent_id"))
        row = groups.setdefault(key, {
            "profession_id": str(profession.get("id") or key),
            "title": str(profession.get("title") or key),
            "mandates": [], "specialties": [], "required_capabilities": [], "agents": [],
        })
        mandate = str(profession.get("mandate") or "").strip()
        if mandate and mandate not in row["mandates"]:
            row["mandates"].append(mandate)
        for value in _strings(profile.get("specialties")):
            if value not in row["specialties"]:
                row["specialties"].append(value)
        for value in _strings(profile.get("required_capabilities")):
            if value not in row["required_capabilities"]:
                row["required_capabilities"].append(value)
        row["agents"].append({
            "agent_id": profile.get("agent_id"), "status": profile.get("status"),
            "revision": profile.get("revision"),
        })
    return list(groups.values())


def _primary_input(raw: Any) -> tuple[str, str, str, list[str], str]:
    if isinstance(raw, str):
        return "", raw, "", [], ""
    if not isinstance(raw, dict):
        return "", "", "", [], ""
    return (
        str(raw.get("profession_id") or raw.get("id") or "").strip(),
        str(raw.get("title") or raw.get("profession") or "").strip(),
        str(raw.get("agent_id") or "").strip(),
        _strings(raw.get("capabilities")),
        str(raw.get("why") or raw.get("reason") or "").strip(),
    )


def _capability_names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        name = item.get("capability") or item.get("name") if isinstance(item, dict) else item
        if str(name or "").strip():
            out.append(str(name).strip())
    return list(dict.fromkeys(out))


def _classify_capability(name: str, catalogue: dict[str, Any]) -> dict[str, Any]:
    if name not in catalogue:
        return {"capability": name, "state": "missing", "providers": []}
    entry = catalogue[name]
    providers: Any = None
    if isinstance(entry, dict) and "components" in entry:
        providers = entry.get("components") or []
    elif isinstance(entry, dict) and "providers" in entry:
        rows = entry.get("providers") or []
        providers = [p.get("component") if isinstance(p, dict) else p for p in rows
                     if not isinstance(p, dict) or p.get("usable", True)]
    if providers is None:
        # A hand-written catalogue entry (common in tests) proves presence but
        # carries no component list: it is usable, with no provider named.
        return {"capability": name, "state": "ready", "providers": []}
    providers = [str(p) for p in providers if str(p or "").strip()]
    return {"capability": name, "state": "ready" if providers else "unavailable", "providers": providers}


def normalise_decision(
    raw: Any,
    *,
    home: str | Path | None,
    request: str = "",
    catalogue: dict[str, Any] | None = None,
    task_capabilities: list[str] | tuple[str, ...] = (),
    explicit_agent_id: str = "",
    explicit_profession_id: str = "",
    recommended_agent_id: str = "",
) -> dict[str, Any]:
    """Validate a planner staffing proposal and expose absences and ambiguities.

    `raw` may be missing or partial: a deterministic fallback starts from the
    existing lexical recommendation and from the capabilities the final task
    graph actually uses. No profession or mastery is invented.
    """
    from . import agent_profiles

    catalogue = catalogue or {}
    profiles = [p for p in agent_profiles.list_profiles(home) if str(p.get("status") or "") != "retire"] if home else []
    by_agent = {str(p.get("agent_id") or ""): p for p in profiles}
    raw = raw if isinstance(raw, dict) else {}

    def profile_pid(profile: dict[str, Any]) -> str:
        return str((profile.get("profession") or {}).get("id") or "")

    def profile_title(profile: dict[str, Any]) -> str:
        return str((profile.get("profession") or {}).get("title") or "")

    def group(profession_id: str = "", title: str = "") -> list[dict[str, Any]]:
        wanted_id, wanted_title = _norm(profession_id), _norm(title)
        return [p for p in profiles
                if (wanted_id and _norm(profile_pid(p)) == wanted_id)
                or (wanted_title and _norm(profile_title(p)) == wanted_title)]

    def capabilities_of(rows: list[dict[str, Any]]) -> list[str]:
        out: list[str] = []
        for row in rows:
            for value in _strings(row.get("required_capabilities")):
                if value not in out:
                    out.append(value)
        return out

    ambiguities: list[dict[str, Any]] = []
    raw_required = _capability_names(raw.get("required_capabilities") or raw.get("capabilities"))
    raw_missing = _capability_names(raw.get("missing_capabilities"))
    raw_primary = raw.get("primary_profession") or raw.get("primary") or raw.get("profession")
    if isinstance(raw_primary, dict):
        raw_primary_dict = raw_primary
    elif isinstance(raw_primary, str):
        raw_primary_dict = {"title": raw_primary}
    else:
        raw_primary_dict = {}
    raw_pid, raw_title, raw_aid, raw_primary_caps, raw_primary_why = _primary_input(raw_primary_dict)
    raw_complementary = raw.get("complementary_professions") or raw.get("complementary") or []
    if isinstance(raw_complementary, str):
        raw_complementary = [raw_complementary]
    raw_complementary = list(raw_complementary) if isinstance(raw_complementary, (list, tuple)) else []

    forced_agent = explicit_agent_id if explicit_agent_id in by_agent else ""
    if forced_agent:
        raw_aid, raw_pid, raw_title = forced_agent, "", ""
    elif explicit_profession_id:
        raw_pid, raw_title = explicit_profession_id, ""
        if raw_aid in by_agent and _norm(profile_pid(by_agent[raw_aid])) != _norm(explicit_profession_id):
            raw_aid = ""
    elif not (raw_pid or raw_title or raw_aid):
        fallback_agent = recommended_agent_id if recommended_agent_id in by_agent else ""
        if not fallback_agent and home and request:
            try:
                ranked = agent_profiles.recommend_agent(home, request, limit=1)
                if ranked and int(ranked[0].get("score") or 0) >= 2 and str(ranked[0].get("agent_id") or "") in by_agent:
                    fallback_agent = str(ranked[0]["agent_id"])
            except Exception:
                fallback_agent = ""
        raw_aid = fallback_agent

    if raw_aid in by_agent:
        primary_matches = [by_agent[raw_aid]]
    else:
        primary_matches = group(raw_pid, raw_title)
        if raw_aid and not primary_matches:
            ambiguities.append({"kind": "agent_unavailable", "agent_id": raw_aid,
                                "message": f"l'agent demandé {raw_aid} n'a pas de fiche"})
            raw_aid = ""
    if not raw_pid and primary_matches:
        raw_pid = profile_pid(primary_matches[0])
    if not raw_title and primary_matches:
        raw_title = profile_title(primary_matches[0])

    primary_agent = ""
    if forced_agent:
        primary_agent = forced_agent
    elif raw_aid in by_agent and (not primary_matches or by_agent[raw_aid] in primary_matches):
        primary_agent = raw_aid
    elif len(primary_matches) == 1:
        primary_agent = str(primary_matches[0].get("agent_id") or "")
    elif len(primary_matches) > 1:
        candidates = [str(p.get("agent_id") or "") for p in primary_matches]
        ambiguities.append({
            "kind": "ambiguous_primary_agent",
            "profession_id": raw_pid,
            "candidates": candidates,
            "message": f"plusieurs fiches exercent {raw_pid or raw_title!r} : {', '.join(candidates)}",
        })

    primary_caps = _strings(raw_primary_caps) or capabilities_of(
        primary_matches or ([by_agent[primary_agent]] if primary_agent in by_agent else [])
    )
    primary = {
        "profession_id": raw_pid or (_norm(raw_title) if raw_title else ""),
        "title": raw_title or raw_pid,
        "agent_id": primary_agent or None,
        "available": bool(primary_agent),
        "profile_backed": bool(primary_matches),
        "capabilities": primary_caps,
        "why": raw_primary_why,
    }

    complementary: list[dict[str, Any]] = []

    def other_role(item: Any, *, fallback: bool = False) -> dict[str, Any]:
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            item = {}
        pid = str(item.get("profession_id") or item.get("id") or "").strip()
        title = str(item.get("title") or item.get("profession") or pid).strip()
        aid = str(item.get("agent_id") or "").strip()
        rows = [by_agent[aid]] if aid in by_agent else group(pid, title)
        if not pid and rows:
            pid = profile_pid(rows[0])
        if not title and rows:
            title = profile_title(rows[0])
        selected = ""
        if aid in by_agent:
            selected = aid
        elif len(rows) == 1:
            selected = str(rows[0].get("agent_id") or "")
        elif len(rows) > 1:
            candidates = [str(p.get("agent_id") or "") for p in rows]
            ambiguities.append({
                "kind": "ambiguous_complementary_agent",
                "profession_id": pid or title,
                "candidates": candidates,
                "message": f"plusieurs fiches exercent {pid or title!r} : {', '.join(candidates)}",
            })
        caps = _strings(item.get("capabilities")) or capabilities_of(rows)
        return {
            "profession_id": pid or _norm(title),
            "title": title or pid,
            "agent_id": selected or None,
            "available": bool(selected),
            "profile_backed": bool(rows),
            "capabilities": caps,
            "why": str(item.get("why") or item.get("reason") or ("rôle déduit des capacités du plan" if fallback else "")).strip(),
        }

    for item in raw_complementary:
        role = other_role(item)
        if any(r["profession_id"] == role["profession_id"] and r["agent_id"] == role["agent_id"] for r in complementary):
            continue
        complementary.append(role)

    # Deterministic fallback: when the planner supplied no staffing at all,
    # find the professions covering capabilities the primary cannot cover.
    if not raw:
        covered = set(primary_caps)
        primary_ids = {str(p.get("agent_id") or "") for p in primary_matches}
        for capability in _strings(task_capabilities):
            if capability in covered:
                continue
            candidates = [p for p in profiles
                          if str(p.get("agent_id") or "") not in primary_ids
                          and capability in _strings(p.get("required_capabilities"))]
            if len(candidates) == 1:
                role = other_role({"agent_id": candidates[0].get("agent_id"), "capabilities": [capability]}, fallback=True)
                existing = next((r for r in complementary
                                 if r["profession_id"] == role["profession_id"] and r["agent_id"] == role["agent_id"]), None)
                if existing is not None:
                    if capability not in existing["capabilities"]:
                        existing["capabilities"].append(capability)
                else:
                    complementary.append(role)
                covered.add(capability)
            elif len(candidates) > 1:
                ambiguities.append({
                    "kind": "ambiguous_complementary_agent",
                    "capability": capability,
                    "candidates": [str(p.get("agent_id") or "") for p in candidates],
                    "message": f"plusieurs fiches peuvent porter {capability} : choisir explicitement",
                })
                covered.add(capability)

    names = []
    for values in (raw_required, raw_missing, _strings(task_capabilities), primary_caps,
                   *[role["capabilities"] for role in complementary]):
        for name in values:
            if name not in names:
                names.append(name)
    required_capabilities = [_classify_capability(name, catalogue) for name in names]
    missing = [row["capability"] for row in required_capabilities if row["state"] == "missing"]
    unavailable = [row["capability"] for row in required_capabilities if row["state"] == "unavailable"]
    state = "resolved"
    if not (primary["profession_id"] or primary["title"]):
        state = "unresolved"
    elif any(a.get("kind") == "ambiguous_primary_agent" for a in ambiguities):
        state = "ambiguous"
    elif (not primary["agent_id"] or missing or unavailable
          or any(not role["agent_id"] for role in complementary)):
        state = "partial"

    return {
        "state": state,
        "primary": primary,
        "complementary": complementary,
        "required_capabilities": required_capabilities,
        "missing_capabilities": missing,
        "unavailable_capabilities": unavailable,
        "ambiguities": ambiguities,
        "rationale": str(raw.get("rationale") or raw.get("why") or "").strip(),
    }


def summary(decision: dict[str, Any]) -> dict[str, Any]:
    """Small serialisable summary for Planner outputs and events."""
    def role(row: dict[str, Any]) -> dict[str, Any]:
        return {key: row.get(key) for key in ("profession_id", "title", "agent_id", "available", "capabilities")}

    return {
        "state": decision.get("state", "unresolved"),
        "primary": role(decision.get("primary") or {}),
        "complementary": [role(row) for row in decision.get("complementary") or []],
        "missing_capabilities": list(decision.get("missing_capabilities") or []),
        "unavailable_capabilities": list(decision.get("unavailable_capabilities") or []),
        "ambiguities": list(decision.get("ambiguities") or []),
    }


def assign_agents(decision: dict[str, Any], tasks: list[dict[str, Any]], *, forced_agent_id: str = "") -> dict[str, Any]:
    """Attach a validated agent id to each task according to the decided roles.

    An explicit agent/profession choice keeps the old behaviour (one agent for
    the plan). Without an explicit choice, tasks follow the capabilities of the
    primary and complementary roles. A capability claimed by two different
    agents is not assigned automatically.
    """
    assigned: dict[str, str] = {}
    unassigned: list[str] = []
    if forced_agent_id:
        for task in tasks:
            task.setdefault("params", {})["agent_id"] = forced_agent_id
            assigned[str(task.get("id") or task.get("key") or task.get("title") or "")] = forced_agent_id
        return {"assigned": assigned, "unassigned": [], "conflicts": []}

    roles = [decision.get("primary") or {}, *(decision.get("complementary") or [])]
    owners: dict[str, str] = {}
    conflicts: set[str] = set()
    for role in roles:
        agent = str(role.get("agent_id") or "")
        for capability in _strings(role.get("capabilities")):
            if capability in owners and owners[capability] != agent:
                conflicts.add(capability)
            elif agent:
                owners[capability] = agent
    primary = decision.get("primary") or {}
    primary_agent = str(primary.get("agent_id") or "")
    primary_caps = set(_strings(primary.get("capabilities")))
    for task in tasks:
        key = str(task.get("id") or task.get("key") or task.get("title") or "")
        capability = str(task.get("capability") or "")
        agent = ""
        if capability not in conflicts:
            agent = owners.get(capability, "")
        # No declared capabilities on an unbacked role: keep the former
        # single-agent behaviour only in that explicitly unknown case.
        if not agent and primary_agent and not primary_caps and not primary.get("profile_backed"):
            agent = primary_agent
        if agent:
            task.setdefault("params", {})["agent_id"] = agent
            assigned[key] = agent
        else:
            unassigned.append(key)
    return {"assigned": assigned, "unassigned": unassigned, "conflicts": sorted(conflicts)}
