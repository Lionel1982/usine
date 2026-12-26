"""From an objective to a delivered result: choose a method, run it, LOOK at the result, correct or change method, keep what worked.

    diagnose the inputs  ->  choose a method (ledger + priors + what the machine can run now)  ->  run it as a workflow
    ->  inspect the result (mesh, silhouette against the picture, colour)  ->  diagnose  ->  a correction fitted to the defect,
        or another method  ->  ... until a result passes, or the attempts and the methods are exhausted (the BEST attempt is delivered,
        with its defects named: a best effort is never reported as a success)
    ->  every attempt goes to the ledger; a method that passes after corrections is saved as a new version of its workflow.

Rules kept here: a qualitative failure never reruns the same signature (workflow without its seed) ; a hardware refusal (card busy,
ComfyUI absent) is not a failure of the method and is not counted against it ; nothing waits for a human.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from . import compose, fixes, learning, runner
from . import inspect3d as I
from . import ops as O
from .store import WorkflowStore, validate


def _method_of(wf: dict[str, Any]) -> str:
    return wf.get("method") or next((n["op"] for n in wf["nodes"] if O.REGISTRY.get(n["op"], None) and O.REGISTRY[n["op"]].output.startswith("mesh")), wf["name"])


def candidates(store: WorkflowStore, goal: str, have: dict[str, str], hw: dict[str, Any], want: str = "mesh_textured") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(usable workflows, skipped) : stored workflows of the goal that fit the inputs + newly composed chains, one per method.
    `skipped` says why a method cannot run now (machine) -- it is neither tried nor blamed."""
    usable: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    for wf in store.for_goal(goal):
        if validate(wf) or any(t != have.get(k) and not O.accepts(have.get(k, ""), t) for k, t in (wf.get("inputs") or {}).items()):
            continue
        usable[_method_of(wf)] = wf
    for wf in compose.chains(want, have, None, goal=goal, include_unavailable=True):
        usable.setdefault(wf["method"], wf)
    out = []
    for m, wf in usable.items():
        blocked = [why for n in wf["nodes"] for ok, why in [O.available(O.REGISTRY[n["op"]], hw)] if not ok]
        if blocked:
            skipped.append({"method": m, "why": blocked[0]})
        else:
            out.append(wf)
    return out, skipped


def solve(goal: str, inputs: dict[str, str], env: O.Env, store: WorkflowStore, run_root: str | Path, tags: list[str] | None = None,
          reference: str | None = None, want: str = "mesh_textured", expected: str = "solid", max_attempts: int = 6,
          colour_matters: bool = True) -> dict[str, Any]:
    run_root = Path(run_root)
    run_root.mkdir(parents=True, exist_ok=True)
    tags = list(tags or [])
    have = {k: ("image_sheet" if k == "sheet" else "image") for k in inputs}
    ref = reference or next((inputs[k] for k in ("image", "front") if k in inputs), None) or next((v for k, v in inputs.items() if have[k] == "image"), None)
    log: list[str] = []
    note = lambda s: (log.append(s), env.log(s))  # noqa: E731
    rows = store.ledger()
    # ---- stage 1: the inputs
    stage_defects: list[dict[str, Any]] = []
    if ref:
        irep = I.inspect_image(ref)
        stage_defects = I.diagnose(irep)
        if stage_defects:
            note("input picture: " + "; ".join(f"{d['code']} ({d['evidence']})" for d in stage_defects))
    usable, skipped = candidates(store, goal, have, env.hw, want)
    for s in skipped:
        note(f"method {s['method']} not run now: {s['why']}")
    ranked = learning.rank([_method_of(w) for w in usable], rows, tags, {_method_of(w): w.get("version") for w in usable})
    by_method = {_method_of(w): w for w in usable}
    for r in ranked:
        note(f"method {r['method']}: expected mark {r['expected']} from {r['n']} past result(s){' -- ABANDONED: ' + r['why'] if r['abandoned'] else ''}")
    order = [r["method"] for r in ranked if not r["abandoned"]] or [r["method"] for r in ranked]
    attempts: list[dict[str, Any]] = []
    best: dict[str, Any] | None = None
    tried_sig: set[str] = set()
    n = 0
    for method in order:
        if n >= max_attempts or (env.deadline and time.monotonic() > env.deadline):
            break
        stored = by_method[method]
        base_version = stored.get("version")
        if not base_version:  # a composed chain is kept from its first use
            base_version = store.save(stored, origin="generated", note="composed by the factory for " + goal)
            stored = {**stored, "version": base_version}
        wf = stored
        # the input diagnosis acts BEFORE the first run of a method: no run is wasted on a picture known to be unfit
        if stage_defects and "image.prepare" not in {n_["op"] for n_ in wf["nodes"]}:
            fixed = fixes.prepare_input(wf, stage_defects, set())
            if fixed:
                wf = fixed[0]
                note(f"{method}: picture prepared before generation")
        tried_fixes: set[str] = set()
        prev: dict[str, Any] | None = None
        applied: tuple[str, dict[str, Any], list[str]] | None = None
        while n < max_attempts:
            sig = fixes.signature(wf)
            if sig in tried_sig:
                note(f"{method}: this exact variant was already tried, not repeated")
                break
            tried_sig.add(sig)
            n += 1
            run_dir = run_root / f"a{n:02d}_{method.replace('.', '-')}"
            t0 = time.monotonic()
            res = runner.run({**wf, "name": wf["name"]}, inputs, env, run_dir, resume=False)
            row: dict[str, Any] = {"goal": goal, "workflow": wf["name"], "version": wf.get("version"), "method": method, "method_version": base_version,
                                   "tags": tags, "attempt": n, "seconds": round(time.monotonic() - t0, 1), "fix": applied[0] if applied else None,
                                   "fix_args": applied[1] if applied else None, "fix_for": applied[2] if applied else None, "run_dir": str(run_dir)}
            if res.status != "done":
                hw_refusal = bool(res.nodes.get(res.failed_node or "", {}).get("unavailable"))
                row.update({"technical": False, "error": res.error[:300], "quality": None, "passed": False, "blamed": not hw_refusal})
                store.record(row)
                attempts.append({**row, "status": res.status})
                note(f"attempt {n} {method}: did not complete ({res.error[:160]})")
                break  # nothing to inspect: another method
            mesh = res.outputs["result"]
            rep = I.inspect_model(mesh, ref, expected, inputs.get("side"))
            defects = I.diagnose(rep)
            if any("invents_depth" in O.REGISTRY[n_["op"]].traits for n_ in wf["nodes"] if n_["op"] in O.REGISTRY):
                # the inspection sees a closed, well-proportioned, silhouette-true body: it cannot see that its volume was GUESSED from
                # one silhouette. For a character that is not a figurine (no back, no profile): a blocking defect; for a simple object it is a note.
                body = bool(learning._kinds(tags) & {"character", "creature", "animal"})
                defects.append({"code": "depth_invented", "severity": 1.0 if body else 0.1, "stage": "model",
                                "evidence": "the volume is guessed from one silhouette (rounded extrusion): no back, no profile, no relief"})
            if any("projects_colour" in O.REGISTRY[n_["op"]].traits for n_ in wf["nodes"] if n_["op"] in O.REGISTRY):
                share = I.side_share(mesh)
                rep["side_share"] = round(share, 3)
                if share > 0.25:
                    is_body = bool(learning._kinds(tags) & {"character", "creature", "animal"})
                    defects.append({"code": "colour_smeared", "severity": min(1.0, share / 0.5) * (1.0 if is_body else 0.25), "stage": "model",
                                    "evidence": f"{share:.0%} of the surface faces sideways: a picture projected from the front only smears the colour there"})
            q = I.quality(defects, colour_matters)
            ok = I.passed(defects, colour_matters)
            delta = fixed_now = None
            if prev:
                cmp = I.compare({"defects": prev["defects"], "quality": prev["quality"]}, {"defects": defects, "quality": q})
                delta, fixed_now = cmp["delta"], cmp["fixed"]
            row.update({"technical": True, "quality": q, "passed": ok, "defects": [d["code"] for d in defects], "delta": delta, "fixed": fixed_now, "blamed": True})
            store.record(row)
            att = {**row, "mesh": mesh, "report": {k: rep.get(k) for k in ("triangles", "extents", "depth_ratio", "plate_cover", "silhouette_iou", "side_iou", "open_edge_ratio", "pieces", "facts")},
                   "defect_detail": defects}
            attempts.append(att)
            note(f"attempt {n} {method}: mark {q} {'PASSED' if ok else 'refused'}; defects: {', '.join(d['code'] for d in defects) or 'none'}")
            if best is None or q > best["quality"]:
                best = att
            prev = {"defects": defects, "quality": q}
            if ok:
                if wf is not stored:
                    v = store.save({k: v for k, v in wf.items() if k not in ("version",)}, origin="improved", parent=base_version,
                                   note=f"passed after {applied[0] if applied else 'no fix'}" if applied else "passed")
                    note(f"{method}: the corrected workflow is kept as version {v}")
                return _finish(run_root, best, attempts, log, "passed", store, goal)
            # ---- correction fitted to what was seen, then another method
            cand = fixes.candidates(defects, store.ledger(), tried_fixes)
            made = None
            for name in cand:
                out = fixes.FIXES[name](wf, defects, tried_fixes)
                if out is None:
                    tried_fixes.add(name)
                    continue
                made = (name, out)
                break
            if made is None:
                note(f"{method}: no correction left for {', '.join(d['code'] for d in defects)}")
                break
            name, (wf2, args) = made
            if name in ("new_seed", "add_texture", "refine", "refine_proportions"):
                tried_fixes.add(name)
            applied = (name, args, [d["code"] for d in defects])
            note(f"{method}: correction '{name}' {args} for {', '.join(d['code'] for d in defects)}")
            wf = wf2
    return _finish(run_root, best, attempts, log, "best_effort" if best else "failed", store, goal)


def _finish(run_root: Path, best: dict[str, Any] | None, attempts: list[dict[str, Any]], log: list[str], status: str, store: WorkflowStore, goal: str) -> dict[str, Any]:
    delivered = None
    if best:
        delivered = run_root / "best.glb"
        shutil.copyfile(best["mesh"], delivered)
    summary = {"goal": goal, "status": status, "delivered": str(delivered) if delivered else None,
               "quality": best["quality"] if best else None, "remaining_defects": best["defects"] if best else [],
               "attempts": [{k: a.get(k) for k in ("attempt", "method", "workflow", "version", "quality", "passed", "defects", "fix", "fix_args", "fixed", "error", "seconds", "run_dir")} for a in attempts],
               "log": log}
    (run_root / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return summary
