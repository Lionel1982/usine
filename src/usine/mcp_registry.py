"""MCP connectors in the central registry: discover, connect, verify, refresh.

A configured MCP server is a component with kind "mcp_server" and the "mcp" adapter. This module
introspects it over the real protocol (initialize + tools/list), records the tools it exposes and
turns every tool that is not already mapped to a skill into a normalised capability of the
component ("mcp.<server>.<tool>"). The capability therefore lives in the component registry, is
listed by skills.catalogue() and reaches the Planner and the agents like any other skill: nothing
in the dashboard has a separate hard-coded catalogue.

State is always explicit: a tool can be detected by introspection without being configured, a
configured skill can be unavailable because its server is down, and a tested server is only
"available" after its adapter check really passed.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.mcp import open_session
from .contracts import CapabilitySpec, ComponentManifest, now

INTROSPECTION_PREFIX = "mcp.introspection."  # component id -> record of the last tools/list
AUTO_SKILLS_KEY = "mcp.auto_skills"  # component id -> capabilities added by discovery (persisted)
TTL_S = 300.0
_TIMEOUT_S = 25.0
_SKILL_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")


def _slug(value: str, default: str = "x") -> str:
    return re.sub(r"[^a-z0-9_]+", "_", str(value or "").lower()).strip("_") or default


def auto_skill_name(component_id: str, tool: str) -> str:
    """Normalised capability name for a discovered MCP tool: mcp.<server>.<tool>."""
    short = component_id[4:] if component_id.startswith("mcp.") else component_id
    return f"mcp.{_slug(short, 'serveur')}.{_slug(tool, 'outil')}"


def _record_ok(record: dict[str, Any] | None) -> bool:
    return bool(record and record.get("ok"))


def _fresh(record: dict[str, Any] | None, ttl: float = TTL_S) -> bool:
    if not record or not record.get("at"):
        return False
    try:
        at = datetime.fromisoformat(str(record["at"]))
    except ValueError:
        return False
    return (now() - at).total_seconds() < ttl


def introspection(store: Any, component_id: str) -> dict[str, Any]:
    return store.meta_get(INTROSPECTION_PREFIX + component_id, {}) or {}


def _tools_from(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for t in raw or []:
        if not isinstance(t, dict) or not str(t.get("name") or "").strip():
            continue
        schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
        out.append(
            {
                "name": str(t["name"]).strip(),
                "description": str(t.get("description") or "").strip()[:1200],
                "inputSchema": schema,
            }
        )
    return sorted(out, key=lambda x: x["name"].lower())


def introspect(manifest: ComponentManifest, timeout: float = _TIMEOUT_S) -> dict[str, Any]:
    """Start the server, speak MCP, list its tools. Never raises: failures are recorded."""
    cfg = manifest.execution.config or {}
    record: dict[str, Any] = {"component": manifest.id, "at": now().isoformat(), "ok": False, "error": "", "tools": [], "server": {}, "stale": False}
    if not (cfg.get("command") or cfg.get("url")):
        record["error"] = "no command or url configured"
        return record
    session: Any = None
    try:
        session = open_session(cfg, timeout=timeout)
        init = session.initialize() or {}
        tools = session.list_tools()
        server = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
        record.update(
            ok=True,
            tools=_tools_from(tools),
            server={
                "name": str(server.get("name") or manifest.name or manifest.id),
                "version": str(server.get("version") or ""),
                "protocol": str(init.get("protocolVersion") or ""),
                "capabilities": sorted((init.get("capabilities") or {}).keys()) if isinstance(init.get("capabilities"), dict) else [],
                "client": f"usine {__version__}",
                "transport": "http" if cfg.get("url") and not cfg.get("command") else "stdio",
            },
        )
    except Exception as e:  # a broken server is a state of the connector, not a crash of the dashboard
        record["error"] = str(e)[:600] or type(e).__name__
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
    return record


def _auto_specs(manifest: ComponentManifest, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The capabilities auto-added for the tools this manifest does not map explicitly."""
    cfg_tools = dict((manifest.execution.config or {}).get("tools") or {})
    explicitly_mapped = set(cfg_tools.values())
    existing = {c.name for c in manifest.capabilities}
    out: list[dict[str, Any]] = []
    for t in tools:
        name = t["name"]
        if name in explicitly_mapped or name in existing:
            continue
        skill = auto_skill_name(manifest.id, name)
        if skill in existing or any(x["name"] == skill for x in out):
            continue
        out.append(
            {
                "name": skill,
                "tool": name,
                "description": (t.get("description") or f"Outil MCP « {name} » exposé par {manifest.name or manifest.id}")[:800],
                "inputs": t.get("inputSchema") or {},
            }
        )
    return out


def _apply_auto(manifest: ComponentManifest, store: Any, tools: list[dict[str, Any]]) -> None:
    """Add the auto capabilities to the live manifest, drop the ones whose tool disappeared, persist."""
    all_auto = store.meta_get(AUTO_SKILLS_KEY, {}) or {}
    previous = list((all_auto.get(manifest.id) or {}).get("skills") or [])
    prev_names = {s["name"] for s in previous}
    cfg = dict(manifest.execution.config or {})
    cfg_tools = dict(cfg.get("tools") or {})
    for name in prev_names:
        cfg_tools.pop(name, None)
    base_caps = [c for c in manifest.capabilities if c.name not in prev_names]
    base = manifest.model_copy(update={"capabilities": base_caps, "execution": manifest.execution.model_copy(update={"config": {**cfg, "tools": cfg_tools}})})
    new_auto = _auto_specs(base, tools)
    caps = list(base.capabilities)
    for s in new_auto:
        caps.append(CapabilitySpec(name=s["name"], description=s.get("description") or "", inputs=s.get("inputs") or {}))
        cfg_tools[s["name"]] = s["tool"]
    manifest.capabilities = caps
    manifest.execution.config = {**cfg, "tools": cfg_tools}
    all_auto[manifest.id] = {"at": now().isoformat(), "skills": new_auto}
    store.meta_set(AUTO_SKILLS_KEY, all_auto)


def restore(registry: Any, store: Any) -> None:
    """After loading the manifests: put back the auto-discovered capabilities saved in the DB."""
    all_auto = store.meta_get(AUTO_SKILLS_KEY, {}) or {}
    for cid, data in all_auto.items():
        manifest = registry.components.get(cid)
        if manifest is None or manifest.kind != "mcp_server":
            continue
        cfg = dict(manifest.execution.config or {})
        cfg_tools = dict(cfg.get("tools") or {})
        existing = {c.name for c in manifest.capabilities}
        changed = False
        caps = list(manifest.capabilities)
        for s in data.get("skills") or []:
            if s["name"] not in existing:
                caps.append(CapabilitySpec(name=s["name"], description=s.get("description") or "", inputs=s.get("inputs") or {}))
                existing.add(s["name"])
                changed = True
            if s["name"] not in cfg_tools:
                cfg_tools[s["name"]] = s["tool"]
                changed = True
        if changed:
            manifest.capabilities = caps
            manifest.execution.config = {**cfg, "tools": cfg_tools}


def _mapping(manifest: ComponentManifest, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """skill -> tool mappings that are real: the tool exists in the introspection and the skill in the manifest."""
    names = {c.name for c in manifest.capabilities}
    present = {t["name"] for t in tools}
    return [
        {"skill": skill, "tool": tool, "present": tool in present}
        for skill, tool in sorted(((manifest.execution.config or {}).get("tools") or {}).items())
        if skill in names
    ]


def refresh_component(registry: Any, store: Any, settings: Any, cid: str, force: bool = True, timeout: float = _TIMEOUT_S) -> dict[str, Any]:
    """Introspect one MCP server and update its skills + availability in the registry."""
    manifest = registry.components.get(cid)
    if manifest is None or manifest.kind != "mcp_server":
        raise KeyError(cid)
    previous = introspection(store, cid)
    if not force and _fresh(previous):
        return previous
    record = introspect(manifest, timeout=timeout)
    if record["ok"]:
        _apply_auto(manifest, store, record["tools"])
        try:
            from . import discovery

            discovery.discover_component(manifest, settings, store)
        except Exception:
            pass
        av = registry.availability(cid, force=True)
        _qualify(registry, cid, av.ok, "mcp.tools/list", av.detail)
        record["availability"] = {"ok": av.ok, "detail": av.detail}
    else:
        # keep the last known tools so the galaxy still shows what the connector exposed, flagged stale
        record["tools"] = previous.get("tools") or []
        record["server"] = previous.get("server") or {}
        record["stale"] = bool(record["tools"])
        registry.mark_unavailable(cid, f"MCP: {record['error']}")
        _qualify(registry, cid, False, "mcp.tools/list", record["error"])
        record["availability"] = {"ok": False, "detail": f"MCP: {record['error']}"}
    store.meta_set(INTROSPECTION_PREFIX + cid, record)
    return record


def _qualify(registry: Any, cid: str, passed: bool, method: str, detail: str) -> None:
    from . import skills

    try:
        skills.record_qualification(registry, cid, passed=passed, method=method, detail=detail or "")
    except Exception:
        pass


def refresh_all(registry: Any, store: Any, settings: Any, force: bool = False, timeout: float = _TIMEOUT_S) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for cid, manifest in sorted(registry.components.items()):
        if manifest.kind != "mcp_server":
            continue
        try:
            out[cid] = refresh_component(registry, store, settings, cid, force=force, timeout=timeout)
        except Exception as e:  # never let one connector hide the others
            out[cid] = {"component": cid, "ok": False, "error": str(e)[:400], "tools": [], "at": now().isoformat()}
    return out


def stale_components(registry: Any, store: Any) -> list[str]:
    """Les serveurs MCP dont la dernière introspection est absente ou plus vieille que le TTL.

    Sert à décider, sans lancer de sous-processus, si une lecture en arrière-plan est nécessaire."""
    out: list[str] = []
    for cid, manifest in sorted(registry.components.items()):
        if manifest.kind != "mcp_server":
            continue
        if not _fresh(introspection(store, cid)):
            out.append(cid)
    return out


# ------------------------------------------------------------------ connecting / disconnecting a server


def _parse_command(command: Any) -> list[str]:
    if isinstance(command, str):
        return [p.strip("\"'") for p in re.findall(r'"[^"]*"|\'[^\']*\'|\S+', command) if p.strip("\"'")]
    if isinstance(command, list) and all(isinstance(x, str) for x in command):
        return [x for x in (s.strip() for s in command) if x]
    return []


def _normalise_id(raw: Any, title: str) -> str:
    candidate = str(raw or "").strip().lower()
    if not candidate:
        plain = "".join(ch for ch in _slug(title, "serveur").replace("_", "-") if ch.isalnum() or ch in "-.").strip("-.")
        candidate = f"mcp.{plain or 'serveur'}"
    if not candidate.startswith("mcp."):
        candidate = "mcp." + _slug(candidate, "serveur").replace("_", ".")
    if not re.match(r"^mcp[a-z0-9_.:/-]*$", candidate):
        raise ValueError("identifiant de connecteur invalide : utilise des minuscules, chiffres, points et tirets (ex. mcp.musique)")
    return candidate


def _manifest_from(settings: Any, sid: str, title: str, description: str, base_config: dict[str, Any], tools: list[dict[str, Any]], mapping: dict[str, str]) -> tuple[ComponentManifest, list[dict[str, Any]]]:
    """Build the manifest and the auto-skill list for a freshly introspected server."""
    present = {t["name"] for t in tools}
    if not present:
        raise ValueError("ce serveur MCP n'expose aucun outil (tools/list est vide)")
    bad = sorted(set(mapping.values()) - present)
    if bad:
        raise ValueError(f"outil(s) inconnu(s) dans la correspondance : {', '.join(bad)}. Outils du serveur : {', '.join(sorted(present))}")
    bad_names = sorted(s for s in mapping if not _SKILL_RE.match(s))
    if bad_names:
        raise ValueError(f"nom(s) de compétence invalides : {', '.join(bad_names)} (minuscules, chiffres, points ; ex. media.musique)")
    caps: list[dict[str, Any]] = []
    cfg_tools: dict[str, str] = {}
    auto: list[dict[str, Any]] = []
    by_name = {t["name"]: t for t in tools}
    for skill, tool in sorted(mapping.items()):
        t = by_name[tool]
        caps.append({"name": skill, "description": (t.get("description") or f"Outil MCP {tool}")[:800], "inputs": t.get("inputSchema") or {}})
        cfg_tools[skill] = tool
    mapped_tools = set(mapping.values())
    for t in tools:
        if t["name"] in mapped_tools:
            continue
        skill = auto_skill_name(sid, t["name"])
        if any(c["name"] == skill for c in caps):
            continue
        caps.append({"name": skill, "description": (t.get("description") or f"Outil MCP « {t['name']} »")[:800], "inputs": t.get("inputSchema") or {}})
        cfg_tools[skill] = t["name"]
        auto.append({"name": skill, "tool": t["name"], "description": (t.get("description") or "")[:800], "inputs": t.get("inputSchema") or {}})
    if not caps:
        raise ValueError("aucune compétence à enregistrer pour ce serveur")
    config: dict[str, Any] = {**base_config, "tools": cfg_tools}
    manifest = ComponentManifest.model_validate(
        {
            "id": sid,
            "name": title,
            "kind": "mcp_server",
            "description": description,
            "capabilities": caps,
            "execution": {"adapter": "mcp", "config": config, "timeout_s": 900},
        }
    )
    return manifest, auto


def add_server(registry: Any, store: Any, settings: Any, body: dict[str, Any]) -> dict[str, Any]:
    """Connect an MCP server explicitly configured by the owner: introspect, register, verify."""
    title = str(body.get("name") or "").strip()[:120]
    if not title:
        raise ValueError("donne un nom au connecteur MCP")
    sid = _normalise_id(body.get("id"), title)
    if sid in registry.components:
        raise ValueError(f"un composant « {sid} » existe déjà dans le registre")
    url = str(body.get("url") or "").strip()
    base_config: dict[str, Any]
    if url:
        if not re.match(r"^https?://", url):
            raise ValueError("adresse du serveur MCP invalide : elle doit commencer par http:// ou https://")
        headers = body.get("headers") or {}
        if not isinstance(headers, dict):
            raise ValueError("headers doit être un objet {NOM: valeur}")
        base_config = {"url": url}
        if headers:
            base_config["headers"] = {str(k): str(v) for k, v in headers.items()}
        if str(body.get("token_env") or "").strip():
            base_config["token_env"] = str(body["token_env"]).strip()
    else:
        command = _parse_command(body.get("command"))
        if not command:
            raise ValueError("commande du serveur MCP manquante (une liste d'arguments, ex. [\"python\", \"serveur.py\"]) ou adresse url")
        exe = command[0]
        if not (Path(exe).is_file() or shutil.which(exe)):
            raise ValueError(f"programme introuvable : {exe}")
        env_raw = body.get("env") or {}
        if not isinstance(env_raw, dict):
            raise ValueError("env doit être un objet {NOM: valeur}")
        env = {str(k): str(v) for k, v in env_raw.items() if str(k).strip()}
        cwd = str(body.get("cwd") or "").strip()
        if cwd and not Path(cwd).is_dir():
            raise ValueError(f"dossier de travail introuvable : {cwd}")
        base_config = {"command": command}
        if env:
            base_config["env"] = env
        if cwd:
            base_config["cwd"] = cwd
    mapping_raw = body.get("tools") or {}
    if not isinstance(mapping_raw, dict):
        raise ValueError("tools doit être un objet {compétence: outil}")
    mapping = {str(k).strip(): str(v).strip() for k, v in mapping_raw.items() if str(k).strip() and str(v).strip()}

    probe_manifest = ComponentManifest.model_validate(
        {"id": sid, "name": title, "kind": "mcp_server", "capabilities": [{"name": "probe.placeholder"}],
         "execution": {"adapter": "mcp", "config": dict(base_config)}}
    )
    probe = introspect(probe_manifest)
    if not probe.get("ok"):
        raise ValueError(f"connexion MCP impossible : {probe.get('error') or 'erreur inconnue'}")
    manifest, auto = _manifest_from(settings, sid, title, str(body.get("description") or "").strip()[:600], base_config, probe["tools"], mapping)

    folder = Path(settings.home) / "components"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{sid}.json"
    file.write_text(manifest.model_dump_json(indent=1, exclude_defaults=True), encoding="utf-8")
    registry.register(manifest, source=str(file))
    # The auto-created capabilities are part of the manifest file too; remember which ones so a refresh can retire them.
    all_auto = store.meta_get(AUTO_SKILLS_KEY, {}) or {}
    all_auto[sid] = {"at": now().isoformat(), "skills": auto}
    store.meta_set(AUTO_SKILLS_KEY, all_auto)
    record = refresh_component(registry, store, settings, sid, force=True)
    if not record.get("ok"):
        # the first probe succeeded but the second one failed: keep the connector (configuration is explicit) but say it
        registry.mark_unavailable(sid, f"MCP: {record.get('error')}")
    return {"id": sid, "connector": registry.components[sid].model_dump(mode="json"), "introspection": introspection(store, sid)}


def remove_server(registry: Any, store: Any, settings: Any, sid: str) -> dict[str, Any]:
    """Forget a connector created from the dashboard (only its own JSON manifest under home/components)."""
    manifest = registry.components.get(sid)
    if manifest is None or manifest.kind != "mcp_server":
        raise KeyError(sid)
    source = registry.sources.get(sid) or ""
    folder = (Path(settings.home) / "components").resolve()
    try:
        inside = Path(source).resolve().is_relative_to(folder)
    except (OSError, ValueError):
        inside = False
    if not inside or Path(source).suffix.lower() != ".json":
        raise ValueError("ce connecteur est déclaré à la main (manifeste d'origine) : désactive-le depuis la liste des composants")
    Path(source).unlink(missing_ok=True)
    registry.unregister(sid)
    for key in (INTROSPECTION_PREFIX + sid,):
        store.meta_set(key, None)
    all_auto = store.meta_get(AUTO_SKILLS_KEY, {}) or {}
    all_auto.pop(sid, None)
    store.meta_set(AUTO_SKILLS_KEY, all_auto)
    return {"removed": sid}
