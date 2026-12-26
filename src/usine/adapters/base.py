"""Adapter contract: the only thing the orchestrator knows about how a component runs.

An adapter receives the component manifest and a RunContext, does the work, and returns a Result.
It may save artifacts through the context, spawn follow-up tasks, or stop to ask a question.
Adding a new kind of component = writing one adapter (or none, if an existing adapter fits).
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..artifacts import ArtifactStore
from ..contracts import Artifact, ComponentManifest, Task


class Question(BaseModel):
    text: str
    options: list[str]
    recommended: int | None = None


class Result(BaseModel):
    outputs: dict[str, Any] = {}
    new_tasks: list[dict[str, Any]] = []  # Task fields without ticket_id (filled by the orchestrator)
    # follow-up tasks that everything downstream of this task must also wait for (e.g. repair + re-test)
    continuation: list[dict[str, Any]] = []
    # child tickets to create under the current ticket (plan.decompose): key, title, request, depends_on (keys), priority
    new_tickets: list[dict[str, Any]] = []
    question: Question | None = None
    ticket_update: dict[str, Any] | None = None  # spec / goal / unknowns / acceptance / title revision
    metrics: dict[str, float] = {}
    log: str = ""


class AdapterError(RuntimeError):
    """Expected failure of a component (bad output, tool error...). Message is shown to humans."""


class TransientError(AdapterError):
    """The backend itself failed (server crash, unreachable, overloaded), not the component's work.
    The run is retried on the same component after a pause instead of ruling the component out."""


class CardBusy(TransientError):
    """Someone else is on the graphics card (Studio, another production). Nothing failed: the step goes back to the
    queue and no attempt is counted (16/12: three refusals in 30 s failed a video and the whole plan was remade)."""


class ModelUnavailable(AdapterError):
    """The model requested from Ollama is not installed (it may be in the middle of a swap or a pull).

    This is an environment condition, not a quality failure of the step: the orchestrator puts the step back in
    the queue without counting an attempt and retries once the model is back (22/12: a model being replaced
    produced a burst of HTTP 404 failures across several tickets)."""


class PlanTooLargeError(AdapterError):
    """The plan is too big for one ticket (more tasks than plan.max_tasks). Not a quality failure of the planner:
    the orchestrator records failure_kind="size", which lets the engine re-split a child ticket once."""


@dataclass
class RunContext:
    task: Task
    inputs: dict[str, Any]
    run_id: str
    workdir: Path
    artifacts: ArtifactStore
    deadline: float
    settings: Any = None
    catalogue: dict[str, Any] = field(default_factory=dict)  # capability -> description, for planners
    log_lines: list[str] = field(default_factory=list)
    produced: list[Artifact] = field(default_factory=list)
    on_log: Callable[[str], None] | None = None
    gate: Any = None  # host.GpuGate: GPU sharing with the Studio (None in tests)
    llm_calls: list[dict[str, Any]] = field(default_factory=list)  # one entry per model call (metrics)
    skills_loaded: list[str] = field(default_factory=list)  # approved skill names actually injected in a prompt
    # the component contract (docs/component-contract.md): where to report progress, and a folder that stays between runs
    progress_file: Path | None = None
    state_dir: Path | None = None
    registry: Any = None  # component registry when available (roster creation in the planner)

    def progress(self, done: int, total: int, step: str = "", eta_s: float | None = None) -> None:
        """Best effort: a progress report never fails a run."""
        if self.progress_file is None:
            return
        try:
            self.progress_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.progress_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"done": done, "total": total, "step": step, "eta_s": eta_s}), encoding="utf-8")
            tmp.replace(self.progress_file)
        except OSError:
            pass

    def state(self) -> Path:
        """The folder of this step, the same at every run: what is already done can be kept there and taken back."""
        folder = self.state_dir or self.workdir / "state"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @property
    def params(self) -> dict[str, Any]:
        return self.task.params

    @property
    def remaining_s(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def log(self, line: str) -> None:
        self.log_lines.append(line)
        if self.on_log:
            self.on_log(line)

    def _kw(self) -> dict[str, Any]:
        return {"ticket_id": self.task.ticket_id, "task_id": self.task.id, "run_id": self.run_id}

    def save_text(self, name: str, text: str, **kw: Any) -> Artifact:
        a = self.artifacts.put_text(name, text, **self._kw(), **kw)
        self.produced.append(a)
        return a

    def save_json(self, name: str, obj: Any, **kw: Any) -> Artifact:
        a = self.artifacts.put_json(name, obj, **self._kw(), **kw)
        self.produced.append(a)
        return a

    def save_bytes(self, name: str, data: bytes, **kw: Any) -> Artifact:
        a = self.artifacts.put_bytes(name, data, **self._kw(), **kw)
        self.produced.append(a)
        return a

    def save_file(self, name: str, path: str | Path, **kw: Any) -> Artifact:
        a = self.artifacts.put_file(name, path, **self._kw(), **kw)
        self.produced.append(a)
        return a


class Adapter(ABC):
    name: str = ""

    def check(self, manifest: ComponentManifest) -> tuple[bool, str]:
        """Is the component usable right now? Must be fast and side-effect free."""
        return True, "ok"

    @abstractmethod
    def run(self, manifest: ComponentManifest, ctx: RunContext) -> Result: ...


def render(template: Any, values: dict[str, Any]) -> Any:
    """Fill {placeholders} in strings, lists and dicts; unknown placeholders are left untouched."""
    if isinstance(template, str):
        try:
            return template.format_map(_Keep(values))
        except (ValueError, IndexError):
            return template
    if isinstance(template, list):
        return [render(x, values) for x in template]
    if isinstance(template, dict):
        return {k: render(v, values) for k, v in template.items()}
    return template


class _Keep(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"
