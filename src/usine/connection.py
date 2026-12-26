"""Application contract: verify that a project is really connected to the factory.

See docs/spec-application-contract.md. A project (`Project`) may carry a `ProjectContract`. The factory
checks it instead of assuming it, with six checks run in order; once a required check fails, every
later check is reported as "skipped":

  1. component.installed   every id in `mcp_servers` exists in the registry
  2. component.enabled     each of them is enabled
  3. server.start          `registry.availability(cid, force=True)` is ok and `tools/list` answers
  4. capability.<name>     the capability is declared by a manifest of one of the project's servers
                           AND the tool it maps to (`config.tools`) is in the server's `tools/list`
  5. health                calling the `health_check` capability succeeds
  6. root.match            `project.info` reports the folder the server reads; it equals `project.root`

States: no contract -> "unmanaged"; a failed required check -> "not_connected"; only optional
capabilities missing -> "degraded"; everything passes -> "connected".

Capability families are data files (`usine/contracts_data/*.toml`, overridable by `<home>/contracts/*.toml`):
a family has `name`, `extends` (other families), `required` and optionally `health_check`. The `common`
family is applied to every contract that sets a `kind`.

The `project.info` convention: a cheap, read-only tool that never writes anything and returns
`{"server": str, "version": str, "root": str, "capabilities": [str]}` (as JSON text or structured content).
It is used by the root probe and is the default health check.

A `project.status` event is emitted only when the state of a project changes.
"""

from __future__ import annotations

import json
import os
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from .adapters.base import AdapterError
from .contracts import ComponentManifest, Contract, Project, ProjectContract, now

COMMON_FAMILY = "common"
DEFAULT_HEALTH_CHECK = "project.info"
INFO_CAPABILITY = "project.info"
CHECK_TIMEOUT_S = 15.0
SKIPPED = "skipped"

# old capability name -> family name; a manifest declaring the old name satisfies the new one (one release)
ALIASES = {"game.rules": "context.rules", "game.test": "project.test"}

# error texts of the MCP adapter that mean "the environment is broken", not "the component did bad work"
CONNECTION_ERROR_MARKERS = (
    "cannot start MCP server",
    "MCP server closed its input",
    "no answer after",
    "no command configured",
    "is not exposed by the server",
)


class CheckResult(Contract):
    name: str  # e.g. "server.start", "capability.game.simulate"
    ok: bool
    detail: str = ""
    required: bool = True  # False for optional capabilities: their failure only degrades the project


class ProjectStatus(Contract):
    project_id: str
    state: Literal["connected", "degraded", "not_connected", "unmanaged"]
    checks: list[CheckResult] = []
    checked_at: datetime = Field(default_factory=now)

    @property
    def first_failure(self) -> CheckResult | None:
        return next((c for c in self.checks if not c.ok and c.detail != SKIPPED), None)


# --------------------------------------------------------------------------- families


def load_families(home: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Built-in families, then the user's `<home>/contracts/*.toml` (a user file overrides a built-in one)."""
    folders = [Path(__file__).parent / "contracts_data"]
    if home is not None:
        folders.append(Path(home) / "contracts")
    families: dict[str, dict[str, Any]] = {}
    for folder in folders:
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob("*.toml")):
            raw = tomllib.loads(f.read_text(encoding="utf-8-sig"))
            families[raw.get("name") or f.stem] = raw
    return families


def family_chain(kind: str, families: dict[str, dict[str, Any]]) -> list[str]:
    """`kind` followed by every family it extends (depth first, no duplicates, cycles ignored)."""
    out: list[str] = []

    def visit(name: str) -> None:
        if not name or name in out:
            return
        out.append(name)
        for parent in families.get(name, {}).get("extends", []):
            visit(parent)

    visit(kind)
    return out


def satisfies(kind: str, family: str, families: dict[str, dict[str, Any]] | None = None) -> bool:
    """Does a project of contract kind `kind` satisfy a recipe requirement on `family`?"""
    return family in family_chain(kind, families if families is not None else load_families())


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for x in items:
        if x and x not in seen:
            seen.append(x)
    return seen


def resolve_contract(contract: ProjectContract, families: dict[str, dict[str, Any]] | None = None) -> tuple[list[str], list[str], str]:
    """(required, optional, health_check) after family resolution.

    With a kind: `common` is always applied; an explicit `required` replaces the families' own lists
    (but not `common`); otherwise the union of the whole chain is used."""
    families = families if families is not None else load_families()
    chain = family_chain(contract.kind, families) if contract.kind else []
    if contract.kind and COMMON_FAMILY not in chain:
        chain.append(COMMON_FAMILY)
    common = list(families.get(COMMON_FAMILY, {}).get("required", [])) if contract.kind else []
    if contract.required:
        required = _unique([*common, *contract.required])
    else:
        required = _unique([c for fam in reversed(chain) for c in families.get(fam, {}).get("required", [])])
    optional = [c for c in _unique(contract.optional) if c not in required]
    health = contract.health_check
    if not health:
        health = next((families[f]["health_check"] for f in chain if families.get(f, {}).get("health_check")), "")
    if not health and contract.kind:
        health = DEFAULT_HEALTH_CHECK
    return required, optional, health


# --------------------------------------------------------------------------- helpers


def normalise_path(p: str | Path) -> str:
    """Compare paths regardless of separators, trailing separator and (on Windows) case."""
    s = os.path.expanduser(str(p)).strip()
    if os.name == "nt":
        s = s.replace("/", "\\")
    s = os.path.normcase(os.path.normpath(s)) if s else ""
    return s


def same_path(a: str | Path, b: str | Path) -> bool:
    return normalise_path(a) == normalise_path(b)


def is_connection_error(error: str) -> bool:
    """True when a task failure comes from the environment (server not starting, tool missing)."""
    return any(m in (error or "") for m in CONNECTION_ERROR_MARKERS)


def _declared(manifest: ComponentManifest, capability: str) -> str | None:
    """Name under which the manifest declares `capability` (itself or an old alias), else None."""
    names = {c.name for c in manifest.capabilities}
    if capability in names:
        return capability
    return next((old for old, new in ALIASES.items() if new == capability and old in names), None)


def _tool_for(manifest: ComponentManifest, declared_as: str, capability: str) -> str | None:
    cfg = manifest.execution.config
    tools = cfg.get("tools") or {}
    return tools.get(capability) or tools.get(declared_as) or cfg.get("tool")


def _payload(res: dict[str, Any]) -> Any:
    if res.get("structuredContent") is not None:
        return res["structuredContent"]
    text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text


def _call(session: Any, tool: str) -> Any:
    res = session.call_tool(tool, {})
    if res.get("isError"):
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        raise AdapterError(f"tool {tool} failed: {text[:300]}")
    return _payload(res)


# --------------------------------------------------------------------------- the check

_LAST: dict[tuple[str, str], ProjectStatus] = {}  # (store path, project id) -> last status (in-memory cache)


def last_status(u: Any, project_id: str) -> ProjectStatus | None:
    return _LAST.get((str(u.store.path), project_id))


def check_project(u: Any, project: Project, emit: bool = True) -> ProjectStatus:
    """Run the six checks on `project` with the platform `u` (app.Usine). Never raises for a broken
    application: every problem becomes a failed check with its cause."""
    if project.contract is None:
        return _record(u, ProjectStatus(project_id=project.id, state="unmanaged"), emit)

    from .adapters.mcp import McpAdapter, _session

    contract = project.contract
    home = getattr(getattr(u, "settings", None), "home", None)
    required, optional, health_cap = resolve_contract(contract, load_families(home))
    checks: list[CheckResult] = []
    failed = False

    def add(name: str, problems: list[str], ok_detail: str, req: bool = True) -> None:
        nonlocal failed
        if failed:
            checks.append(CheckResult(name=name, ok=False, detail=SKIPPED, required=req))
            return
        checks.append(CheckResult(name=name, ok=not problems, detail="; ".join(problems) or ok_detail, required=req))
        if problems and req:
            failed = True

    reg = u.registry
    servers = list(project.mcp_servers)
    sessions: dict[str, Any] = {}
    tools: dict[str, set[str]] = {}
    try:
        # 1. installed
        if not servers:
            add("component.installed", ["project declares no MCP server (mcp_servers is empty)"], "")
        else:
            add("component.installed", [f"component {c} not found in the registry" for c in servers if c not in reg.components], ", ".join(servers))
        # 2. enabled
        add("component.enabled", [] if failed else [f"component {c} is disabled" for c in servers if not reg.is_enabled(c)], "enabled")
        # 3. server start + tools/list
        problems: list[str] = []
        if not failed:
            for c in servers:
                m = reg.components[c]
                adapter = reg.adapters.get(m.execution.adapter)
                if not isinstance(adapter, McpAdapter):
                    problems.append(f"component {c} uses adapter {m.execution.adapter!r}; the connection check needs an MCP server")
                    continue
                av = reg.availability(c, force=True)
                if not av.ok:
                    problems.append(f"{c}: {av.detail}")
                    continue
                try:
                    s = _session(m, CHECK_TIMEOUT_S)
                    sessions[c] = s
                    s.initialize()
                    tools[c] = {t.get("name", "") for t in s.list_tools()}
                except AdapterError as e:
                    problems.append(f"{c}: {e}")
        add("server.start", problems, ", ".join(f"{c}: {len(tools.get(c, ()))} tool(s)" for c in servers))
        # 4. capabilities: manifest declaration AND tool exposed by the server
        providers: dict[str, tuple[str, str]] = {}  # capability -> (component id, tool name)

        def locate(cap: str) -> tuple[list[str], tuple[str, str] | None]:
            problems: list[str] = []
            declared_by = []
            for c in servers:
                declared_as = _declared(reg.components[c], cap)
                if declared_as is None:
                    continue
                declared_by.append(c)
                tool = _tool_for(reg.components[c], declared_as, cap)
                if not tool:
                    problems.append(f"capability {cap} declared by {c} but no tool is mapped to it (config.tools)")
                elif tool not in tools.get(c, set()):
                    problems.append(f"capability {cap} declared but tool '{tool}' is not exposed by the server {c}")
                else:
                    return [], (c, tool)
            if not declared_by:
                problems.append(f"capability {cap} is not declared by the manifest of {', '.join(servers) or 'any server'}")
            return problems, None

        for cap, req in [*[(c, True) for c in required], *[(c, False) for c in optional]]:
            if failed:
                add(f"capability.{cap}", [], "", req)
                continue
            problems, found = locate(cap)
            if found:
                providers[cap] = found
            add(f"capability.{cap}", problems, f"{found[0]}: tool '{found[1]}'" if found else "", req)
        # 5. health
        if failed or not health_cap:
            add("health", [], "no health check configured")
        else:
            problems, found = (([], providers[health_cap]) if health_cap in providers else locate(health_cap))
            if found:
                try:
                    _call(sessions[found[0]], found[1])
                except AdapterError as e:
                    problems = [f"{health_cap} failed: {e}"]
            add("health", problems, f"{health_cap} answered")
        # 6. root
        if not contract.root_probe:
            add("root.match", [], "root probe disabled")
        elif failed:
            add("root.match", [], "")
        else:
            problems, found = (([], providers[INFO_CAPABILITY]) if INFO_CAPABILITY in providers else locate(INFO_CAPABILITY))
            reported = ""
            if found:
                try:
                    info = _call(sessions[found[0]], found[1])
                    reported = str(info.get("root", "")) if isinstance(info, dict) else ""
                    if not reported:
                        problems = [f"{INFO_CAPABILITY} of {found[0]} does not report a root folder"]
                    elif not project.root:
                        problems = [f"server reads {reported} but the project has no root configured"]
                    elif not same_path(reported, project.root):
                        problems = [f"server reads {reported} but project root is {project.root}"]
                except AdapterError as e:
                    problems = [f"{INFO_CAPABILITY} failed: {e}"]
            add("root.match", problems, f"server reads {reported}")
    finally:
        for s in sessions.values():
            try:
                s.close()
            except Exception:
                pass

    if any(not c.ok and c.required for c in checks):
        state = "not_connected"
    elif any(not c.ok for c in checks):
        state = "degraded"
    else:
        state = "connected"
    return _record(u, ProjectStatus(project_id=project.id, state=state, checks=checks), emit)


def _record(u: Any, status: ProjectStatus, emit: bool) -> ProjectStatus:
    """Keep the status in memory and emit `project.status` only when the state changed."""
    key = f"project.status.{status.project_id}"
    previous = u.store.meta_get(key)
    _LAST[(str(u.store.path), status.project_id)] = status
    if previous != status.state:
        u.store.meta_set(key, status.state)
        if emit:
            first = status.first_failure
            u.bus.emit(
                "project.status",
                f"project {status.project_id} is {status.state.replace('_', ' ')}" + (f": {first.detail}" if first else ""),
                source="connection",
                project_id=status.project_id,
                data={"state": status.state, "previous": previous, "checks": [c.model_dump() for c in status.checks]},
            )
    return status


def capabilities_for_project(u: Any, project: Project, status: ProjectStatus | None = None) -> dict[str, dict]:
    """The planner's capability catalogue for work on `project`.

    For a not connected project, its servers are removed from every capability; for a degraded one,
    they are removed from the capabilities that failed. A capability left without any component
    disappears from the catalogue."""
    status = status or check_project(u, project)
    cat = u.registry.catalogue()
    if status.state in ("connected", "unmanaged"):
        return cat
    servers = set(project.mcp_servers)
    failed_caps = {c.name.removeprefix("capability.") for c in status.checks if c.name.startswith("capability.") and not c.ok}
    out: dict[str, dict] = {}
    for name, entry in cat.items():
        comps = list(entry.get("components", []))
        if status.state == "not_connected" or name in failed_caps:
            comps = [c for c in comps if c not in servers]
        if not comps:
            continue
        out[name] = {**entry, "components": comps}
    return out


# --------------------------------------------------------------------------- wiring (start-up, planner, failures)

_PLATFORMS: dict[str, Any] = {}  # store path -> platform (app.Usine-like) able to re-check a project


def _store_key(store: Any) -> str:
    return str(getattr(store, "path", id(store)))


def register_platform(u: Any) -> None:
    """Remember `u` so that code holding only a store (the planner) can re-check a stale status."""
    _PLATFORMS[_store_key(u.store)] = u


def ttl_seconds(settings: Any) -> float:
    conn = getattr(settings, "connection", None) if settings is not None else None
    return float(getattr(conn, "ttl_s", 300.0) if conn is not None else 300.0)


def check_managed_projects(u: Any, emit: bool = True) -> dict[str, ProjectStatus]:
    """Start-up check (`usine run` / `usine serve`): every project that HAS a contract is checked and its
    status stored (an event is emitted only on change, see `_record`). Unmanaged projects are left alone.
    Never raises: a crash of one check is logged and recorded as not_connected."""
    import logging

    register_platform(u)
    out: dict[str, ProjectStatus] = {}
    for project in u.store.find(Project):
        if project.contract is None:
            continue
        try:
            out[project.id] = check_project(u, project, emit=emit)
        except Exception as e:  # a broken application must never stop the factory from starting
            logging.getLogger(__name__).exception("connection check of project %s crashed", project.id)
            st = ProjectStatus(
                project_id=project.id, state="not_connected", checks=[CheckResult(name="check", ok=False, detail=f"{type(e).__name__}: {e}")]
            )
            out[project.id] = _record(u, st, emit)
    return out


def status_for_planning(store: Any, settings: Any, project: Project) -> ProjectStatus | None:
    """Status of a managed project as seen by the planner. A cached status younger than
    `connection.ttl_s` is used as is; an older (or missing) one is re-checked when a platform was
    registered for this store; otherwise the cached status (or the state persisted in store meta) is
    returned. None when nothing is known (the planner then behaves as today)."""
    if project.contract is None:
        return None
    key = (_store_key(store), project.id)
    cached = _LAST.get(key)
    fresh = cached is not None and (now() - cached.checked_at).total_seconds() <= ttl_seconds(settings)
    if fresh:
        return cached
    u = _PLATFORMS.get(_store_key(store))
    if u is not None:
        try:
            return check_project(u, project)
        except Exception:  # keep planning possible with the last known status
            pass
    if cached is not None:
        return cached
    state = store.meta_get(f"project.status.{project.id}")
    if state in ("connected", "degraded", "not_connected"):
        return ProjectStatus(project_id=project.id, state=state)
    return None


def not_connected_message(status: ProjectStatus) -> str:
    first = status.first_failure
    reason = f"{first.name}: {first.detail}" if first else "last check failed"
    return f"project {status.project_id} is not connected: {reason}"


def recheck_after_failure(u: Any, component_id: str, error: str, project_id: str | None = None) -> list[ProjectStatus]:
    """Spec section 6.4: after a task of an MCP component failed with a connection-type error, re-check
    once every managed project served by that component (or the ticket's project). Returns the new
    statuses; [] when the error is not a connection error or no managed project is concerned."""
    if not is_connection_error(error):
        return []
    out: list[ProjectStatus] = []
    for project in u.store.find(Project):
        if project.contract is None:
            continue
        if component_id in project.mcp_servers or (project_id is not None and project.id == project_id):
            out.append(check_project(u, project))
    return out
