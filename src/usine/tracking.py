"""One view of the executions of a ticket, whatever is being produced (16/12, owner's mission).

Every step answers the same questions: which capability, which component, where it stands, how far it got, how many
times it ran or was interrupted, what it produced, and what an interruption would cost (resume). Components report
their progress with RunContext.progress (or the {progress_file} of a subprocess); the media steps made in ComfyUI
keep their own progress.json, read here into the same shape.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .builtins.comfy import media_progress
from .contracts import Artifact, Run, RunStatus, Task, TaskStatus, now


def _read(path: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _progress(home: Path, task: Task, run: Run) -> dict[str, Any] | None:
    own = _read(home / "progress" / f"{run.id}.json")
    if own is not None:
        return {k: own.get(k) for k in ("done", "total", "step", "eta_s")}
    if not task.capability.startswith("media."):
        return None
    return media_progress(home, task.ticket_id, since=run.started_at.timestamp())


def _average_seconds(store: Any) -> dict[tuple[str, str], float]:
    """Mean observed duration per (component, skill) pair, used to estimate steps that have no counter."""
    out: dict[tuple[str, str], float] = {}
    try:
        for s in store.all_stats():
            if s.runs and s.total_duration_s > 0:
                out[(s.component_id, s.capability)] = s.total_duration_s / s.runs
    except Exception:  # missing stats must never prevent a ticket from being displayed
        pass
    return out


def estimate_progress(task: Task, last_run: Run | None, progress: dict[str, Any] | None, average_s: float | None = None, at: datetime | None = None) -> dict[str, Any]:
    """Progress and estimated remaining time of a running step.

    Three sources, from the most reliable to the most approximate:
    1. the counter supplied by the component (`done` / `total`) and its `eta_s`;
    2. otherwise, the mean duration actually observed for this component x skill pair,
       compared with the time elapsed since the run started;
    3. otherwise nothing: the browser shows an indeterminate bar without remaining time.
    A mean is only an estimate: the interface flags it with a leading approximation sign.
    """
    empty = {"eta_s": None, "percent": None}
    if task.status != TaskStatus.RUNNING or last_run is None:
        return empty
    at = at or now()
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    started = last_run.started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    elapsed = max(0.0, (at - started).total_seconds())
    percent: int | None = None
    eta_s: float | None = None
    if isinstance(progress, dict):
        done, total = progress.get("done"), progress.get("total")
        if isinstance(done, (int, float)) and isinstance(total, (int, float)) and total > 0:
            percent = int(max(0, min(100, round(100 * done / total))))
        raw = progress.get("eta_s")
        if isinstance(raw, (int, float)) and raw >= 0:
            eta_s = float(raw)
    if eta_s is None and average_s and average_s > 0:
        eta_s = max(0.0, float(average_s) - elapsed)
        if percent is None:
            percent = int(max(3, min(97, round(100 * elapsed / average_s))))
    if percent is None and eta_s is not None and elapsed + eta_s > 0:
        percent = int(max(3, min(97, round(100 * elapsed / (elapsed + eta_s)))))
    return {"eta_s": round(eta_s, 1) if eta_s is not None else None, "percent": percent}


def executions(store: Any, registry: Any, home: str | Path, ticket_id: str) -> list[dict[str, Any]]:
    home = Path(home)
    runs: dict[str, list[Run]] = {}
    for r in store.find(Run, ticket_id=ticket_id):
        runs.setdefault(r.task_id, []).append(r)
    names: dict[str, str] = {a.id: a.name for a in store.find(Artifact, ticket_id=ticket_id)}
    averages = _average_seconds(store)
    out = []
    for t in store.find(Task, ticket_id=ticket_id):
        mine = sorted(runs.get(t.id, []), key=lambda r: r.started_at)
        last = mine[-1] if mine else None
        manifest = registry.components.get(last.component_id) if last else None
        progress = _progress(home, t, last) if last and t.status == TaskStatus.RUNNING else None
        estimate = estimate_progress(t, last, progress, averages.get((last.component_id, t.capability)) if last else None)
        out.append(
            {
                "task_id": t.id,
                "title": t.title,
                "capability": t.capability,
                "status": str(t.status),
                "depends_on": t.depends_on,
                "component": last.component_id if last else None,
                "runs": len(mine),
                "interrupted": sum(r.status == RunStatus.INTERRUPTED for r in mine),
                "attempts": t.attempts,
                "seconds": round(sum(r.metrics.get("duration_s", 0.0) for r in mine), 1),
                "progress": progress,
                "eta_s": estimate["eta_s"],
                "percent": estimate["percent"],
                # GPU footprint of the component that carried (or carries) this step: the manifest request;
                # the actual reservation in progress is in the ticket's resources.leases.
                "gpu_vram_mb": int(manifest.requirements.gpu_vram_mb) if manifest else 0,
                "resume": manifest.resume if manifest else None,
                "error": last.error if last and last.status == RunStatus.FAILED else "",
                "artifacts": [names[a] for a in t.artifact_ids if a in names],
            }
        )
    return out
