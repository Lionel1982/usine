"""Discover MCP servers already present on the machine, and adopt one when a mission lacks a capability.

Discovery only READS configuration files (nothing is started): the factory's own `<home>/mcp_sources/*.json`
and the MCP configs other tools keep (`mcpServers` objects: Claude Desktop, `.mcp.json`, Cursor, LM Studio).
Adoption (the "auto-extension" of the Capability Engine) is deliberately narrow:

  - a server is adopted alone only when it is LOCAL and already installed: a program that exists on disk, or an
    http(s) address on this machine. Launchers that download code (npx, uvx, pnpm dlx, bunx, docker run, pipx run)
    and servers that need secrets (env values) are never started alone: they are listed, and the owner connects
    them explicitly (`usine mcp connect`).
  - it is introspected through the normal registry (`mcp_registry.add_server`), and kept only when one of its tools
    fits the missing capability (tool search); otherwise it is taken out again and remembered as "no match";
  - a kept server leaves a notice (what, why, source) and `undo` removes it, like any other acquisition (ACQ-001).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import capability_search

SEEN_KEY = "mcp.discovery.nomatch"  # candidate id -> capabilities it was tried for without success
DOWNLOADING_LAUNCHERS = {"npx", "npx.cmd", "uvx", "uvx.exe", "pnpm", "pnpx", "bunx", "docker", "pipx", "deno", "yarn", "npm", "npm.cmd"}


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-") or "serveur"


def config_files(home: str | Path | None) -> list[Path]:
    files: list[Path] = []
    if home:
        files += sorted((Path(home) / "mcp_sources").glob("*.json"))
    appdata = os.environ.get("APPDATA")
    user = Path.home()
    candidates = [
        Path(appdata) / "Claude" / "claude_desktop_config.json" if appdata else None,
        user / ".mcp.json", user / ".cursor" / "mcp.json", user / ".lmstudio" / "mcp.json", Path.cwd() / ".mcp.json",
    ]
    files += [p for p in candidates if p is not None and p.is_file()]
    return files


def _entries(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        return {}
    for key in ("mcpServers", "servers", "mcp_servers"):
        if isinstance(doc.get(key), dict):
            return doc[key]
    return {}


def is_local_installed(cand: dict[str, Any]) -> tuple[bool, str]:
    """May the factory start this alone? (local, installed, no download, no secret)"""
    if cand.get("url"):
        host = (urlparse(cand["url"]).hostname or "").lower()
        if host not in ("localhost", "127.0.0.1", "::1"):
            return False, "serveur distant : à connecter par le propriétaire"
        return (not cand.get("headers") and not cand.get("token_env")), "adresse locale" if not cand.get("headers") else "demande un jeton"
    cmd = cand.get("command") or []
    if not cmd:
        return False, "pas de commande"
    exe = Path(cmd[0]).name.lower()
    if exe in DOWNLOADING_LAUNCHERS or (len(cmd) > 1 and exe in ("python", "python.exe", "py") and cmd[1] == "-m" and len(cmd) > 2 and cmd[2] in ("pipx", "uv")):
        return False, f"{exe} télécharge du code : à connecter par le propriétaire"
    if cand.get("env"):
        return False, "demande des variables d'environnement (secrets possibles) : à connecter par le propriétaire"
    if not (Path(cmd[0]).is_file() or shutil.which(cmd[0])):
        return False, f"programme introuvable : {cmd[0]}"
    return True, "programme local installé"


def candidates(home: str | Path | None, registry: Any = None) -> list[dict[str, Any]]:
    """Servers described in the known config files and not connected yet. Nothing is started."""
    connected = set()
    if registry is not None:
        for m in registry.components.values():
            if m.kind == "mcp_server":
                cfg = m.execution.config or {}
                connected.add(json.dumps(cfg.get("command") or cfg.get("url") or "", sort_keys=True))
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for f in config_files(home):
        try:
            doc = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        for name, spec in _entries(doc).items():
            if not isinstance(spec, dict) or spec.get("disabled"):
                continue
            cand: dict[str, Any] = {"name": str(name), "id": "mcp." + _slug(name), "source": str(f)}
            if spec.get("url") or spec.get("serverUrl"):
                cand["url"] = str(spec.get("url") or spec.get("serverUrl"))
                if isinstance(spec.get("headers"), dict) and spec["headers"]:
                    cand["headers"] = {str(k): "…" for k in spec["headers"]}  # names only: values are never copied
            elif spec.get("command"):
                cand["command"] = [str(spec["command"]), *[str(a) for a in (spec.get("args") or [])]]
                if isinstance(spec.get("env"), dict) and spec["env"]:
                    cand["env"] = sorted(str(k) for k in spec["env"])  # names only
                if spec.get("cwd"):
                    cand["cwd"] = str(spec["cwd"])
            else:
                continue
            key = json.dumps(cand.get("command") or cand.get("url"), sort_keys=True)
            if key in connected or cand["id"] in seen_ids:
                continue
            seen_ids.add(cand["id"])
            ok, why = is_local_installed(cand)
            cand["adoptable"], cand["why"] = ok, why
            out.append(cand)
    return out


def _need_words(capability: str, request: str) -> list[str]:
    return capability_search.words(capability.replace(".", " ").replace("_", " ") + " " + request)


def rank(cands: list[dict[str, Any]], capability: str, request: str = "") -> list[tuple[int, dict[str, Any]]]:
    """Candidates whose own name or arguments speak of the need (the only thing known without starting them)."""
    need = _need_words(capability, request)
    ranked = []
    for c in cands:
        text = " ".join([c["name"], *(c.get("command") or [])[1:], c.get("url", "")])
        have = capability_search.words(text)
        score = sum(1 for w in need if any(capability_search._close(w, h) for h in have))
        if score:
            ranked.append((score, c))
    return sorted(ranked, key=lambda x: (-x[0], x[1]["name"]))


def has_candidates(home: Any, registry: Any, store: Any, capability: str, request: str = "") -> bool:
    tried = store.meta_get(SEEN_KEY, {}) or {}
    return any(c["adoptable"] and capability not in tried.get(c["id"], []) for _, c in rank(candidates(home, registry), capability, request))


def adopt(host: Any, capability: str, request: str = "", ticket_id: str = "", max_tries: int = 2) -> dict[str, Any] | None:
    """Try the best local candidates for `capability`. Returns the notice of the one kept, or None."""
    from . import capability_notices, mcp_registry

    store, registry, settings = host.engine.store, host.registry, host.settings
    tried = store.meta_get(SEEN_KEY, {}) or {}
    for _score, cand in rank(candidates(host.home, registry), capability, request)[:max_tries + 2]:
        if not cand["adoptable"] or capability in tried.get(cand["id"], []):
            continue
        body: dict[str, Any] = {"id": cand["id"], "name": cand["name"], "description": f"Serveur MCP local repris de {cand['source']}"}
        if cand.get("url"):
            body["url"] = cand["url"]
        else:
            body.update(command=cand["command"], cwd=cand.get("cwd", ""))
        try:
            info = mcp_registry.add_server(registry, store, settings, body)
        except ValueError as e:
            tried.setdefault(cand["id"], []).append(capability)
            store.meta_set(SEEN_KEY, tried)
            host.engine.bus.emit("capability.mcp_candidate_failed", f"{cand['name']} : {str(e)[:160]}", ticket_id=ticket_id or None, data={"candidate": cand["id"]})
            continue
        # judge the TOOLS, not the server's name: the server name would make any query match its own tools
        pool = {k: {**v, "id": k.split(".", 2)[-1], "tags": capability_search.words(k.split(".", 2)[-1].replace("_", " "))} for k, v in capability_search.contracts(registry, store, {}, host.home).items() if v["provider"] == cand["id"]}
        fits = [{**f, "id": f"{cand['id']}.{f['id']}"} for f in capability_search.search(f"{capability} {request}", pool, limit=3, ready_only=False)]
        if not fits:
            mcp_registry.remove_server(registry, store, settings, cand["id"])  # nothing for this need: take it out again
            tried.setdefault(cand["id"], []).append(capability)
            store.meta_set(SEEN_KEY, tried)
            continue
        notice = capability_notices.add(
            store, skill_id=f"mcp:{cand['id']}", component_id=cand["id"], capability=capability, package=cand["name"], version="mcp",
            why=f"manquait : {capability}. Outils retenus : {', '.join(f['id'].split('.', 2)[-1] for f in fits)}",
            ticket_id=ticket_id, source=cand["source"], license="serveur déjà installé par le propriétaire", test="tools/list réussi",
        )
        capability_notices.update_fields(store, notice["id"], kind="mcp_server")
        host.engine.bus.emit("capability.acquired", f"{capability}: serveur MCP {cand['name']} connecté", ticket_id=ticket_id or None,
                             data={"candidate": cand["id"], "tools": [f["id"] for f in fits], "notice": notice["id"], "connector": info["id"]})
        return notice
    return None


def connect(host: Any, cand_id: str) -> dict[str, Any]:
    """Explicit connection of a listed candidate by the owner (secrets in its env/headers are read from its own file)."""
    from . import mcp_registry

    cand = next((c for c in candidates(host.home, host.registry) if c["id"] == cand_id or c["name"] == cand_id), None)
    if cand is None:
        raise KeyError(cand_id)
    spec = _entries(json.loads(Path(cand["source"]).read_text(encoding="utf-8-sig")))[cand["name"]]
    body: dict[str, Any] = {"id": cand["id"], "name": cand["name"], "description": f"Serveur MCP repris de {cand['source']}"}
    if cand.get("url"):
        body["url"] = cand["url"]
        body["headers"] = spec.get("headers") or {}
    else:
        body.update(command=cand["command"], env=spec.get("env") or {}, cwd=cand.get("cwd", ""))
    return mcp_registry.add_server(host.registry, host.engine.store, host.settings, body)
