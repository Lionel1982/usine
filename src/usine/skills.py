"""What the factory can do, what it lacks, and how it could get it (16/12, owner's guideline).

Three different things, never confused:
  tool      a component (its manifest): a program, a model, an MCP server. One tool may give several skills.
  skill     a capability ("media.image"). One skill may have several providers, ranked by what they achieved.
  know-how  a recipe: skills put together to reach a goal. It is ready only when every skill it needs is.

A gap is a skill a step needs and no usable provider gives. It is remembered, and when a source for that skill is
known (an acquisition file) the owner is asked before anything is installed. Installing writes the manifest of the
new provider in <home>/components and tests it; a test that fails removes it again. Programs are never downloaded
by the factory: what has to be installed by hand is written in the question. Since 23/12 the Capability Engine
(capability_engine.py) acquires free, local, licence-checked and tested skills without asking, unless
[capability_engine] auto_acquire is false.

The journal keeps, per skill and provider, what worked and what failed; the planner reads it.
"""

from __future__ import annotations

import json
import threading
import tomllib
from collections.abc import Iterable
from importlib import resources as pkg_resources
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from .contracts import ComponentManifest, Task, now

GAPS_KEY = "skills.gaps"
JOURNAL_FILE = "skill_journal.jsonl"
QUALIFICATION_PREFIX = "skills.qualification."
INSTALL = "Install and test {id}"
NOT_NOW = "Not now"
_LOCK = threading.Lock()


class Acquisition(BaseModel):
    """A known way to get skills the factory does not have."""

    id: str
    title: str
    provides: list[str]
    summary: str = ""
    by_hand: list[str] = []  # what a person has to install or start first
    manifest: ComponentManifest
    # Qualification of the acquisition itself.  These are claims about the source,
    # not observed component performance.
    local: bool = True
    cost: str = "free"  # free, paid, unknown
    license: str = ""


def load_acquisitions(home: str | Path | None) -> dict[str, Acquisition]:
    folders: list[Any] = [pkg_resources.files("usine") / "acquisitions"]
    if home:
        folders.append(Path(home) / "acquisitions")
    out: dict[str, Acquisition] = {}
    for folder in folders:
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir(), key=lambda x: x.name):
            if not f.name.endswith(".toml"):
                continue
            try:
                a = Acquisition.model_validate(tomllib.loads(f.read_text(encoding="utf-8-sig")))
            except (OSError, ValueError, ValidationError):
                continue
            out[a.id] = a
    return out


# ------------------------------------------------------------------ the catalogue


def _provider(registry: Any, stats: dict[tuple[str, str], Any], cid: str, skill: str, probe: bool = True) -> dict[str, Any]:
    m = registry.components[cid]
    # MCP adapters start a server: on a page's path we only read the last known state and the
    # background refresh does the probing (galaxy.build).
    av = registry.availability(cid, allow_probe=probe)
    s = stats.get((cid, skill))
    enabled = registry.is_enabled(cid)
    discovery = registry.store.meta_get(f"skills.discovery.{cid}", {}) or {}
    found = next((x for x in discovery.get("skills", []) if x.get("name") == skill), {})
    return {
        "component": cid,
        "kind": str(m.kind),
        "origin": found.get("origin", "usine" if cid.startswith("builtin.") else ("MCP" if m.kind == "mcp_server" else "composant")),
        "discovery_state": found.get("status", "installed"),
        "evidence": found.get("evidence", "declared in component manifest"),
        "usable": enabled and av.ok,
        "why_not": "" if enabled and av.ok else ("disabled" if not enabled else av.detail),
        "needs": {
            "adapter": m.execution.adapter,
            "dependencies": m.dependencies,
            "gpu_vram_mb": m.requirements.gpu_vram_mb,
            "exclusive": m.requirements.exclusive,
            "network": m.requirements.network,
        },
        "resume": m.resume,
        "runs": s.runs if s else 0,
        "successes": s.successes if s else 0,
        "last_error": s.last_error if s else "",
        "qualification": registry.store.meta_get(QUALIFICATION_PREFIX + cid, {}) or {},
    }


def catalogue(registry: Any, store: Any, recipes: dict[str, dict[str, Any]], home: str | Path | None, probe: bool = True) -> dict[str, Any]:
    stats = {(s.component_id, s.capability): s for s in store.all_stats()}
    sources = load_acquisitions(home)
    skills: dict[str, dict[str, Any]] = {}
    for cid, m in sorted(registry.components.items()):
        for c in m.capabilities:
            e = skills.setdefault(c.name, {"description": c.description, "providers": []})
            e["description"] = e["description"] or c.description
            e["providers"].append(_provider(registry, stats, cid, c.name, probe))
    wanted = {t["capability"] for r in recipes.values() for t in r["tasks"]}
    for name in wanted | set(_gaps(store)) | {p for a in sources.values() for p in a.provides}:
        skills.setdefault(name, {"description": "", "providers": []})
    for name, e in skills.items():
        usable = any(p["usable"] for p in e["providers"])
        e["state"] = "ready" if usable else ("unavailable" if e["providers"] else "missing")
        e["sources"] = [] if usable else [a.id for a in sources.values() if name in a.provides]
    know_how = []
    for rid, r in sorted(recipes.items()):
        needs = sorted({t["capability"] for t in r["tasks"]})
        lacking = [n for n in needs if skills[n]["state"] != "ready"]
        know_how.append({"id": rid, "title": r.get("title", rid), "needs": needs, "ready": not lacking, "lacking": lacking})
    native = []
    for name, entry in sorted(skills.items()):
        native_providers = [p for p in entry["providers"] if p.get("origin") == "usine"]
        if native_providers:
            native.append({"id": name, "name": name, "origin": "usine", "state": entry["state"],
                           "providers": [p["component"] for p in native_providers],
                           "evidence": [p["evidence"] for p in native_providers]})
    return {"skills": dict(sorted(skills.items())), "native": native, "know_how": know_how, "gaps": _gaps(store)}


# ------------------------------------------------------------------ gaps and acquisition


def _gaps(store: Any) -> dict[str, dict[str, Any]]:
    return store.meta_get(GAPS_KEY, {}) or {}


def note_gap(engine: Any, registry: Any, home: str | Path | None, task: Task, reasons: list[str]) -> None:
    """A step cannot start: nobody gives this skill. Remembered once per ticket; the owner is asked when a source is
    known."""
    with _LOCK:
        gaps = _gaps(engine.store)
        gap = gaps.setdefault(task.capability, {"first_seen": now().isoformat(), "tickets": [], "reasons": []})
        if task.ticket_id in gap["tickets"]:
            return
        # 23/12: the list was cut to the last 20, so from the 21st pending ticket each one was forgotten and signalled again
        # at every turn (99 378 of 140 402 events). Membership must stay complete; only the display is short (web/status).
        gap["tickets"] = [*gap["tickets"], task.ticket_id]
        gap["reasons"] = reasons[:5]
        # Keep the executable request with the gap.  This is consumed by discovery
        # and acquisition; it is deliberately not a documentation-only note.
        gap["request"] = {
            "capability": task.capability,
            "inputs": task.contract.get("inputs", {}) if task.contract else {},
            "outputs": task.contract.get("outputs", {}) if task.contract else {},
            "resources": task.requirements.model_dump(mode="json"),
            "success": task.contract.get("quality", {}) if task.contract else {},
        }
        engine.store.meta_set(GAPS_KEY, gaps)
    why = "; ".join(reasons) or "no component gives it"
    request = _gaps(engine.store).get(task.capability, {}).get("request", {})
    engine.bus.emit(
        "skill.gap",
        f"missing skill {task.capability}: {why}",
        ticket_id=task.ticket_id,
        task_id=task.id,
        data={"request": request, "reasons": reasons[:5]},
    )
    sources = discover(home, task.capability, registry=registry, task=task)
    if not sources:
        return
    source = sources[0]["source"]
    steps = "".join(f"\n- {s}" for s in source.by_hand)
    options = [INSTALL.format(id=row["source"].id) for row in sources]
    options.append(NOT_NOW)
    engine.open_decision(
        task.ticket_id,
        f"I cannot do “{task.capability}” ({why}). Candidates were evaluated; {source.title} is the best compatible source. {source.summary}"
        + (f"\nTo do by hand first:{steps}" if steps else ""),
        options,
        recommended=0,
        task_id=task.id,
    )


def acquirable(home: str | Path | None, catalogue: dict[str, Any]) -> dict[str, Any]:
    """The catalogue of the planner, plus the skills a known source would give: a plan may name them, the step then
    opens the question to the owner instead of being replaced by something the factory can already do."""
    out = dict(catalogue)
    for a in load_acquisitions(home).values():
        for name in a.provides:
            out.setdefault(name, {"description": f"{a.title} (not installed yet: the owner will be asked)", "components": []})
    return out


def draft_from_mcp(home: str | Path, source_id: str, title: str, command: list[str], skills: dict[str, str]) -> Path:
    """Discover what an MCP server offers and keep it as a known source. skills: {skill: tool name of the server}."""
    from .adapters.mcp import McpSession

    with McpSession(command, timeout=60) as session:  # entering the session initializes it
        tools = {t["name"]: t for t in session.list_tools()}
    missing = [t for t in skills.values() if t not in tools]
    if missing:
        raise ValueError(f"the server has no tool {', '.join(missing)}; it offers: {', '.join(sorted(tools))}")
    manifest = ComponentManifest(
        id=source_id,
        kind="mcp_server",
        capabilities=[
            {"name": s, "description": str(tools[t].get("description") or "")[:300], "inputs": tools[t].get("inputSchema") or {}}
            for s, t in skills.items()
        ],
        execution={"adapter": "mcp", "config": {"command": command, "tools": skills}},
    )
    source = Acquisition(id=source_id, title=title, provides=sorted(skills), summary=f"MCP server: {command[0]}", manifest=manifest)
    folder = Path(home) / "acquisitions"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"id = {json.dumps(source.id)}", f"title = {json.dumps(title, ensure_ascii=False)}", f"provides = {json.dumps(source.provides)}"]
    lines.append(f"summary = {json.dumps(source.summary)}")
    file = folder / f"{source_id}.toml"
    file.write_text("\n".join(lines) + "\n" + _toml_table("manifest", manifest.model_dump(mode="json", exclude_defaults=True)), encoding="utf-8")
    return file


def _toml_table(name: str, value: Any) -> str:
    """The manifest as one inline TOML value (tool schemas are free-form: nested tables would be fragile)."""

    def inline(v: Any) -> str:
        if isinstance(v, dict):
            return "{ " + ", ".join(f"{json.dumps(k)} = {inline(x)}" for k, x in v.items() if x is not None) + " }"
        if isinstance(v, list):
            return "[" + ", ".join(inline(x) for x in v if x is not None) + "]"
        return json.dumps(v)

    return f"{name} = {inline(value)}\n"


def asked_to_install(task: Task, home: str | Path | None) -> Acquisition | None:
    """The acquisition the owner accepted on this step, if any."""
    labels = {d.get("label") for d in task.params.get("decisions", [])}
    return next((a for a in load_acquisitions(home).values() if INSTALL.format(id=a.id) in labels), None)


def discover(home: str | Path | None, capability: str, *, registry: Any | None = None, task: Task | None = None) -> list[dict[str, Any]]:
    """Return compatible acquisition sources, with explicit rejection reasons.

    Discovery is intentionally generic: sources describe their own manifest and
    no provider (MCP, CLI, HTTP, etc.) is special-cased here.
    """
    import sys

    rows = []
    for source in load_acquisitions(home).values():
        if capability not in source.provides or (registry is not None and source.manifest.id in registry.components):
            continue
        reasons: list[str] = []
        if source.manifest.platforms and sys.platform not in source.manifest.platforms:
            reasons.append(f"platform {sys.platform} not supported")
        if source.cost.lower() not in {"free", "gratuit", ""}:
            reasons.append(f"cost is {source.cost}; approval required")
        if not source.local and source.manifest.requirements.network is False:
            reasons.append("source is not local")
        if task is not None:
            req = task.requirements.merge(source.manifest.requirements)
            if req.gpu_vram_mb > 0 and registry is not None:
                available = getattr(getattr(registry, "resources", None), "gpu_vram_mb", 0)
                if available and available < req.gpu_vram_mb:
                    reasons.append(f"requires {req.gpu_vram_mb} MB GPU VRAM")
        if not reasons:
            rows.append({"source": source, "reasons": [], "compatible": True})
    return rows


def discover_web(capability: str, home: str | Path | None, settings: Any = None) -> dict[str, Any]:
    """Capability Engine (P0 recherche): find web sources for a missing capability with the factory's own
    web tools. Returns the capability_resolver report (candidates with license/cost signals + a report).
    The real licence of a candidate must still be read before integration — this is reconnaissance only."""
    from . import capability_resolver, websearch

    if not capability or not home or settings is None:
        return {"capability": capability, "candidates": [], "report": ""}
    cfg = getattr(settings, "websearch", None)
    if cfg is None or not getattr(cfg, "enabled", False):
        return {"capability": capability, "candidates": [], "report": "websearch désactivé"}
    tools = websearch.WebTools(Path(home), "capability", websearch.WebPolicy.from_config(cfg), who="capability-resolver")
    return capability_resolver.web_discover(capability, tools.web_search)


def install(registry: Any, home: str | Path, source: Acquisition) -> tuple[bool, str]:
    """Add the provider, test it (the availability check of its adapter), keep it only if the test passes."""
    if source.manifest.id in registry.components:
        return True, "already installed"
    if source.cost.lower() not in {"free", "gratuit", ""}:
        return False, f"installation requires approval for cost: {source.cost}"
    folder = Path(home) / "components"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{source.id}.json"
    file.write_text(source.manifest.model_dump_json(indent=1, exclude_defaults=True), encoding="utf-8")
    registry.register(source.manifest, source=str(file))
    av = registry.availability(source.manifest.id, force=True)
    if av.ok:
        registry.store.meta_set(
            QUALIFICATION_PREFIX + source.manifest.id,
            {
                "state": "tested",
                "method": "adapter.check",
                "passed": True,
                "detail": av.detail,
                "at": now().isoformat(),
            },
        )
        return True, av.detail
    file.unlink(missing_ok=True)
    registry.unregister(source.manifest.id)
    return False, av.detail


def record_qualification(registry: Any, component_id: str, *, passed: bool, method: str, detail: str, metrics: dict[str, float] | None = None) -> None:
    """Persist observed qualification without pretending it is production mastery."""
    registry.store.meta_set(
        QUALIFICATION_PREFIX + component_id,
        {
            "state": "tested" if passed else "failed",
            "method": method,
            "passed": passed,
            "detail": detail[:500],
            "metrics": metrics or {},
            "at": now().isoformat(),
        },
    )


def forget_gap(store: Any, skill: str) -> None:
    with _LOCK:
        gaps = _gaps(store)
        if gaps.pop(skill, None) is not None:
            store.meta_set(GAPS_KEY, gaps)


# ------------------------------------------------------------------ what was learnt


def remember(home: str | Path, skill: str, component: str, ok: bool, detail: str = "", goal: str = "") -> None:
    """Best effort: the journal never fails a run."""
    row = {"at": now().isoformat(), "skill": skill, "component": component, "ok": ok, "detail": detail[:300], "goal": goal[:160]}
    try:
        with _LOCK, open(Path(home) / JOURNAL_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def journal(home: str | Path, limit: int = 500) -> list[dict[str, Any]]:
    try:
        lines = (Path(home) / JOURNAL_FILE).read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def experience(home: str | Path, skills: Iterable[str], per_skill: int = 2) -> str:
    """The latest failures of the skills a plan may use, for the planner's prompt. Empty when there is none."""
    wanted = set(skills)
    seen: dict[str, list[str]] = {}
    for row in reversed(journal(home)):
        name = row.get("skill")
        if name not in wanted or row.get("ok"):
            continue
        lines = seen.setdefault(name, [])
        text = f"- {name} ({row.get('component')}): {row.get('detail')}"
        if len(lines) < per_skill and text not in lines:
            lines.append(text)
    return "\n".join(line for name in sorted(seen) for line in seen[name])


def capability_metadata_audit(registry: Any) -> dict[str, Any]:
    """CAT-001: measure how many capabilities lack the metadata needed to plan reliably."""
    rows: list[dict[str, Any]] = []
    for component_id, manifest in getattr(registry, "components", {}).items():
        for cap in getattr(manifest, "capabilities", []) or []:
            missing: list[str] = []
            if not str(getattr(cap, "description", "") or "").strip():
                missing.append("description")
            if not getattr(cap, "inputs", None):
                missing.append("inputs")
            if not getattr(cap, "outputs", None):
                missing.append("outputs")
            if not getattr(cap, "dependencies", None) and not getattr(manifest, "dependencies", None):
                missing.append("dependencies")
            if not getattr(cap, "constraints", None):
                missing.append("constraints")
            rows.append({"component": str(component_id), "capability": str(getattr(cap, "name", "") or ""),
                         "missing": missing, "component_description": bool(str(getattr(manifest, "description", "") or "").strip())})
    incomplete = [r for r in rows if r["missing"] or not r["component_description"]]
    return {"total": len(rows), "complete": len(rows) - len(incomplete), "incomplete": incomplete}
