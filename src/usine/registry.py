"""Component registry: the catalogue of micro-capabilities.

The orchestrator only asks "who can do capability X for this task, and why?". It never knows what
is behind a component. Components come from manifest files (*.toml or *.json) in the configured
folders, or are registered in code. Adding a model, a tool, a workflow or an MCP server = dropping
a manifest file (plus an adapter only if no existing adapter fits).

Selection: enabled + available + compatible platform + fits the machine + not already failed on
this task; then ranked by observed success on that capability (smoothed with the declared prior),
then by lighter resource needs. Every choice comes with a human-readable reason.
"""

from __future__ import annotations

import json
import logging
import shutil
import sys
import threading
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .adapters.base import Adapter
from .contracts import Artifact, ComponentManifest, Run, Task
from .resources import ResourceManager
from .store import Store

log = logging.getLogger(__name__)

PLATFORM = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
CHECK_TTL_S = 120.0
PRIOR_WEIGHT = 3.0  # how many "virtual runs" the declared quality is worth


@dataclass
class Availability:
    ok: bool
    detail: str
    checked_at: float


@dataclass
class Candidate:
    manifest: ComponentManifest
    adapter: Adapter
    score: float
    reason: str


class Registry:
    def __init__(self, store: Store, resources: ResourceManager | None = None):
        self.store = store
        self.resources = resources
        self.adapters: dict[str, Adapter] = {}
        self.components: dict[str, ComponentManifest] = {}
        self.sources: dict[str, str] = {}
        self._avail: dict[str, Availability] = {}
        self._lock = threading.Lock()
        self._on_register = None

    # ------------------------------------------------------------------ registration

    def add_adapter(self, adapter: Adapter) -> None:
        self.adapters[adapter.name] = adapter

    def set_registration_hook(self, hook) -> None:
        """Install a lightweight side effect for component discovery."""
        self._on_register = hook

    def register(self, manifest: ComponentManifest, source: str = "code") -> None:
        with self._lock:
            self.components[manifest.id] = manifest
            self.sources[manifest.id] = source
            self._avail.pop(manifest.id, None)
        if self._on_register:
            self._on_register(manifest)

    def unregister(self, cid: str) -> None:
        with self._lock:
            self.components.pop(cid, None)
            self.sources.pop(cid, None)
            self._avail.pop(cid, None)

    def load_dir(self, folder: str | Path) -> list[str]:
        """Load every manifest in folder (non-recursive). Invalid files are logged, not fatal."""
        folder = Path(folder)
        loaded: list[str] = []
        if not folder.is_dir():
            return loaded
        for f in sorted(folder.iterdir()):
            if f.suffix not in (".toml", ".json"):
                continue
            try:
                raw = (
                    tomllib.loads(f.read_text(encoding="utf-8-sig"))
                    if f.suffix == ".toml"
                    else json.loads(f.read_text(encoding="utf-8-sig"))
                )
                m = ComponentManifest.model_validate(raw)
            except Exception as e:  # one broken manifest must not hide the others
                log.warning("invalid component manifest %s: %s", f, e)
                continue
            self.register(m, source=str(f))
            loaded.append(m.id)
        return loaded

    # ------------------------------------------------------------------ state

    def is_enabled(self, cid: str) -> bool:
        override = self.store.meta_get(f"component.enabled.{cid}")
        return self.components[cid].enabled if override is None else bool(override)

    def set_enabled(self, cid: str, enabled: bool) -> None:
        if cid not in self.components:
            raise KeyError(cid)
        self.store.meta_set(f"component.enabled.{cid}", enabled)

    def availability(self, cid: str, force: bool = False, allow_probe: bool = True) -> Availability:
        m = self.components[cid]
        cached = self._avail.get(cid)
        if cached and not force and (not allow_probe or time.monotonic() - cached.checked_at < CHECK_TTL_S):
            return cached
        if not allow_probe and not force:
            # Lecture non bloquante : on garde la dernière réponse connue, sans lancer de
            # sous-processus (les serveurs MCP peuvent mettre 25 s). Le rafraîchissement en
            # arrière-plan de la Galaxie mettra la vraie disponibilité à jour.
            return Availability(False, "vérification en cours", time.monotonic())
        adapter = self.adapters.get(m.execution.adapter)
        if adapter is None:
            a = Availability(False, f"no adapter named {m.execution.adapter!r}", time.monotonic())
        elif m.platforms and PLATFORM not in m.platforms:
            a = Availability(False, f"not available on {PLATFORM}", time.monotonic())
        elif missing := self._missing_dependency(m):
            a = Availability(False, f"missing dependency: {missing}", time.monotonic())
        else:
            try:
                ok, detail = adapter.check(m)
            except Exception as e:
                ok, detail = False, f"check crashed: {e}"
            a = Availability(ok, detail, time.monotonic())
        self._avail[cid] = a
        return a

    def _missing_dependency(self, m: ComponentManifest) -> str:
        """A dependency is another component (registered and enabled), the adapter itself, or a program on the PATH."""
        for dep in m.dependencies:
            if dep in self.components:
                if not self.is_enabled(dep):
                    return f"{dep} (disabled)"
            elif dep not in self.adapters and not shutil.which(dep):
                return dep
        return ""

    def mark_unavailable(self, cid: str, detail: str) -> None:
        self._avail[cid] = Availability(False, detail, time.monotonic())

    def availability_stale(self) -> list[str]:
        """Composants dont la disponibilité connue est absente ou plus vieille que CHECK_TTL_S."""
        now = time.monotonic()
        return [cid for cid in sorted(self.components) if (cid not in self._avail or now - self._avail[cid].checked_at >= CHECK_TTL_S)]

    def describe(self) -> list[dict]:
        """Everything the dashboard needs about each component, including observed performance."""
        stats = {}
        for s in self.store.all_stats():
            stats.setdefault(s.component_id, []).append(
                {
                    "capability": s.capability,
                    "runs": s.runs,
                    "successes": s.successes,
                    "avg_s": round(s.total_duration_s / s.runs, 1) if s.runs else None,
                    "last_error": s.last_error,
                }
            )
        out = []
        for cid, m in sorted(self.components.items()):
            a = self._avail.get(cid)
            out.append(
                {
                    **m.model_dump(mode="json"),
                    "enabled": self.is_enabled(cid),
                    "available": a.ok if a else None,
                    "availability": a.detail if a else "not checked yet",
                    "source": self.sources.get(cid, ""),
                    "stats": stats.get(cid, []),
                }
            )
        return out

    def catalogue(self) -> dict[str, dict]:
        """Capabilities usable right now (enabled components), with a description and inputs/outputs,
        for planners. Availability is not forced here: an unavailable component may come back."""
        cat: dict[str, dict] = {}
        for cid, m in self.components.items():
            if not self.is_enabled(cid):
                continue
            for c in m.capabilities:
                e = cat.setdefault(c.name, {"description": c.description, "inputs": c.inputs, "outputs": c.outputs, "handles": [], "components": []})
                e["components"].append(cid)
                e["handles"] = sorted(set(e["handles"]) | set(c.handles))
                if not e["description"] and c.description:
                    e["description"] = c.description
        return dict(sorted(cat.items()))

    @staticmethod
    def qualification(stats) -> str:
        if stats.runs == 0:
            return "installed"
        if stats.successes == 0:
            return "tested"
        if stats.runs < 3:
            return "operational"
        return "mastered"

    def capabilities(self) -> dict[str, list[str]]:
        caps: dict[str, list[str]] = {}
        for cid, m in self.components.items():
            for c in m.capabilities:
                caps.setdefault(c.name, []).append(cid)
        return dict(sorted(caps.items()))

    def _selection_settings(self) -> tuple[int, float]:
        """Seuils de la section ``selection`` d'equipe/regles.json (défauts sûrs)."""
        try:
            from . import equipe

            settings = equipe.DEFAULT_RULES.get("selection") or {}
            path = str(getattr(self.store, "path", "") or "")
            if path and path != ":memory:":
                rules, _source = equipe.load_rules(Path(path).resolve().parent)
                section = rules.get("selection")
                if isinstance(section, dict):
                    settings = {**settings, **section}
            minimum = max(1, int(settings.get("min_tasks", 3)))
            bound = max(0.0, min(0.15, float(settings.get("quality_bound", 0.15))))
            if str(settings.get("mode") or "observe").strip().lower() != "active":
                bound = 0.0  # observation (défaut) : le score des composants reste inchangé
            return minimum, bound
        except Exception:
            return 3, 0.0

    def _component_validation(self) -> dict[str, dict[str, int]]:
        """Tâches observées et validées par composant, avec la validation de ``equipe``.

        Lecture seule : les statistiques de run du composant ne sont ni lues ni modifiées ici.
        Une erreur laisse le classement inchangé.
        """
        try:
            from . import equipe

            tasks = list(self.store.find(Task))
            runs = list(self.store.find(Run))
            if not tasks or not runs:
                return {}
            task_ids_by_component: dict[str, set[str]] = {}
            for run in runs:
                component_id = str(getattr(run, "component_id", "") or "")
                task_id = str(getattr(run, "task_id", "") or "")
                if component_id and task_id:
                    task_ids_by_component.setdefault(component_id, set()).add(task_id)
            if not task_ids_by_component:
                return {}
            tasks_by_id = {str(task.id): task for task in tasks}
            tasks_by_ticket: dict[str, list[Task]] = {}
            for task in tasks:
                tasks_by_ticket.setdefault(str(task.ticket_id), []).append(task)
            artifacts_by_task: dict[str, list[Artifact]] = {}
            artifacts_by_id: dict[str, Artifact] = {}
            for artifact in self.store.find(Artifact):
                artifact_id = str(getattr(artifact, "id", "") or "")
                if artifact_id:
                    artifacts_by_id[artifact_id] = artifact
                task_id = str(getattr(artifact, "task_id", "") or "")
                if task_id:
                    artifacts_by_task.setdefault(task_id, []).append(artifact)
            context = {
                "artifacts_by_task": artifacts_by_task,
                "artifacts_by_id": artifacts_by_id,
            }
            out: dict[str, dict[str, int]] = {}
            for component_id, task_ids in task_ids_by_component.items():
                observed = 0
                validated = 0
                for task_id in sorted(task_ids):
                    task = tasks_by_id.get(task_id)
                    if task is None:
                        continue
                    observed += 1
                    ticket_tasks = list(tasks_by_ticket.get(str(task.ticket_id), [task]))
                    verification = equipe._task_verification(
                        task,
                        equipe._task_artifacts_for(task, context),
                        ticket_tasks,
                    )
                    if verification.get("validated") and verification.get("counted"):
                        validated += 1
                if observed:
                    out[component_id] = {"validated": validated, "observed": observed}
            return out
        except Exception:
            return {}

    # ------------------------------------------------------------------ selection

    def candidates(self, task: Task) -> tuple[list[Candidate], list[str]]:
        """Ranked usable candidates, plus the reasons other components were ruled out."""
        ruled_out: list[str] = []
        scored: list[Candidate] = []
        minimum_tasks, quality_bound = self._selection_settings()
        qualite = self._component_validation() if quality_bound > 0 else {}
        for cid, m in self.components.items():
            cap = next((c for c in m.capabilities if c.name == task.capability), None)
            if cap is None:
                continue
            if not self.is_enabled(cid):
                ruled_out.append(f"{cid}: disabled")
                continue
            if cid in task.excluded_components:
                ruled_out.append(f"{cid}: already failed on this task")
                continue
            if self.resources and m.requirements.gpu_vram_mb > self.resources.gpu_vram_mb:
                ruled_out.append(f"{cid}: needs {m.requirements.gpu_vram_mb} MB VRAM, machine has {self.resources.gpu_vram_mb}")
                continue
            av = self.availability(cid)
            if not av.ok:
                ruled_out.append(f"{cid}: {av.detail}")
                continue
            s = self.store.get_stats(cid, task.capability)
            observed = s.success_rate if s.runs else cap.quality
            # Unknown providers get a small exploration bonus, but no invented
            # performance claim. Once observed, quality dominates the prior.
            exploration = 0.08 if s.runs == 0 else 0.0
            duration_penalty = min(0.15, (s.total_duration_s / s.runs) / 3600) if s.runs else 0.0
            score = observed + exploration - duration_penalty
            if s.runs:
                reason = f"{s.successes}/{s.runs} successes on {task.capability}, qualification {self.qualification(s)}"
            else:
                reason = f"no history on {task.capability}, exploration required (declared prior {cap.quality:.2f})"
            quality_row = qualite.get(cid)
            if quality_row and int(quality_row["observed"]) >= minimum_tasks and quality_bound > 0:
                validated = int(quality_row["validated"])
                observed_tasks = int(quality_row["observed"])
                rate = validated / observed_tasks if observed_tasks else 0.0
                adjustment = max(
                    -quality_bound, min(quality_bound, (rate - 0.5) * 2.0 * quality_bound),
                )
                score += adjustment
                reason += f", qualité validée {validated}/{observed_tasks}"
            if task.component_hint == cid:
                score += 10
                reason = "requested for this task; " + reason
            scored.append(Candidate(m, self.adapters[m.execution.adapter], score, reason))
        scored.sort(key=lambda c: (-c.score, c.manifest.requirements.gpu_vram_mb, c.manifest.id))
        if len(scored) > 1:
            scored[0].reason += f" (best of {len(scored)}; next: {scored[1].manifest.id})"
        elif scored:
            scored[0].reason += " (only candidate)"
        return scored, ruled_out
