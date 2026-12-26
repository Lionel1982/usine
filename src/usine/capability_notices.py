"""What the Capability Engine installed, told to the owner, and undone in one gesture (owner's answer to ACQ-001, 23/12).

The engine acquires free, local, sandboxed and tested tools without asking. In exchange every acquisition leaves a notice
(what, why, for which request), shown on the dashboard and by the tray, and `undo` takes it back: component and sandbox
removed, the previous version restored when there was one, and the library is not installed again on its own.
"""

from __future__ import annotations

import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import capability_registry, skill_docs
from .contracts import ComponentManifest, Run, RunStatus, Task, TaskStatus

NOTICES_KEY = "capengine.notices"
BLOCKED_KEY = "capengine.blocked"
KEEP = 100
_LOCK = threading.RLock()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def all_notices(store: Any) -> list[dict[str, Any]]:
    return store.meta_get(NOTICES_KEY, []) or []


def add(store: Any, *, skill_id: str, component_id: str, capability: str, package: str, version: str, why: str, ticket_id: str = "",
        source: str = "", license: str = "", test: str = "",
        size_mb: float = 0.0) -> dict[str, Any]:
    with _LOCK:
        rows = all_notices(store)
        number = 1 + max((int(r["id"][1:]) for r in rows), default=0)
        notice = {"id": f"n{number}", "at": _now(), "skill": skill_id, "component": component_id, "capability": capability,
                  "package": package, "version": version, "why": why[:600],
                  "source": source, "license": license, "test": test[:300], "size_mb": size_mb, "ticket": ticket_id, "seen": False, "undone_at": ""}
        store.meta_set(NOTICES_KEY, [*rows, notice][-KEEP:])
        return notice


def unseen(store: Any) -> list[dict[str, Any]]:
    return [r for r in all_notices(store) if not r["seen"] and not r["undone_at"]]


def _update(store: Any, notice_id: str, **changes: Any) -> dict[str, Any]:
    with _LOCK:
        rows = all_notices(store)
        for r in rows:
            if r["id"] == notice_id:
                r.update(changes)
                store.meta_set(NOTICES_KEY, rows)
                return r
    raise KeyError(notice_id)


def update_fields(store: Any, notice_id: str, **fields: Any) -> dict[str, Any]:
    return _update(store, notice_id, **fields)


def _undo_mcp(store: Any, registry: Any, home: str | Path, notice: dict[str, Any]) -> dict[str, Any]:
    """An MCP server adopted alone: disconnect it (its manifest under home/components) and never adopt it again for that need."""
    from . import mcp_registry

    class _Settings:  # mcp_registry only needs the home folder
        pass

    settings = _Settings()
    settings.home = Path(home)  # type: ignore[attr-defined]
    if notice["component"] in registry.components:
        mcp_registry.remove_server(registry, store, settings, notice["component"])
    with _LOCK:
        data = store.meta_get(BLOCKED_KEY, {}) or {}
        data[notice["capability"]] = sorted({*data.get(notice["capability"], []), notice["package"]})
        store.meta_set(BLOCKED_KEY, data)
        tried = store.meta_get("mcp.discovery.nomatch", {}) or {}
        tried.setdefault(notice["component"], []).append(notice["capability"])
        store.meta_set("mcp.discovery.nomatch", tried)
    return _update(store, notice["id"], seen=True, undone_at=_now(), restored="", undo_requested=False)


def ack(store: Any, notice_id: str) -> dict[str, Any]:
    return _update(store, notice_id, seen=True)


def blocked(store: Any, capability: str) -> set[str]:
    """Libraries the owner took back: never installed again without `allow`."""
    return set((store.meta_get(BLOCKED_KEY, {}) or {}).get(capability, []))


def allow(store: Any, capability: str, package: str) -> None:
    with _LOCK:
        data = store.meta_get(BLOCKED_KEY, {}) or {}
        data[capability] = sorted(set(data.get(capability, [])) - {package})
        store.meta_set(BLOCKED_KEY, data)


def undo(store: Any, registry: Any, home: str | Path, notice_id: str) -> dict[str, Any]:
    """Take one acquisition back. Only what the engine installed is removed (its sandbox, its manifest, its SKILL.md)."""
    home = Path(home)
    notice = next((r for r in all_notices(store) if r["id"] == notice_id), None)
    if notice is None:
        raise KeyError(notice_id)
    if notice["undone_at"]:
        return notice
    if _in_use(store, notice["component"]):  # a step is running it: it finishes first, the engine undoes right after
        return _update(store, notice_id, seen=True, undo_requested=True)
    if notice.get("kind") == "mcp_server":
        return _undo_mcp(store, registry, home, notice)
    skills = capability_registry.SkillRegistry(store)
    rec = skills.get(notice["skill"])
    if rec is None or not rec.get("versions"):
        raise KeyError(notice["skill"])
    if rec.get("current") != notice["version"]:
        raise ValueError("une version plus récente a remplacé cette acquisition : annulez la plus récente")
    component = notice["component"]
    removed, previous = rec["versions"][-1], (rec["versions"][-2] if len(rec["versions"]) > 1 else None)
    manifest_file = home / "components" / f"{component}.json"
    if registry is not None:
        registry.unregister(component)
    manifest_file.unlink(missing_ok=True)
    sandbox = Path(removed.get("sandbox") or "")
    if removed.get("sandbox") and (home / "sandbox").resolve() in sandbox.resolve().parents:
        shutil.rmtree(sandbox, ignore_errors=True)
    name = skill_id_to_doc(notice["skill"])
    restored = ""
    if previous and previous.get("manifest") and Path(previous.get("sandbox") or "").is_dir():
        manifest = ComponentManifest.model_validate(previous["manifest"])
        manifest_file.write_text(manifest.model_dump_json(indent=1, exclude_defaults=True), encoding="utf-8")
        if registry is not None:
            registry.register(manifest, source=str(manifest_file))
        restored = previous["version"]
    else:
        shutil.rmtree(skill_docs.library(home) / name, ignore_errors=True)
        store.meta_set("skills.qualification." + component, {})

    def change(r: dict[str, Any]) -> None:
        r["versions"].pop()
        r["current"] = restored
        r["obsolete"] = not restored
        r["history"].append({"at": _now(), "event": "undone", "version": removed["version"], "restored": restored})

    skills._mutate(notice["skill"], change)
    with _LOCK:
        data = store.meta_get(BLOCKED_KEY, {}) or {}
        if notice["package"] and not restored:
            data[notice["capability"]] = sorted({*data.get(notice["capability"], []), notice["package"]})
            store.meta_set(BLOCKED_KEY, data)
    return _update(store, notice_id, seen=True, undone_at=_now(), restored=restored, undo_requested=False)


def _in_use(store: Any, component_id: str) -> bool:
    return any(r.component_id == component_id and r.status == RunStatus.RUNNING
               for t in store.find(Task, status=TaskStatus.RUNNING) for r in store.find(Run, task_id=t.id))


def apply_requested(store: Any, registry: Any, home: str | Path) -> list[dict[str, Any]]:
    """Undos that waited for a running step (called by the orchestrator's tick)."""
    done = []
    for n in all_notices(store):
        if n.get("undo_requested") and not n["undone_at"]:
            out = undo(store, registry, home, n["id"])
            if out["undone_at"]:
                done.append(out)
    return done


def skill_id_to_doc(skill_id: str) -> str:
    from .acquisition import _slug

    return _slug(skill_id.removeprefix("skill."))[:60]


def tray_feed(store: Any) -> list[tuple[str, str]]:
    """(id, text) of the acquisitions not yet seen: the tray shows each once."""
    return [(r["id"], f"{r['package']} installé ({r['capability']}). Annulable depuis le tableau de bord.") for r in unseen(store)]
