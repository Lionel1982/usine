"""python -m usine.wf <command>  -- the native workflow engine from the command line (used for the real productions of 26/12).

  list                           operations, stored workflows (versions), ledger size
  solve  --image P --out DIR [--back P] [--side P] [--tags a,b] [--home DIR] [--no-comfy]   objective -> delivered model
  inspect GLB [--image P]        stage report of a model, defects and mark
  import-comfy NAME [--home DIR] import a ComfyUI graph as an operation
  improve NAME [--home DIR]      bake effective corrections into a new version
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="usine.wf")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "solve", "inspect", "import-comfy", "improve"):
        p = sub.add_parser(name)
        p.add_argument("target", nargs="?")
        p.add_argument("--home", default=str(Path.home() / ".usine"))
        p.add_argument("--image")
        p.add_argument("--back")
        p.add_argument("--side")
        p.add_argument("--out")
        p.add_argument("--tags", default="")
        p.add_argument("--no-comfy", action="store_true")
        p.add_argument("--goal", default="3d.image_to_model")
        p.add_argument("--attempts", type=int, default=6)
    a = ap.parse_args(argv)
    from .. import wf as W
    from . import hardware, inspect3d, learning, ops, solver
    from .store import WorkflowStore

    home = Path(a.home)
    W.load(home)
    store = WorkflowStore(home)
    if a.cmd == "list":
        print(json.dumps({"operations": {k: o.spec() for k, o in sorted(ops.REGISTRY.items())},
                          "workflows": {n: store.index(n)["current"] for n in store.names()}, "ledger_rows": len(store.ledger())}, indent=1, default=str))
    elif a.cmd == "inspect":
        rep = inspect3d.inspect_model(a.target, a.image)
        rep["defects"] = inspect3d.diagnose(rep)
        rep["quality"] = inspect3d.quality(rep["defects"])
        print(json.dumps(rep, indent=1, default=str))
    elif a.cmd == "import-comfy":
        print(json.dumps(W.ops_comfy.import_workflow(home, a.target), indent=1))
    elif a.cmd == "improve":
        print(json.dumps(learning.improve(store, a.target), indent=1))
    elif a.cmd == "solve":
        out = Path(a.out)
        hw = hardware.probe(home)
        if a.no_comfy:
            hw["comfy"] = False
        env = ops.Env(workdir=out / "w", home=home, hw=hw, deadline=time.monotonic() + 7200)
        pics = {"image": a.image}
        if a.back or a.side:
            pics = {"front": a.image}
            if a.back:
                pics["back"] = a.back
            if a.side:
                pics["side"] = a.side
        res = solver.solve(a.goal, pics, env, store, out, tags=[t for t in a.tags.split(",") if t], max_attempts=a.attempts)
        print(json.dumps({k: v for k, v in res.items() if k != "log"}, indent=1, default=str))
        return 0 if res["status"] == "passed" else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
