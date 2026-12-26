"""Isolated callable worker. Communication is a single JSON request/response."""
from __future__ import annotations

import importlib
import json
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

from .adapters.base import Result
from .contracts import Artifact, Task


class WorkerArtifacts:
    def __init__(self, root: Path, rows: list[dict], workdir: Path, task_rows: list[dict] | None = None):
        self.root, self.workdir = root, workdir
        self.store = SimpleNamespace(find=self.find, get=self.get, events=lambda **_: [])
        self.rows = [Artifact.model_validate(x) for x in rows]
        self.tasks = [Task.model_validate(x) for x in (task_rows or [])]

    def _rows_for(self, model):
        """20/12: this stub only ever knew Artifact rows -- any isolated callable that queried Task (review.py's
        _current/_model_defects, used by review.visual_compare) got Artifacts back instead and crashed with
        AttributeError ('Artifact' object has no attribute 'capability') the moment it read .capability. The
        isolated worker now also receives the ticket's Task rows (python_call.py's _run_isolated), so find()/get()
        can dispatch on which model was actually asked for, like the real Store does."""
        return self.tasks if model is Task else self.rows

    def find(self, model=None, **kw):
        rows = self._rows_for(model)
        if kw.get("ticket_id") is not None:
            rows = [a for a in rows if a.ticket_id == kw["ticket_id"]]
        if kw.get("task_id") is not None:
            rows = [a for a in rows if getattr(a, "task_id", None) == kw["task_id"]]
        if kw.get("status") is not None:
            rows = [a for a in rows if getattr(a, "status", None) == kw["status"]]
        return rows

    def get(self, model, id_=None):
        if id_ is None:  # legacy single-arg call: get(artifact_id)
            return next((a for a in self.rows if a.id == model), None)
        return next((a for a in self._rows_for(model) if a.id == id_), None)


    def path(self, art): return self.root / art.path
    def read_text(self, art): return self.path(art).read_text(encoding="utf-8")
    def latest(self, ticket_id, name):
        vals = [a for a in self.rows if a.ticket_id == ticket_id and a.name == name]
        return max(vals, key=lambda a: a.version) if vals else None
    def export(self, art, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.path(art).read_bytes())
        return dest


class WorkerContext:
    def __init__(self, p):
        self.task = Task.model_validate(p["task"])
        self.inputs = p["inputs"]
        self.run_id = p["run_id"]
        self.workdir = Path(p["workdir"])
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.deadline = 0.0
        self.params = self.task.params
        self.artifacts = WorkerArtifacts(Path(p["artifact_root"]), p.get("artifacts", []), self.workdir, p.get("tasks", []))
        self.catalogue = p.get("catalogue", {})
        self.settings = None
        self.produced = []

    @property
    def remaining_s(self):
        return 600.0

    def save_file(self, name, path, **_):
        src = Path(path)
        dst = self.workdir / "produced" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        self.produced.append({"name": name, "path": str(dst), "source": str(src)})
        return SimpleNamespace(id="worker:" + name)

    def save_text(self, name, text, **kw):
        dst = self.workdir / "produced" / kw.get("filename", name + ".md")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
        self.produced.append({"name": name, "path": str(dst), "source": str(dst)})
        return SimpleNamespace(id="worker:" + name)

    def save_json(self, name, obj, **kw):
        return self.save_text(name, json.dumps(obj, ensure_ascii=False), filename=kw.get("filename", name + ".json"))

    def state(self):
        p = self.workdir / "state"
        p.mkdir(exist_ok=True)
        return p
    def progress(self, *_, **__): pass
    def log(self, *_): pass


def main():
    p = json.load(sys.stdin)
    mod, fn = p["callable"].split(":", 1)
    ctx = WorkerContext(p)
    try:
        out = getattr(importlib.import_module(mod), fn)(ctx)
        result = out if isinstance(out, Result) else Result(outputs=out or {})
        payload = {"status": "succeeded", "result": result.model_dump(mode="json"), "produced": ctx.produced}
    except Exception as e:  # noqa: BLE001 -- a normal capability failure (AdapterError, etc.) must round-trip as
        # data, not as a crashed subprocess: the caller (python_call.py) tells the two apart by this "status" field,
        # not by the exit code, so the orchestrator's retry/repair logic (which expects an AdapterError) still runs.
        payload = {"status": "failed", "error_type": type(e).__name__, "error": str(e),
                   "traceback": traceback.format_exc()[-4000:], "produced": ctx.produced}
    print(json.dumps(payload, ensure_ascii=False), flush=True)

if __name__ == "__main__":
    main()
