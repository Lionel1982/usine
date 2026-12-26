"""In-process Python component: config.callable = "package.module:function".

The function receives the RunContext and returns a Result, a dict of outputs, or None.
Functions can also be registered directly (tests, built-in components) with `register`.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..contracts import Artifact, ComponentManifest, Task
from .base import Adapter, AdapterError, Result, RunContext

_REGISTERED: dict[str, Callable[[RunContext], Any]] = {}


def _trace(message: str) -> None:
    try:
        root = os.environ.get("USINE_HOME") or os.getcwd()
        with open(os.path.join(root, "dispatch-trace.log"), "a", encoding="utf-8") as f:
            f.write(f"{time.time():.3f} pid={os.getpid()} python={sys.executable} source={__file__} {message}\n")
    except OSError:
        pass


def register(name: str, fn: Callable[[RunContext], Any]) -> None:
    _REGISTERED[name] = fn


def _resolve(ref: str) -> Callable[[RunContext], Any]:
    if ref in _REGISTERED:
        return _REGISTERED[ref]
    if ":" not in ref:
        raise AdapterError(f"callable {ref!r} must look like 'module:function'")
    mod, fn = ref.split(":", 1)
    try:
        return getattr(importlib.import_module(mod), fn)
    except (ImportError, AttributeError) as e:
        raise AdapterError(f"cannot load {ref}: {e}") from e


class PythonAdapter(Adapter):
    """config.callable = "module:function"; optional config.check = "module:function" taking
    (manifest, settings) and returning (ok, detail)."""

    name = "python"

    def __init__(self, settings: Any = None):
        self.settings = settings

    def check(self, manifest: ComponentManifest) -> tuple[bool, str]:
        try:
            _resolve(manifest.execution.config.get("callable", ""))
            chk = manifest.execution.config.get("check")
            if chk:
                return _resolve(chk)(manifest, self.settings)
            return True, "ok"
        except AdapterError as e:
            return False, str(e)

    def run(self, manifest: ComponentManifest, ctx: RunContext) -> Result:
        _trace(f"enter run component={manifest.id} adapter={manifest.execution.adapter} isolate={manifest.execution.config.get('isolate_worker')} run={ctx.run_id}")
        if manifest.execution.config.get("isolate_worker"):
            _trace(f"dispatch isolated component={manifest.id} run={ctx.run_id}")
            return self._run_isolated(manifest, ctx)
        _trace(f"dispatch thread_pool component={manifest.id} run={ctx.run_id}")
        fn = _resolve(manifest.execution.config.get("callable", ""))
        out = fn(ctx)
        if out is None:
            return Result()
        if isinstance(out, Result):
            return out
        if isinstance(out, dict):
            return Result(outputs=out)
        raise AdapterError(f"{manifest.id} returned {type(out).__name__}, expected Result or dict")

    def _run_isolated(self, manifest: ComponentManifest, ctx: RunContext) -> Result:
        _trace(f"enter _run_isolated component={manifest.id} run={ctx.run_id}")
        # An attachment created before any ticket exists (e.g. engine.create_request's own artifact, put_file with
        # no ticket_id) never carries this task's ticket_id, yet a non-isolated run still resolves it: the real
        # Store is queried without this filter whenever a capability asks for it by id (builtins/data.py's
        # _resolve_file). Ship both sets so the isolated worker's WorkerArtifacts.get() can find it too.
        by_ticket = ctx.artifacts.store.find(Artifact, ticket_id=ctx.task.ticket_id)
        orphaned = [a for a in ctx.artifacts.store.find(Artifact) if a.ticket_id is None]
        seen = {a.id for a in by_ticket}
        rows = [a.model_dump(mode="json") for a in [*by_ticket, *(a for a in orphaned if a.id not in seen)]]
        task_rows = [t.model_dump(mode="json") for t in ctx.artifacts.store.find(Task, ticket_id=ctx.task.ticket_id)]
        payload = {"callable": manifest.execution.config["callable"], "task": ctx.task.model_dump(mode="json"),
                   "inputs": ctx.inputs, "run_id": ctx.run_id, "workdir": str(ctx.workdir),
                   "artifact_root": str(ctx.artifacts.root), "artifacts": rows, "tasks": task_rows, "catalogue": ctx.catalogue}
        env = dict(os.environ)
        source_root = str(Path(__file__).resolve().parents[2])
        env["PYTHONPATH"] = source_root + os.pathsep + env.get("PYTHONPATH", "")
        # The isolated protocol is JSON with French/Unicode content (test logs, ✔/✖).
        # On Windows text pipes default to cp1252: both sides must speak UTF-8.
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        launch = ctx.workdir / "worker-launch.json"
        launch.write_text(json.dumps({"mode": "isolated", "module": "usine.python_worker", "executable": sys.executable}, indent=2), encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "-m", "usine.python_worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", cwd=str(ctx.workdir), env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        (ctx.workdir / "worker.pid").write_text(str(proc.pid), encoding="ascii")
        _trace(f"worker created pid={proc.pid} run={ctx.run_id}")
        ctx.log(f"isolated worker started pid={proc.pid} module=usine.python_worker")
        try:
            out, err = proc.communicate(json.dumps(payload, ensure_ascii=False), timeout=max(1.0, ctx.remaining_s))
        except subprocess.TimeoutExpired as e:
            from .subprocess_cmd import kill_tree
            kill_tree(proc.pid)
            proc.communicate(timeout=10)
            raise AdapterError(f"isolated worker timeout; pid {proc.pid} terminated") from e
        if proc.returncode != 0:
            raise AdapterError(f"isolated worker failed ({proc.returncode}): {(err or out)[-6000:]}")
        try:
            message = json.loads(out)
        except json.JSONDecodeError as e:
            raise AdapterError(f"isolated worker returned invalid protocol: {out[-1000:]}") from e
        if message.get("status") == "failed":
            # A normal capability failure (AdapterError, etc.) round-tripped as data: re-raise it here so the
            # orchestrator's retry/repair logic sees the same exception a non-isolated run would have raised.
            raise AdapterError(message.get("error", "isolated worker reported failure"))
        for item in message.get("produced", []):
            path = item.get("path")
            if path and os.path.isfile(path):
                ctx.save_file(item["name"], path)
        return Result.model_validate(message["result"])
