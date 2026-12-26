"""Any local script or application, run as a subprocess.

config:
  command = ["python", "make_cards.py", "--in", "{inputs_file}", "--out", "{out_dir}"]
  cwd     = "D:/work/regnes"          (optional; placeholders allowed)
  env     = {"KEY": "value"}          (optional, added to the environment)
  check   = ["python", "--version"]   (optional availability probe)

Protocol (kept deliberately simple so any language can implement it):
  - inputs are written to {inputs_file} (JSON: {"inputs": ..., "params": ...});
  - the program may write {outputs_file} (JSON object) -> outputs; otherwise stdout -> outputs.text;
  - every file it writes into {out_dir} becomes an artifact named after the file;
  - a non-zero exit code is a failure; the stderr tail is reported. Exit 75 means "try again later" (the same
    component, after a pause);
  - {progress_file} (env USINE_PROGRESS_FILE): write {"done": 2, "total": 5, "step": "..."} there to show progress;
  - {state_dir} (env USINE_STATE_DIR): a folder kept between the runs of the same step, to resume where it stopped.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from ..contracts import ComponentManifest
from ..host import kill_tree
from .base import Adapter, AdapterError, Result, RunContext, TransientError, render


class SubprocessAdapter(Adapter):
    name = "subprocess"

    def check(self, manifest: ComponentManifest) -> tuple[bool, str]:
        cfg = manifest.execution.config
        cmd = cfg.get("check") or cfg.get("command")
        if not cmd:
            return False, "no command configured"
        exe = cmd[0] if isinstance(cmd, list) else str(cmd).split()[0]
        if "{" in exe:
            return True, "command is templated"
        if not shutil.which(exe) and not os.path.exists(exe):
            return False, f"{exe} not found"
        if cfg.get("check"):
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=20, shell=isinstance(cmd, str))
                return (r.returncode == 0, "ok" if r.returncode == 0 else r.stderr.decode(errors="replace")[-200:])
            except Exception as e:
                return False, str(e)
        return True, "ok"

    def run(self, manifest: ComponentManifest, ctx: RunContext) -> Result:
        cfg = manifest.execution.config
        out_dir = ctx.workdir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        inputs_file = ctx.workdir / "inputs.json"
        outputs_file = ctx.workdir / "outputs.json"
        inputs_file.write_text(json.dumps({"inputs": ctx.inputs, "params": ctx.params}, ensure_ascii=False, default=str), encoding="utf-8")
        values = {
            **{k: v for k, v in ctx.inputs.items() if isinstance(v, (str, int, float))},
            "inputs_file": str(inputs_file),
            "outputs_file": str(outputs_file),
            "out_dir": str(out_dir),
            "workdir": str(ctx.workdir),
            "state_dir": str(ctx.state()),
            "progress_file": str(ctx.progress_file or ctx.workdir / "progress.json"),
            "task_id": ctx.task.id,
            "ticket_id": ctx.task.ticket_id,
        }
        cmd = render(cfg.get("command"), values)
        if not cmd:
            raise AdapterError("no command configured")
        env = {**os.environ, **{k: str(v) for k, v in render(cfg.get("env", {}), values).items()}}
        env["PYTHONIOENCODING"] = "utf-8"
        env["USINE_STATE_DIR"] = values["state_dir"]
        env["USINE_PROGRESS_FILE"] = values["progress_file"]
        Path(values["progress_file"]).parent.mkdir(parents=True, exist_ok=True)
        cwd = render(cfg.get("cwd"), values) or str(ctx.workdir)
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=isinstance(cmd, str),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            start_new_session=os.name != "nt",
        )
        timeout = max(1.0, ctx.remaining_s)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as e:
            kill_tree(proc.pid)  # the whole tree: no grandchild (test server, browser) can block the factory
            proc.communicate(timeout=30)
            raise AdapterError(f"timeout after {timeout:.0f}s: process tree killed") from e
        stdout = out.decode("utf-8", errors="replace")
        stderr = err.decode("utf-8", errors="replace")
        ctx.log(stdout[-2000:])
        if proc.returncode == 75:
            raise TransientError(f"asked to be tried again: {(stderr or stdout)[-800:]}")
        if proc.returncode != 0:
            raise AdapterError(f"exit code {proc.returncode}: {(stderr or stdout)[-800:]}")
        outputs = {}
        if outputs_file.exists():
            try:
                outputs = json.loads(outputs_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise AdapterError(f"outputs file is not valid JSON: {e}") from e
        else:
            outputs = {"text": stdout.strip()}
        for f in sorted(out_dir.rglob("*")):
            if f.is_file():
                ctx.save_file(f.relative_to(out_dir).as_posix(), f)
        q = outputs.pop("_question", None) if isinstance(outputs, dict) else None
        new_tasks = outputs.pop("_new_tasks", []) if isinstance(outputs, dict) else []
        return Result(outputs=outputs, question=q, new_tasks=new_tasks, log=stdout[-2000:])
