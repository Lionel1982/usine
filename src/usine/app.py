"""Wiring: builds the whole platform from Settings. The CLI, the web server and the Discord bridge
all start from here, so they share the same store, event bus and engine."""

from __future__ import annotations

from dataclasses import dataclass

from . import continuity, discovery, evolutif, hot, mcp_registry, pause, plan_memory, quality_loop, structure
from .adapters import McpAdapter, OllamaAdapter, PythonAdapter, SubprocessAdapter
from .artifacts import ArtifactStore
from .config import Settings
from .contracts import Project
from .engine import Engine
from .events import EventBus
from .host import GpuGate
from .orchestrator import Orchestrator
from .registry import Registry
from .resources import ResourceManager, detect_gpu_vram_mb
from .store import Store


@dataclass
class Usine:
    settings: Settings
    store: Store
    bus: EventBus
    engine: Engine
    resources: ResourceManager
    registry: Registry
    artifacts: ArtifactStore
    orchestrator: Orchestrator
    gate: GpuGate | None = None

    def close(self) -> None:
        hot.stop_watcher(self.settings.home)
        self.orchestrator.stop()
        self.store.close()


def build(settings: Settings) -> Usine:
    pause.set_global_home(settings.home)  # 19/12: this process obeys the factory's global pause file
    store = Store(settings.db_path)
    bus = EventBus(store)
    engine = Engine(store, bus, home=settings.home)
    vram = settings.resources.gpu_vram_mb
    resources = ResourceManager(detect_gpu_vram_mb() if vram is None else vram, settings.resources.cpu_slots)
    registry = Registry(store, resources)
    registry.set_registration_hook(lambda manifest: discovery.discover_component(manifest, settings, store))
    for adapter in (
        PythonAdapter(settings),
        SubprocessAdapter(),
        McpAdapter(),
        OllamaAdapter(settings.ollama.url, settings.ollama.num_ctx, settings.ollama.keep_alive),
    ):
        registry.add_adapter(adapter)
    for d in settings.components_dirs:
        registry.load_dir(d)
    mcp_registry.restore(registry, store)  # auto-discovered MCP tools stay in the registry after a restart
    for p in settings.projects:
        store.put(Project.model_validate(p.model_dump()))
    artifacts = ArtifactStore(store, settings.artifacts_dir)
    engine.request_enricher = evolutif.enrichisseur(settings, artifacts)  # 23/12: requests on an evolving project carry its recipe
    h = settings.host
    gate = GpuGate(settings.ollama.url, h.comfy_url if h.yield_to_studio else None, h.gpu_lease_dir)
    orch = Orchestrator(
        engine,
        registry,
        resources,
        artifacts,
        workdir=settings.home / "runs",
        max_parallel=settings.resources.max_parallel_runs,
        settings=settings,
        gate=gate,
        home=settings.home,
    )
    u = Usine(settings, store, bus, engine, resources, registry, artifacts, orch, gate)
    structure.subscribe(u)  # 17/12: a delivered request feeds the structure of its project
    quality_loop.subscribe(u)  # 23/12: each finished production is measured; corrections are kept only on comparable evidence
    continuity.subscribe(u)  # 23/12: a verified production feeds the creative memory (validated references, versions)
    hot.start_watcher(settings, registry)  # 25/12: consignes, usine.toml et manifestes relus à chaud, validés avant prise en compte
    plan_memory.subscribe(u)  # 24/12: the plan of a finished ticket is scored; a plan that worked is reused for similar requests
    return u
