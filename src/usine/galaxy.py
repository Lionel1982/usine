"""The Galaxy: a visual, always-true map of the skills registry and its connectors.

Everything shown here comes from the central registry: components (connectors) declare skills,
MCP servers are introspected to list their tools, and skills.catalogue() gives the live state
(ready / unavailable / missing) with observed runs. No parallel catalogue is maintained: adding a
component or connecting an MCP server enriches the registry and the Galaxy follows.

The graph is organised in constellations, one per provider environment. Edges are only real
relations:
  environment -> skill        the environment has at least one provider component for that skill
  environment -> connector    an MCP server belongs to the MCP constellation
  connector   -> tool         the MCP server exposes (or declared) this tool
  tool        -> skill        the connector's mapping uses this tool for that skill
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import mcp_registry, skills
from .capability_search import category_of
from .contracts import now

# A constellation is a family of providers, as the owner reads it. Order is display order.
ENVIRONMENTS: list[dict[str, str]] = [
    {"id": "local-ai", "name": "LOCAL AI", "title": "Local AI", "color": "#4fd1c5",
     "description": "Compétences natives et traitements locaux de l’Usine : données, livraison, assemblage."},
    {"id": "ollama", "name": "OLLAMA", "title": "Ollama", "color": "#86efac",
     "description": "Modèles IA locaux : planification, rédaction, génération et réparation de code, revue."},
    {"id": "comfyui", "name": "COMFYUI", "title": "ComfyUI", "color": "#c084fc",
     "description": "Génération et traitement d’images, de vidéos et de modèles 3D par workflows ComfyUI."},
    {"id": "blender", "name": "BLENDER", "title": "Blender", "color": "#fb923c",
     "description": "Rendu et inspection visuelle de modèles 3D existants avec Blender."},
    {"id": "web", "name": "WEB", "title": "Web", "color": "#60a5fa",
     "description": "Recherche, navigation et collecte d’informations en ligne."},
    {"id": "mcp", "name": "MCP", "title": "Connecteurs MCP", "color": "#fbbf24",
     "description": "Serveurs et connecteurs MCP : leurs outils découverts deviennent des compétences du registre."},
]
ENV_BY_ID = {e["id"]: e for e in ENVIRONMENTS}


def environment_of(manifest: Any) -> str:
    """The family a component belongs to, from what it really is (not from a hand-written list of ids)."""
    cid = str(manifest.id).lower()
    words = f"{cid} {str(manifest.name or '').lower()} {str(manifest.description or '').lower()}"
    if manifest.kind == "mcp_server":
        return "mcp"
    if "comfy" in cid:
        return "comfyui"
    if "3d-renderer" in cid or "blender" in cid or "blender" in words:
        return "blender"
    config = (manifest.execution.config or {}) if manifest.execution else {}
    if manifest.execution and manifest.execution.adapter == "python" and config.get("role"):
        return "ollama"
    return "local-ai"


def _qualification(store: Any, cid: str) -> dict[str, Any]:
    return store.meta_get(f"skills.qualification.{cid}", {}) or {}


def _safe_stats(store: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    try:
        for s in store.all_stats():
            row = out.setdefault(s.component_id, {"runs": 0, "successes": 0})
            row["runs"] += s.runs
            row["successes"] += s.successes
    except Exception:
        pass
    return out


def _schema_fields(schema: Any) -> list[str]:
    if not isinstance(schema, dict):
        return []
    props = schema.get("properties")
    return sorted(props.keys()) if isinstance(props, dict) else []


def build(registry: Any, store: Any, settings: Any, *, force_refresh: bool = False, refresh_mcp: bool = True) -> dict[str, Any]:
    """Assemble the Galaxy from the registry, after refreshing configured MCP servers (TTL unless forced)."""
    if refresh_mcp:
        mcp_registry.refresh_all(registry, store, settings, force=force_refresh)

    from .builtins.planner import load_recipes

    cat = skills.catalogue(registry, store, load_recipes(settings), settings.home, probe=False)
    comps = registry.describe()
    stats = _safe_stats(store)

    # ------------------------------------------------------------ connectors (components)
    connectors: list[dict[str, Any]] = []
    for c in comps:
        cid = c["id"]
        m = registry.components.get(cid)
        if m is None:
            continue
        env = environment_of(m)
        qual = _qualification(store, cid)
        usable = bool(c.get("enabled") and c.get("available"))
        st = stats.get(cid, {"runs": 0, "successes": 0})
        state = "available" if usable else ("disabled" if not c.get("enabled") else ("unavailable" if c.get("available") is False else "not_checked"))
        removable = False
        try:
            src = Path(str(c.get("source") or "")).resolve()
            removable = m.kind == "mcp_server" and src.suffix.lower() == ".json" and src.is_relative_to((Path(settings.home) / "components").resolve())
        except (OSError, ValueError):
            removable = False
        conn = {
            "id": cid,
            "name": c.get("name") or cid,
            "description": c.get("description") or "",
            "env": env,
            "kind": str(c.get("kind") or m.kind),
            "enabled": bool(c.get("enabled")),
            "available": c.get("available"),
            "usable": usable,
            "state": state,
            "availability": c.get("availability") or "",
            "origin": {"mcp": "MCP", "comfyui": "ComfyUI", "blender": "Blender"}.get(env, "usine"),
            "adapter": m.execution.adapter,
            "skills": [x.name for x in m.capabilities],
            "runs": st["runs"],
            "successes": st["successes"],
            "qualification": {"state": qual.get("state") or "untested", "passed": bool(qual.get("passed")), "at": qual.get("at") or "", "method": qual.get("method") or "", "detail": (qual.get("detail") or "")[:300]},
            "source": c.get("source") or "",
            "removable": removable,
        }
        if m.kind == "mcp_server":
            rec = mcp_registry.introspection(store, cid)
            cfg = m.execution.config or {}
            conn["mcp"] = {
                "command": [str(x) for x in (cfg.get("command") or [])],
                "url": str(cfg.get("url") or ""),
                "transport": "http" if cfg.get("url") and not cfg.get("command") else "stdio",
                "cwd": str(cfg.get("cwd") or ""),
                "env_keys": sorted((cfg.get("env") or {}).keys()),
                "server": rec.get("server") or {},
                "last_refresh": rec.get("at") or "",
                "ok": rec.get("ok"),
                "error": rec.get("error") or "",
                "stale": bool(rec.get("stale")),
                "tools_count": len(rec.get("tools") or []),
            }
        connectors.append(conn)

    # ------------------------------------------------------------ tools (MCP) and their real mappings
    operational_by_skill = {
        name: {p["component"]: bool(p.get("usable") and (p.get("successes") or 0) > 0 and (p.get("runs") or 0) > 0) for p in entry.get("providers", [])}
        for name, entry in cat["skills"].items()
    }
    tools: list[dict[str, Any]] = []
    for c in comps:
        m = registry.components.get(c["id"])
        if m is None or m.kind != "mcp_server":
            continue
        cid = m.id
        conn = next(x for x in connectors if x["id"] == cid)
        rec = mcp_registry.introspection(store, cid)
        seen_tools = rec.get("tools") or []
        cfg_tools = dict((m.execution.config or {}).get("tools") or {})
        skill_names = {x.name for x in m.capabilities}
        mapping: dict[str, list[str]] = {}
        for skill, tool in cfg_tools.items():
            if skill in skill_names:
                mapping.setdefault(tool, []).append(skill)
        actual = {t["name"] for t in seen_tools}
        names = list(dict.fromkeys([*actual, *mapping.keys()]))
        qual = _qualification(store, cid)
        tested = qual.get("state") == "tested" and bool(qual.get("passed"))
        for name in sorted(names, key=str.lower):
            t = next((x for x in seen_tools if x["name"] == name), None)
            present = t is not None
            linked = sorted(mapping.get(name, []))
            configured = bool(linked)
            available = bool(present and configured and conn["usable"])
            operational = bool(available and any(operational_by_skill.get(skill, {}).get(cid) for skill in linked))
            state = "available" if available else ("missing" if not present else ("configured" if configured else "detected"))
            tools.append(
                {
                    "id": f"{cid}:{name}",
                    "name": name,
                    "server": cid,
                    "server_name": conn["name"],
                    "env": "mcp",
                    "description": (t or {}).get("description") or ("Outil déclaré par le connecteur, absent de la dernière découverte." if not present else ""),
                    "inputs": _schema_fields((t or {}).get("inputSchema") or {}),
                    "skills": linked,
                    "detected": present,
                    "configured": configured,
                    "tested": tested,
                    "available": available,
                    "operational": operational,
                    "lifecycle": {"discovered": present, "installed": True, "tested": tested, "operational": operational},
                    "state": state,
                }
            )

    # ------------------------------------------------------------ skills (the registry's own catalogue)
    skill_rows: list[dict[str, Any]] = []
    for name, entry in cat["skills"].items():
        provs = []
        envs: list[str] = []
        for p in entry.get("providers", []):
            m = registry.components.get(p["component"])
            env = environment_of(m) if m is not None else "local-ai"
            if env not in envs:
                envs.append(env)
            mp = []
            if m is not None and m.kind == "mcp_server":
                mp = [tool for skill, tool in ((m.execution.config or {}).get("tools") or {}).items() if skill == name]
            provs.append({**p, "env": env, "tools": sorted(mp)})
        tool_links = [{"server": p["component"], "tool": t} for p in provs for t in p.get("tools", [])]
        usable = any(p.get("usable") for p in provs)
        tested = any((p.get("qualification") or {}).get("state") == "tested" and (p.get("qualification") or {}).get("passed") for p in provs)
        operational = any(p.get("usable") and (p.get("successes") or 0) > 0 and (p.get("runs") or 0) > 0 for p in provs)
        ready_envs = [e for e in envs if any(p.get("usable") and p.get("env") == e for p in provs)]
        skill_rows.append(
            {
                "id": name,
                "name": name,
                "description": entry.get("description") or "",
                "state": entry.get("state") or ("ready" if usable else "unavailable"),
                "envs": envs,
                "primary_env": (ready_envs or envs or [None])[0],
                "providers": provs,
                "tools": tool_links,
                "sources": entry.get("sources", []),
                "usable": usable,
                "tested": tested,
                "operational": operational,
                "origin": " · ".join(sorted({p.get("origin", "") for p in provs if p.get("origin")})) or "",
                "category": category_of(name),
                "engines": sorted({(p.get("needs") or {}).get("adapter", "") for p in provs} - {""}),
            }
        )
    skill_by = {s["name"]: s for s in skill_rows}

    # ------------------------------------------------------------ constellations
    providers: list[dict[str, Any]] = []
    for e in ENVIRONMENTS:
        conns = [c for c in connectors if c["env"] == e["id"]]
        names = sorted({x for c in conns for x in c["skills"]})
        usable = [c for c in conns if c["usable"]]
        state = "active" if usable else ("unavailable" if conns else "empty")
        providers.append(
            {
                "id": e["id"],
                "name": e["name"],
                "title": e["title"],
                "description": e["description"],
                "color": e["color"],
                "state": state,
                "connectors": [c["id"] for c in conns],
                "connectors_usable": [c["id"] for c in usable],
                "skills": names,
                "skills_ready": sorted({x for c in usable for x in c["skills"]}),
                "servers": [c["id"] for c in conns if c["kind"] == "mcp_server"],
            }
        )

    servers = [
        {
            "id": c["id"],
            "name": c["name"],
            "env": "mcp",
            "state": c["state"],
            "usable": c["usable"],
            "availability": c["availability"],
            "qualification": c["qualification"],
            "tools": sorted(t["name"] for t in tools if t["server"] == c["id"]),
            "skills": c["skills"],
            "mcp": c.get("mcp") or {},
        }
        for c in connectors
        if c["kind"] == "mcp_server"
    ]

    # ------------------------------------------------------------ graph elements (Cytoscape) + relations
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    for p in providers:
        nodes.append({"id": f"env:{p['id']}", "label": p["name"], "role": "provider", "env": p["id"], "state": p["state"], "color": p["color"]})

    for s in skill_rows:
        if not s["envs"]:
            continue  # a gap with no provider at all is listed in the gaps, not drawn as a fake provider
        primary = s["primary_env"] or s["envs"][0]
        nodes.append(
            {
                "id": f"skill:{s['name']}",
                "label": s["name"],
                "role": "skill",
                "env": primary,
                "envs": s["envs"],
                "state": s["state"],
                "colour_env": primary,
                "color": ENV_BY_ID[primary]["color"],
                "usable": s["usable"],
                "tested": s["tested"],
            }
        )
        if "mcp" not in s["envs"]:
            for env in s["envs"]:
                avail = any(p.get("usable") and p.get("env") == env for p in s["providers"])
                edges.append({"id": f"rel:env:{env}->{s['name']}", "source": f"env:{env}", "target": f"skill:{s['name']}", "kind": "provides", "state": "available" if avail else "unavailable"})

    # MCP: environment -> connectors -> tools -> skills
    for c in connectors:
        if c["env"] != "mcp":
            continue
        nodes.append({"id": f"connector:{c['id']}", "label": c["name"], "role": "connector", "env": "mcp", "connector": c["id"], "state": c["state"], "color": ENV_BY_ID["mcp"]["color"]})
        edges.append({"id": f"rel:env:mcp->{c['id']}", "source": "env:mcp", "target": f"connector:{c['id']}", "kind": "hosts", "state": c["state"]})
    for t in tools:
        nodes.append({"id": f"tool:{t['server']}:{t['name']}", "label": t["name"], "role": "tool", "env": "mcp", "connector": t["server"], "tool": t["id"], "state": t["state"], "color": ENV_BY_ID["mcp"]["color"]})
        edges.append({"id": f"rel:tool:{t['id']}", "source": f"connector:{t['server']}", "target": f"tool:{t['server']}:{t['name']}", "kind": "exposes", "state": "available" if t["detected"] else "missing"})
        for skill in t["skills"]:
            if skill in skill_by:
                edges.append({"id": f"rel:implements:{t['id']}->{skill}", "source": f"tool:{t['server']}:{t['name']}", "target": f"skill:{skill}", "kind": "implements", "state": "available" if t["available"] else "unavailable"})

    counts = {
        "providers": len(providers),
        "connectors": len(connectors),
        "connectors_usable": sum(1 for c in connectors if c["usable"]),
        "servers": len(servers),
        "tools": len(tools),
        "tools_available": sum(1 for t in tools if t["available"]),
        "tools_operational": sum(1 for t in tools if t["operational"]),
        "skills": len(skill_rows),
        "skills_ready": sum(1 for s in skill_rows if s["state"] == "ready"),
        "skills_operational": sum(1 for s in skill_rows if s["operational"]),
        "skills_unavailable": sum(1 for s in skill_rows if s["state"] == "unavailable"),
        "skills_missing": sum(1 for s in skill_rows if s["state"] == "missing"),
    }
    return {
        "generated_at": now().isoformat(),
        "providers": providers,
        "connectors": connectors,
        "servers": servers,
        "tools": tools,
        "skills": skill_rows,
        "relations": edges,
        "graph": {"nodes": nodes, "edges": edges},
        "know_how": cat.get("know_how", []),
        "gaps": cat.get("gaps", {}),
        "candidates": _candidates(registry, settings),
        "missions": _missions(store),
        "counts": counts,
    }


def _candidates(registry: Any, settings: Any) -> list[dict[str, Any]]:
    """MCP servers named in known config files and not connected yet (files are read, nothing is started)."""
    try:
        from . import mcp_discovery

        return mcp_discovery.candidates(settings.home, registry)
    except Exception:  # noqa: BLE001 - a broken config file must not hide the galaxy
        return []


def _missions(store: Any) -> list[dict[str, Any]]:
    try:
        from . import missions

        return [{k: m.get(k) for k in ("id", "name", "enabled", "next_at", "daily", "every_s", "runs", "last_ticket", "after")} for m in missions.lst(store)]
    except Exception:  # noqa: BLE001
        return []
