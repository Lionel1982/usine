"""Native workflow engine (26/12): typed operations -> composable, persistent, versioned graphs -> solver that inspects results and learns.

    ops.py        typed operations + providers (native, Blender, ComfyUI, any program) -- the vocabulary
    ops_native.py the factory's own operations;  ops_comfy.py  ComfyUI graphs imported as operations
    store.py      versioned workflows + the ledger of attempts;  runner.py  execution, partial runs, resumption, provenance
    compose.py    the factory designs chains from types;  inspect3d.py  what a result really is;  fixes.py  corrections per defect
    learning.py   what worked for which kind of request;  solver.py  objective -> delivered result
"""

from __future__ import annotations

from pathlib import Path

from . import ops as _ops
from . import ops_hull as _hull  # noqa: F401
from . import ops_native as _native  # noqa: F401 - registers the native operations
from .ops_comfy import register_known, runner_factory


def load(home: str | Path) -> dict[str, list[str]]:
    """Register every operation this factory has: native, the known ComfyUI graphs, the external ones imported earlier."""
    known = register_known()
    ext = _ops.load_externals(Path(home), runner_factory)
    return {"known": known, "external": ext, "all": sorted(_ops.REGISTRY)}
