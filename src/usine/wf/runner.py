"""Run a workflow: topological execution, partial runs and resumption, alternatives, traceability.

  * every node runs in its own folder <run>/nodes/<id>/; its result and the key that produced it go to <run>/state.json after each
    node. Run again on the same folder and the nodes whose key (operation + arguments + input files) is unchanged are REUSED, the
    first one that changed or failed runs again: a crash, a card taken by the production, a stopped run lose nothing already made.
  * a node may name `alternatives` (other operations/arguments tried when the first cannot run here or fails) and a `passthrough` (the
    node's own input is returned when an optional step could not run).
  * <run>/trace.jsonl is the log of events; <run>/provenance.json says, for every produced file, which operation made it, with what
    arguments, from which files, how long it took (and the sha1 of each), so any result can be explained afterwards.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import ops as O
from .store import ref_of, topo_order, validate


@dataclass
class RunResult:
    status: str  # done | partial | failed
    outputs: dict[str, Any] = field(default_factory=dict)
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    run_dir: Path | None = None
    failed_node: str | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "outputs": self.outputs, "nodes": self.nodes, "failed_node": self.failed_node, "error": self.error}


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def _is_file(v: Any) -> bool:
    return isinstance(v, str) and len(v) < 400 and Path(v).is_file()


def _fingerprint(v: Any) -> Any:
    """Arguments as a key: a file stands for its identity (path, size, mtime), a list/dict for its parts."""
    if isinstance(v, (list, tuple)):
        return [_fingerprint(x) for x in v]
    if isinstance(v, dict):
        return {k: _fingerprint(x) for k, x in sorted(v.items())}
    if _is_file(v):
        s = Path(v).stat()
        return ["file", v, s.st_size, s.st_mtime_ns]
    return v


def _files_of(v: Any) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [f for x in v for f in _files_of(x)]
    return [v] if _is_file(v) else []


def _resolve(value: Any, wf_inputs: dict[str, Any], results: dict[str, Any]) -> Any:
    r = ref_of(value)
    if r is None:
        return value
    return wf_inputs[r[1]] if r[0] == "in" else results[r[1]]


class _Trace:
    def __init__(self, run_dir: Path):
        self.file = run_dir / "trace.jsonl"

    def __call__(self, event: str, **kw: Any) -> None:
        with self.file.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time(), 2), "event": event, **kw}, ensure_ascii=False, default=str) + "\n")


def run(wf: dict[str, Any], inputs: dict[str, Any], env: O.Env, run_dir: str | Path, registry: dict[str, O.Op] | None = None,
        resume: bool = True) -> RunResult:
    reg = registry if registry is not None else O.REGISTRY
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    trace = _Trace(run_dir)
    problems = validate(wf, reg)
    if problems:
        return RunResult("failed", run_dir=run_dir, error="invalid workflow: " + problems[0])
    missing = [k for k in (wf.get("inputs") or {}) if k not in inputs]
    if missing:
        return RunResult("failed", run_dir=run_dir, error=f"missing workflow input(s): {', '.join(missing)}")
    state_file = run_dir / "state.json"
    state: dict[str, Any] = json.loads(state_file.read_text(encoding="utf-8")) if resume and state_file.is_file() else {}
    results: dict[str, Any] = {}
    nodes: dict[str, dict[str, Any]] = {}
    prov: dict[str, Any] = {"workflow": wf.get("name"), "version": wf.get("version"), "inputs": {k: _files_of(v) for k, v in inputs.items()}, "nodes": {}}
    trace("start", workflow=wf.get("name"), version=wf.get("version"))

    def finish(status: str, failed: str | None = None, error: str = "") -> RunResult:
        state_file.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
        (run_dir / "provenance.json").write_text(json.dumps(prov, indent=1, default=str), encoding="utf-8")
        outs = {k: results.get(t) for k, t in (wf.get("outputs") or {}).items()} if status == "done" else {}
        trace("end", status=status, failed=failed, error=error)
        return RunResult(status, outs, nodes, run_dir, failed, error)

    for node in topo_order(wf):
        nid = node["id"]
        up_failed = [t for v in (node.get("args") or {}).values() if (r := ref_of(v)) and r[0] == "ref" and (t := r[1]) not in results]
        if up_failed:
            nodes[nid] = {"status": "skipped", "reason": f"{up_failed[0]} did not produce"}
            continue
        candidates = [{"op": node["op"], "args": node.get("args") or {}}] + list(node.get("alternatives") or [])
        last_err = ""
        unavail = False
        for ci, cand in enumerate(candidates):
            o = reg.get(cand["op"])
            if o is None:
                last_err = f"unknown operation {cand['op']}"
                continue
            args = {**o.defaults, **{k: _resolve(v, inputs, results) for k, v in (cand.get("args") or {}).items()}}
            ok, why = O.available(o, env.hw)
            if not ok:
                last_err = f"{o.name} cannot run here: {why}"
                unavail = True
                trace("unavailable", node=nid, op=o.name, why=why)
                continue
            key = hashlib.sha1(json.dumps([o.name, _fingerprint(args)], sort_keys=True, default=str).encode()).hexdigest()[:16]
            prev = state.get(nid)
            if prev and prev.get("key") == key and prev.get("status") == "done" and all(Path(f).is_file() for f in _files_of(prev.get("output"))):
                results[nid] = prev["output"]
                nodes[nid] = {"status": "reused", "op": o.name, "key": key}
                trace("reused", node=nid, op=o.name)
                break
            node_env = O.Env(workdir=run_dir / "nodes" / nid, home=env.home, log=env.log, deadline=env.deadline, hw=env.hw, gate=env.gate, seed=env.seed)
            node_env.workdir.mkdir(parents=True, exist_ok=True)
            t0 = time.monotonic()
            trace("run", node=nid, op=o.name, alt=ci, args={k: (v if not isinstance(v, str) or len(v) < 200 else v[:200]) for k, v in args.items()})
            try:
                out = o.run(node_env, args)
            except O.OpError as e:
                last_err = f"{o.name}: {e}"
                unavail = unavail or isinstance(e, O.Unavailable)
                trace("error", node=nid, op=o.name, error=str(e)[:500], unavailable=isinstance(e, O.Unavailable))
                continue
            except Exception as e:  # noqa: BLE001 - an operation bug must not kill the run: it is a failed node, with its message
                last_err = f"{o.name}: {type(e).__name__}: {e}"
                trace("error", node=nid, op=o.name, error=last_err[:500])
                continue
            bad = [f for f in _files_of(out) if not Path(f).is_file()]
            if out is None or bad:
                last_err = f"{o.name} reported success but produced no file"
                continue
            dt = round(time.monotonic() - t0, 2)
            results[nid] = out
            state[nid] = {"key": key, "status": "done", "output": out, "op": o.name, "seconds": dt}
            nodes[nid] = {"status": "done", "op": o.name, "key": key, "seconds": dt, "alternative": ci or None, "provider": o.provider}
            prov["nodes"][nid] = {"op": o.name, "provider": o.provider, "seconds": dt, "alternative": bool(ci), "key": key,
                                  "args": {k: v for k, v in args.items() if not _is_file(v)},
                                  "from": _files_of(args), "made": {f: _sha1(Path(f)) for f in _files_of(out)}}
            trace("done", node=nid, op=o.name, seconds=dt)
            state_file.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
            break
        else:
            pt = node.get("passthrough")
            if pt and (node.get("args") or {}).get(pt) is not None:
                results[nid] = _resolve(node["args"][pt], inputs, results)
                nodes[nid] = {"status": "passthrough", "op": node["op"], "reason": last_err}
                trace("passthrough", node=nid, reason=last_err)
                continue
            nodes[nid] = {"status": "failed", "op": node["op"], "error": last_err, "unavailable": unavail}
            return finish("partial" if results else "failed", nid, last_err)
    return finish("done")
