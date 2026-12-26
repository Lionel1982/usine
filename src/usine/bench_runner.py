"""Launching a model bench from the Models page.

The bench (the old factory's bench command) pauses the whole factory while it runs (a PAUSE file, then it waits for the current ticket to end,
then it unloads every model from the graphics card). So it is started as a SEPARATE PROCESS, never inside the factory, and only
after an explicit confirmation that says how long the production stops.

What this module does: validate the request, build the command line, start the process, remember it (one job file per bench),
and report its progress from the bench's own result file. It never decides anything about the models.

Only the developer role ("coder") has a bench today: it replays real tickets with Aider. For every other role the answer is
"no bench exists for this role", so that a button never promises something that cannot run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .backlog_map import (
    K_BENCH_ADDED,
    K_BENCH_ATTEMPT,
    K_BENCH_GPU_TEMP,
    K_BENCH_MODEL,
    K_BENCH_OUT_OF_SCOPE,
    K_BENCH_REMOVED,
    K_BENCH_SECONDS,
    K_BENCH_SPEED,
    K_BENCH_TOKENS_IN,
    K_BENCH_TOKENS_OUT,
    K_BENCH_VRAM,
    LEGACY_BENCH_COMMAND,
    LEGACY_BENCH_LOG_PREFIX,
    LEGACY_BENCH_MODEL_OPTION,
    LEGACY_BENCH_TRIALS_OPTION,
)

BENCH_ROLES = ("coder",)  # roles that have a bench
MIN_PER_TRIAL = 4  # rough minutes per trial, for the warning only (measured on 28/11: 40 s to 15 min)
def reference_tickets() -> int:
    """How many tickets the bench replays when no list is given: the length of its own default list, read from the bench module
    (it was 4 here by assumption, and the real list holds 9: the estimate was 2 to 3 times too short)."""
    try:
        from .repo.bench import CAS_STUDIO

        return len(CAS_STUDIO) or 4
    except Exception:  # the bench module cannot be imported: keep a conservative figure rather than fail the page
        return 4


DEFAULT_TICKETS = reference_tickets()
MAX_TRIALS = 5
CREATE_NO_WINDOW = 0x08000000


class BenchRefused(ValueError):
    """A bench that cannot be started, with the reason shown on the page."""


@dataclass(frozen=True)
class BenchRequest:
    role: str
    model: str
    project: str
    trials: int = 1
    tickets: tuple[str, ...] = ()


def estimate_minutes(trials: int, tickets: int = DEFAULT_TICKETS) -> int:
    return max(1, trials * max(1, tickets)) * MIN_PER_TRIAL


def validate(req: BenchRequest, known_models: set[str] | None, projects_with_loop: set[str], running: list[dict[str, Any]]) -> None:
    if req.role not in BENCH_ROLES:
        raise BenchRefused(f"no bench exists for the role {req.role!r} yet (only: {', '.join(BENCH_ROLES)})")
    if known_models is not None and req.model not in known_models:
        raise BenchRefused(f"{req.model!r} is neither installed in Ollama nor in the bench list")
    if req.project not in projects_with_loop:
        raise BenchRefused(f"project {req.project!r} has no ticket loop: the bench replays its tickets")
    if not 1 <= req.trials <= MAX_TRIALS:
        raise BenchRefused(f"trials must be between 1 and {MAX_TRIALS}")
    if any(j.get("alive") for j in running):
        raise BenchRefused("a bench is already running: one at a time (they all pause the factory)")


def command(exe: str, req: BenchRequest, home: str | None = None) -> list[str]:
    """usine --home H <bench command> <project> <model option> <model> <trials option> N [--tickets A,B]. No shell: each item is one argument."""
    cmd = [exe]
    if home:
        cmd += ["--home", home]
    cmd += [*LEGACY_BENCH_COMMAND, req.project, LEGACY_BENCH_MODEL_OPTION, req.model, LEGACY_BENCH_TRIALS_OPTION, str(req.trials)]
    if req.tickets:
        cmd += ["--tickets", ",".join(req.tickets)]
    return cmd


def jobs_dir(home: Path, create: bool = False) -> Path:
    """The folder of job files. Reading never creates it: only starting a bench does."""
    d = home / "bench_jobs"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # raw bytes: the console code page is not UTF-8 and the process name may hold any character; only the PID matters
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, creationflags=CREATE_NO_WINDOW).stdout
        return f'"{pid}"'.encode("ascii") in (out or b"")  # out is None when the command could not be read: not alive, never a crash
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def list_jobs(home: Path) -> list[dict[str, Any]]:
    out = []
    d = jobs_dir(home)
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        j["alive"] = pid_alive(int(j.get("pid", 0)))
        j["file"] = f.name
        out.append(j)
    return out


def progress(job: dict[str, Any], results_file: Path | list[Path] | None) -> dict[str, Any]:
    """Trials done since the job started (same source as detail(): the bench's own log first, the result file as a complement)."""
    rows = _trials(job, results_file)
    return {"done": len(rows), "ok": sum(1 for r in rows if r.get("ok")), "expected": job["trials"] * job.get("n_tickets", DEFAULT_TICKETS)}


def start(home: Path, req: BenchRequest, exe: str, known_models: set[str] | None, projects_with_loop: set[str], popen=subprocess.Popen) -> dict[str, Any]:
    validate(req, known_models, projects_with_loop, list_jobs(home))
    stamp = time.strftime("%Y%m%d_%H%M%S")
    log = jobs_dir(home, create=True) / f"{stamp}_{req.role}.log"
    cmd = command(exe, req, str(home))
    with open(log, "ab") as lf:
        proc = popen(cmd, stdout=lf, stderr=lf, cwd=str(home), creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
    job = {
        "id": f"{stamp}_{req.role}", "role": req.role, "model": req.model, "project": req.project, "trials": req.trials,
        "n_tickets": len(req.tickets) or DEFAULT_TICKETS, "pid": proc.pid, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "log": str(log), "minutes_estimated": estimate_minutes(req.trials, len(req.tickets) or DEFAULT_TICKETS),
    }
    (jobs_dir(home, create=True) / f"{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    return job


def stop(home: Path, job_id: str, killer=None) -> dict[str, Any]:
    """Stop a running bench. The bench itself lifts the PAUSE file in its `finally`; if it is killed hard the file is removed here."""
    jobs = {j["id"]: j for j in list_jobs(home)}
    if job_id not in jobs:
        raise BenchRefused(f"no such bench: {job_id}")
    j = jobs[job_id]
    if not j["alive"]:
        return {"stopped": False, "reason": "already finished"}
    if killer is None:
        subprocess.run(["taskkill", "/PID", str(j["pid"]), "/T", "/F"], capture_output=True, creationflags=CREATE_NO_WINDOW) if os.name == "nt" else os.kill(j["pid"], 15)
    else:
        killer(j["pid"])
    return {"stopped": True, "pid": j["pid"]}


def default_exe() -> str:
    """The `usine` command of the running installation (next to the interpreter)."""
    scripts = Path(sys.executable).parent
    exe = scripts / ("usine.exe" if os.name == "nt" else "usine")
    return str(exe)


# phases of a bench, in order, as the bench process prints them (see usine.repo.bench)
PHASE_WAITING = "waiting"  # waiting for the factory to pause (the current ticket must end first)
PHASE_RUNNING = "running"  # trials are being measured
PHASE_DONE = "done"
PHASE_STOPPED = "stopped"  # the process is gone before every expected trial was measured
LOG_TAIL_CHARS = 4000
LOG_ROW_PREFIX = LEGACY_BENCH_LOG_PREFIX  # the bench prints each finished trial as `<prefix>{json}`


def _rows_of(text: str, model: str, since: str, prefix: str = "") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        if prefix:
            if not line.startswith(prefix):
                continue
            line = line[len(prefix):]
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict) and r.get(K_BENCH_MODEL) == model and str(r.get("t", "")) >= since:
            rows.append(r)
    return rows


def _trials(job: dict[str, Any], results_file: Path | list[Path] | None) -> list[dict[str, Any]]:
    """The trials this job measured. The bench prints each finished trial in its own log as it goes (`<prefix>{...}`), while
    the shared result file is not updated until later (13/12: 9 trials in the log, none in the file), so the log comes first
    and the result file only fills what the log does not have."""
    log = Path(job.get("log", ""))
    rows = _rows_of(log.read_text(encoding="utf-8", errors="replace"), job["model"], job["started"], LOG_ROW_PREFIX) if log.is_file() else []
    files = results_file if isinstance(results_file, list) else ([results_file] if results_file else [])
    seen = {(r.get("ticket"), r.get(K_BENCH_ATTEMPT), r.get("t")) for r in rows}
    for rf in files:
        if rf and Path(rf).exists():
            for r in _rows_of(Path(rf).read_text(encoding="utf-8-sig"), job["model"], job["started"]):
                key = (r.get("ticket"), r.get(K_BENCH_ATTEMPT), r.get("t"))
                if key not in seen:
                    seen.add(key)
                    rows.append(r)
    return sorted(rows, key=lambda r: str(r.get("t", "")))


def _phase(job: dict[str, Any], done: int, expected: int, log_text: str) -> str:
    if not job["alive"]:
        return PHASE_DONE if done >= expected else PHASE_STOPPED
    return PHASE_RUNNING if done > 0 or "serie" in log_text else PHASE_WAITING


def detail(job: dict[str, Any], results_file: Path | list[Path] | None, now: float | None = None) -> dict[str, Any]:
    """Everything the bench screen shows: phase, elapsed and remaining time, one line per measured trial, the end of the log."""
    rows = _trials(job, results_file)
    expected = job["trials"] * job.get("n_tickets", DEFAULT_TICKETS)
    log_path = Path(job.get("log", ""))
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    started = time.mktime(time.strptime(job["started"], "%Y-%m-%d %H:%M:%S"))
    now = time.time() if now is None else now
    elapsed = max(0, int(now - started))
    done = len(rows)
    phase = _phase(job, done, expected, log_text)
    remaining = None
    if phase == PHASE_RUNNING and done:
        remaining = int(elapsed / done * (expected - done))
    elif phase in (PHASE_WAITING, PHASE_RUNNING):
        remaining = max(0, job.get("minutes_estimated", 0) * 60 - elapsed)
    return {
        "job": {k: job.get(k) for k in ("id", "role", "model", "project", "trials", "n_tickets", "started", "minutes_estimated", "pid", "alive")},
        "phase": phase,
        "elapsed_s": elapsed,
        "remaining_s": remaining,
        "done": done,
        "ok": sum(1 for r in rows if r.get("ok")),
        "expected": expected,
        "trials": [
            {
                "t": r.get("t"), "ticket": r.get("ticket"), "attempt": r.get(K_BENCH_ATTEMPT), "ok": bool(r.get("ok")),
                "seconds": r.get(K_BENCH_SECONDS), "tokens_in": r.get(K_BENCH_TOKENS_IN), "tokens_out": r.get(K_BENCH_TOKENS_OUT),
                "tokens_per_s": r.get(K_BENCH_SPEED), "lines_added": r.get(K_BENCH_ADDED), "lines_removed": r.get(K_BENCH_REMOVED),
                "gpu_temp_c": r.get(K_BENCH_GPU_TEMP), "vram_mb": r.get(K_BENCH_VRAM),
                "out_of_scope": r.get(K_BENCH_OUT_OF_SCOPE) or [],
            }
            for r in rows
        ],
        "log_tail": log_text[-LOG_TAIL_CHARS:],
    }
