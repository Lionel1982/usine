"""workflow.native: the factory builds, runs and improves its OWN workflows for an objective (26/12, the owner: autonomy of workflows).

The planner names an objective ("3d.image_to_model") and the pictures; the factory decides which operations to chain, whether to use
ComfyUI at all, looks at what comes out, corrects or changes method, and keeps what worked (see usine.wf.solver). The step delivers
the best model with its inspection report; a result that did not pass is delivered as such (status best_effort, defects named), never
as a success.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, Result, RunContext
from .studio_media import _as_list, _local_file


def run(ctx: RunContext) -> Result:
    from .. import wf
    from ..wf import hardware, ops, solver
    from ..wf.store import WorkflowStore

    goal = str(ctx.params.get("goal") or "3d.image_to_model")
    home = Path(ctx.settings.home)
    wf.load(home)
    pics: dict[str, str] = {}
    for key in ("image", "front", "back", "sheet"):
        for v in _as_list(ctx.inputs.get(key) if ctx.inputs.get(key) is not None else ctx.params.get(key)):
            p = _local_file(ctx, v)
            if p:
                pics[key] = str(p)
                break
    if not pics:
        raise AdapterError("workflow.native: inputs.image is required (a picture of the subject)")
    # a lone "front" is the image
    if "front" in pics and "image" not in pics and "back" not in pics:
        pics["image"] = pics.pop("front")
    hw = hardware.probe(home)
    env = ops.Env(workdir=ctx.workdir, home=home, log=ctx.log, deadline=time.monotonic() + max(60.0, ctx.remaining_s - 30), hw=hw, gate=ctx.gate)
    store = WorkflowStore(home)
    out = solver.solve(goal, pics, env, store, ctx.workdir / "native", tags=list(ctx.params.get("tags") or []),
                       want=str(ctx.params.get("want") or "mesh_textured"), expected=str(ctx.params.get("expected") or "solid"),
                       max_attempts=int(ctx.params.get("max_attempts") or 6))
    if not out.get("delivered"):
        raise AdapterError("workflow.native: no method produced a model: " + " | ".join(out["log"][-4:]))
    name = Path(str(ctx.params.get("save_as") or "model.glb")).name
    ids = [ctx.save_file(f"result/{name}", out["delivered"], kind="file", mime="model/gltf-binary").id]
    ids.append(ctx.save_json("result/native_workflow_report.json", {k: v for k, v in out.items() if k != "delivered"}).id)
    return Result(outputs={"files": ids, "status": out["status"], "quality": out["quality"], "remaining_defects": out["remaining_defects"]},
                  log=f"workflow.native {goal}: {out['status']} (mark {out['quality']}) after {len(out['attempts'])} attempt(s)")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    return True, "native workflows (Pillow; Blender and ComfyUI when present)"
