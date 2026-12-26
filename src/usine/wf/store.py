"""Persistent, versioned workflows and the ledger of what they produced.

  <home>/workflows/<name>/v0001.json ...   every version is kept, never rewritten
  <home>/workflows/<name>/index.json       {"current": n, "versions": [{version, at, origin, parent, note}]}
  <home>/workflows/ledger.jsonl            one row per attempt: method, parameters, defects, mark, fix applied, what the fix cured

A workflow is a plain JSON document (provider-independent): nodes name OPERATIONS, never ComfyUI or Blender.

  {"name": "3d.image_to_model/native_inflate", "goal": "3d.image_to_model", "origin": "native|external|generated|improved",
   "inputs": {"image": "image"},
   "nodes": [{"id": "prep", "op": "image.prepare", "args": {"image": {"$in": "image"}}},
             {"id": "body", "op": "mesh.inflate", "args": {"image": {"$ref": "prep"}}}, ...],
   "outputs": {"mesh": "tex"}, "tags": ["object"]}
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import ops as O

_LOCK = threading.Lock()


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "workflow"


class WorkflowStore:
    def __init__(self, home: str | Path):
        self.root = Path(home) / "workflows"
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- versions
    def _dir(self, name: str) -> Path:
        return self.root / _slug(name)

    def names(self) -> list[str]:
        return sorted(json.loads((d / "index.json").read_text(encoding="utf-8"))["name"] for d in self.root.iterdir() if (d / "index.json").is_file())

    def index(self, name: str) -> dict[str, Any]:
        f = self._dir(name) / "index.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {"name": name, "current": 0, "versions": []}

    def save(self, wf: dict[str, Any], origin: str | None = None, parent: int | None = None, note: str = "") -> int:
        """Save `wf` as the next version of its name and make it current. Returns the version number."""
        problems = validate(wf)
        if problems:
            raise ValueError(f"workflow {wf.get('name')!r} is not valid: {problems[0]}")
        with _LOCK:
            idx = self.index(wf["name"])
            n = max((v["version"] for v in idx["versions"]), default=0) + 1
            doc = {**wf, "version": n, "origin": origin or wf.get("origin", "native"), "parent": parent, "note": note}
            d = self._dir(wf["name"])
            d.mkdir(parents=True, exist_ok=True)
            (d / f"v{n:04d}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
            idx["versions"].append({"version": n, "at": datetime.now(UTC).isoformat(), "origin": doc["origin"], "parent": parent, "note": note})
            idx["current"] = n
            (d / "index.json").write_text(json.dumps(idx, indent=1, ensure_ascii=False), encoding="utf-8")
        return n

    def load(self, name: str, version: int | None = None) -> dict[str, Any]:
        idx = self.index(name)
        v = version or idx["current"]
        f = self._dir(name) / f"v{v:04d}.json"
        if not v or not f.is_file():
            raise KeyError(f"unknown workflow {name!r} version {version}")
        return json.loads(f.read_text(encoding="utf-8"))

    def exists(self, name: str) -> bool:
        return bool(self.index(name)["versions"])

    def for_goal(self, goal: str) -> list[dict[str, Any]]:
        out = []
        for n in self.names():
            wf = self.load(n)
            if wf.get("goal") == goal:
                out.append(wf)
        return out

    def diff(self, name: str, a: int, b: int) -> list[str]:
        """What changed between two versions, as short sentences (nodes added/removed, arguments changed)."""
        wa, wb = self.load(name, a), self.load(name, b)
        na, nb = {n["id"]: n for n in wa["nodes"]}, {n["id"]: n for n in wb["nodes"]}
        out = [f"+ node {i} ({nb[i]['op']})" for i in nb if i not in na] + [f"- node {i} ({na[i]['op']})" for i in na if i not in nb]
        for i in na.keys() & nb.keys():
            if na[i]["op"] != nb[i]["op"]:
                out.append(f"~ node {i}: {na[i]['op']} -> {nb[i]['op']}")
            for k in sorted(set(na[i].get("args", {})) | set(nb[i].get("args", {}))):
                x, y = na[i].get("args", {}).get(k), nb[i].get("args", {}).get(k)
                if x != y:
                    out.append(f"~ {i}.{k}: {x!r} -> {y!r}")
        return out

    # ---------------------------------------------------------------- ledger
    @property
    def ledger_file(self) -> Path:
        return self.root / "ledger.jsonl"

    def record(self, row: dict[str, Any]) -> None:
        row = {"at": datetime.now(UTC).isoformat(), **row}
        with _LOCK, self.ledger_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def ledger(self, **where: Any) -> list[dict[str, Any]]:
        if not self.ledger_file.is_file():
            return []
        rows = []
        for line in self.ledger_file.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if all(r.get(k) == v for k, v in where.items()):
                rows.append(r)
        return rows


# ------------------------------------------------------------------ validation
def ref_of(value: Any) -> tuple[str, str] | None:
    """('in'|'ref', name) when an argument value points at a workflow input or at another node."""
    if isinstance(value, dict):
        if "$in" in value:
            return "in", value["$in"]
        if "$ref" in value:
            return "ref", value["$ref"]
    return None


def validate(wf: dict[str, Any], registry: dict[str, O.Op] | None = None) -> list[str]:
    """Problems of a workflow definition: unknown operation, missing or mistyped input, unknown reference, cycle, unreachable output."""
    reg = registry if registry is not None else O.REGISTRY
    problems: list[str] = []
    nodes = wf.get("nodes") or []
    ids = [n.get("id") for n in nodes]
    if len(set(ids)) != len(ids):
        problems.append("duplicate node ids")
    by_id = {n["id"]: n for n in nodes if "id" in n}
    types: dict[str, str] = {}
    for n in nodes:
        o = reg.get(n.get("op"))
        if o is None:
            problems.append(f"node {n.get('id')}: unknown operation {n.get('op')!r}")
            continue
        types[n["id"]] = o.output
    for n in nodes:
        o = reg.get(n.get("op"))
        if o is None:
            continue
        for name, want in o.inputs.items():
            if name not in (n.get("args") or {}):
                problems.append(f"node {n['id']} ({o.name}): input {name!r} is not given")
                continue
            r = ref_of(n["args"][name])
            if r is None:
                continue  # a literal path
            kind, target = r
            if kind == "in":
                have = (wf.get("inputs") or {}).get(target)
                if have is None:
                    problems.append(f"node {n['id']}: workflow input {target!r} does not exist")
                elif not O.accepts(have, want):
                    problems.append(f"node {n['id']}: input {name!r} wants {want}, workflow input {target!r} is {have}")
            else:
                if target not in by_id:
                    problems.append(f"node {n['id']}: refers to unknown node {target!r}")
                elif target in types and not O.accepts(types[target], want):
                    problems.append(f"node {n['id']}: input {name!r} wants {want}, node {target!r} makes {types[target]}")
    for n in nodes:
        o = reg.get(n.get("op"))
        for name, want in (o.optional if o else {}).items():
            r = ref_of((n.get("args") or {}).get(name))
            if r and r[0] == "in" and not O.accepts((wf.get("inputs") or {}).get(r[1], ""), want):
                problems.append(f"node {n['id']}: optional input {name!r} wants {want}")
    # cycles: depth-first over references
    state: dict[str, int] = {}

    def visit(i: str) -> bool:
        if state.get(i) == 1:
            return True
        if state.get(i) == 2:
            return False
        state[i] = 1
        for v in (by_id[i].get("args") or {}).values():
            r = ref_of(v)
            if r and r[0] == "ref" and r[1] in by_id and visit(r[1]):
                return True
        state[i] = 2
        return False

    if any(visit(i) for i in by_id):
        problems.append("the graph has a cycle")
    for name, target in (wf.get("outputs") or {}).items():
        if target not in by_id:
            problems.append(f"output {name!r} points at unknown node {target!r}")
    return problems


def topo_order(wf: dict[str, Any]) -> list[dict[str, Any]]:
    by_id = {n["id"]: n for n in wf["nodes"]}
    done: list[str] = []

    def visit(i: str) -> None:
        if i in done:
            return
        for v in (by_id[i].get("args") or {}).values():
            r = ref_of(v)
            if r and r[0] == "ref":
                visit(r[1])
        done.append(i)

    for i in by_id:
        visit(i)
    return [by_id[i] for i in done]


def now_s() -> float:
    return time.time()
