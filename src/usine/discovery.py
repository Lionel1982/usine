"""Explicit, provenance-preserving capability discovery.

Discovery enriches the existing component registry; it never creates providers or
claims that an untested capability is operational. Adapters are deliberately
small so new component families can be added without changing the registry.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Any, Protocol

from .contracts import now


@dataclass(frozen=True)
class DiscoveredSkill:
    name: str
    description: str
    origin: str
    interface: str
    status: str = "installed"
    evidence: str = ""


class DiscoveryAdapter(Protocol):
    name: str
    def supports(self, manifest: Any) -> bool: ...
    def discover(self, manifest: Any, settings: Any) -> list[DiscoveredSkill]: ...


class ManifestDiscovery:
    name = "manifest"
    def supports(self, manifest: Any) -> bool: return True
    def discover(self, manifest: Any, settings: Any) -> list[DiscoveredSkill]:
        origin = "usine" if str(manifest.id).startswith("builtin.") else ("MCP" if manifest.kind == "mcp_server" else "composant")
        return [DiscoveredSkill(c.name, c.description, origin, manifest.execution.adapter,
                                "installed", "declared in component manifest") for c in manifest.capabilities]


class ComfyUIDiscovery:
    name = "comfyui"
    def supports(self, manifest: Any) -> bool:
        return "comfy" in f"{manifest.id} {manifest.name}".lower()
    def discover(self, manifest: Any, settings: Any) -> list[DiscoveredSkill]:
        out = [DiscoveredSkill(c.name, c.description, "ComfyUI", manifest.execution.adapter,
                               "installed", "declared in component manifest") for c in manifest.capabilities]
        try:
            from .builtins.studio_media import list_workflows
            workflows = list_workflows()
        except Exception:
            workflows = []
        if workflows:
            out.append(DiscoveredSkill("workflow.comfyui", "Installed ComfyUI workflows", "ComfyUI", "workflow inventory", "installed", f"{len(workflows)} workflows discovered"))
        return out


class BlenderDiscovery:
    name = "blender"
    def supports(self, manifest: Any) -> bool:
        return "blender" in f"{manifest.id} {manifest.name} {manifest.description}".lower()
    def discover(self, manifest: Any, settings: Any) -> list[DiscoveredSkill]:
        out = [DiscoveredSkill(c.name, c.description, "Blender", manifest.execution.adapter,
                               "installed", "declared in component manifest") for c in manifest.capabilities]
        executable = shutil.which("blender")
        if executable:
            out.append(DiscoveredSkill("blender.api", "Blender Python API", "Blender", "python API", "installed", executable))
        return out


ADAPTERS: tuple[DiscoveryAdapter, ...] = (ComfyUIDiscovery(), BlenderDiscovery(), ManifestDiscovery())


def discover_component(manifest: Any, settings: Any, store: Any) -> dict[str, Any]:
    adapter = next(a for a in ADAPTERS if a.supports(manifest))
    skills = [s.__dict__ for s in adapter.discover(manifest, settings)]
    record = {"component": manifest.id, "adapter": adapter.name, "at": now().isoformat(), "skills": skills}
    store.meta_set(f"skills.discovery.{manifest.id}", record)
    return record


def discover_all(registry: Any, settings: Any, store: Any) -> dict[str, Any]:
    return {cid: discover_component(m, settings, store) for cid, m in sorted(registry.components.items())}


def records(store: Any, component_ids: list[str] | None = None) -> dict[str, Any]:
    # Store has no prefix query; the caller provides registry ids, keeping this
    # view tied to the source of truth rather than maintaining a second registry.
    return {cid: store.meta_get(f"skills.discovery.{cid}", {}) for cid in (component_ids or []) if store.meta_get(f"skills.discovery.{cid}", {})}
