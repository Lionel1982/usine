"""Typed operations: the vocabulary native workflows are written in (26/12, the owner: workflows independent of ComfyUI).

An operation has a name, typed inputs, one typed output, a PROVIDER (who executes it: the factory itself, Blender, ComfyUI, any other
program) and what it needs from the machine. A workflow never names a provider: it names operations. ComfyUI is one provider among
others: an imported ComfyUI graph becomes an operation (`register_external`) and sits in a native chain like any other.

This is NOT the capability registry (what a component can do for a planner: capability_registry.py) nor the orchestrator (the ticket
engine): it is the layer between them -- how a chain of operations is typed, checked, composed and run. A capability of the
registry can be exposed here by `capability_op`; the engine reaches this layer through the `workflow.native` capability.

Types: image, images, mesh_shape (geometry only), mesh_textured, mesh (either), report, text, number, any.
A value of an image/mesh type is the path of a file.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUBTYPES = {"mesh_shape": {"mesh"}, "mesh_textured": {"mesh", "mesh_shape"}, "images": {"image"}}


def accepts(have: str, want: str) -> bool:
    """A value of type `have` can feed an input that wants `want`."""
    return have == want or want == "any" or want in SUBTYPES.get(have, set())


class OpError(RuntimeError):
    """The operation ran and failed (bad input, tool error)."""


class Unavailable(OpError):
    """The operation cannot run NOW on this machine (provider absent, card busy): another way is looked for, nothing is blamed."""


@dataclass
class Env:
    """What an operation may use. Everything optional: the engine fills what it has, tests fill what they need."""
    workdir: Path
    home: Path | None = None
    log: Callable[[str], None] = print
    deadline: float | None = None  # time.monotonic() deadline
    hw: dict[str, Any] = field(default_factory=dict)  # vram_free_mb, ram_free_mb, comfy, blender, gpu_busy
    gate: Any = None  # host.GpuGate when running inside the factory
    seed: int | None = None


@dataclass
class Op:
    name: str
    inputs: dict[str, str]  # input name -> type
    output: str  # type of the result
    provider: str  # native | blender | comfy | external | ollama
    run: Callable[[Env, dict[str, Any]], Any]
    doc: str = ""
    cost: float = 1.0  # relative time/weight, used to compose the cheapest chain
    requires: dict[str, Any] = field(default_factory=dict)  # {"gpu_vram_mb": 8000} | {"blender": True} | {"comfy": True}
    defaults: dict[str, Any] = field(default_factory=dict)  # tunable parameters (not typed inputs) and their default values
    optional: dict[str, str] = field(default_factory=dict)  # inputs used when the workflow has one of that NAME (e.g. a back picture)
    traits: tuple[str, ...] = ()  # facts the inspection cannot see by itself, e.g. "invents_depth" (volume guessed from a silhouette)

    def spec(self) -> dict[str, Any]:
        return {"name": self.name, "inputs": self.inputs, "output": self.output, "provider": self.provider, "doc": self.doc,
                "cost": self.cost, "requires": self.requires, "defaults": self.defaults}


REGISTRY: dict[str, Op] = {}


def register(op: Op) -> Op:
    REGISTRY[op.name] = op
    return op


def op(name: str, inputs: dict[str, str], output: str, provider: str = "native", doc: str = "", cost: float = 1.0,
       requires: dict[str, Any] | None = None, defaults: dict[str, Any] | None = None, traits: tuple[str, ...] = (),
       optional: dict[str, str] | None = None):
    """Decorator: `@op("image.prepare", {"image": "image"}, "image")` registers `fn(env, args)`."""
    def wrap(fn: Callable[[Env, dict[str, Any]], Any]):
        register(Op(name, inputs, output, provider, fn, doc or (fn.__doc__ or "").strip().split("\n")[0], cost, requires or {}, defaults or {}, optional or {}, traits))
        return fn
    return wrap


def available(o: Op, hw: dict[str, Any]) -> tuple[bool, str]:
    """Can this operation run on this machine now? (Pure test on the hardware report: nothing is started.)"""
    need = o.requires
    if need.get("blender") and not hw.get("blender"):
        return False, "Blender is not installed"
    if need.get("comfy") and not hw.get("comfy"):
        return False, "ComfyUI is not installed"
    if need.get("gpu_vram_mb") and hw.get("vram_free_mb") is not None and hw["vram_free_mb"] < need["gpu_vram_mb"]:
        return False, f"the card has {hw['vram_free_mb']} MB free, {need['gpu_vram_mb']} needed"
    if need.get("gpu_idle") and hw.get("gpu_busy"):
        return False, "the card is in use by the factory's own production"
    return True, ""


# ------------------------------------------------------------------ external operations (an imported ComfyUI graph, any program)
def externals_file(home: Path) -> Path:
    return Path(home) / "workflows" / "_externals.json"


def load_externals(home: Path, runner_factory: Callable[[dict[str, Any]], Callable[[Env, dict[str, Any]], Any]]) -> list[str]:
    """Re-register the external operations saved by `save_external` (after a restart). `runner_factory(spec)` gives their callable."""
    f = externals_file(home)
    if not f.is_file():
        return []
    names = []
    for spec in json.loads(f.read_text(encoding="utf-8")):
        register(Op(spec["name"], spec["inputs"], spec["output"], spec["provider"], runner_factory(spec), spec.get("doc", ""),
                    spec.get("cost", 5.0), spec.get("requires", {}), spec.get("defaults", {})))
        names.append(spec["name"])
    return names


def save_external(home: Path, spec: dict[str, Any]) -> Path:
    f = externals_file(home)
    f.parent.mkdir(parents=True, exist_ok=True)
    rows = [r for r in (json.loads(f.read_text(encoding="utf-8")) if f.is_file() else []) if r["name"] != spec["name"]]
    rows.append(spec)
    f.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    return f
