"""ComfyUI as ONE provider of operations (26/12): an adapter, never the shape of the architecture.

A ComfyUI graph (API format, in the owner's workflow folders) is imported as an operation: its typed inputs (which LoadImage takes which
picture), its output type (shape only, or textured: read from the nodes of the graph), the tunable values the factory may correct
(guidance, steps, seed, resolution: found by node class, not by node number) and what it needs from the card. Once registered, the
operation sits in a native chain like any other; when ComfyUI is absent or the card is taken, the chain looks for another way.

Nothing here starts the Studio; the factory's own client (builtins.comfy) is used, as `media.workflow` does.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any

from . import ops as O

# What can be tuned on a graph, by node class (the node numbers change from one graph to the next).
TUNABLE = {"cfg": ("KSampler", "cfg"), "steps": ("KSampler", "steps"), "seed": ("KSampler", "seed"),
           "octree": ("VAEDecodeHunyuan3D", "octree_resolution"), "threshold": ("VoxelToMesh", "threshold"),
           "resolution": ("EmptyLatentHunyuan3Dv2", "resolution")}
TEXTURE_NODES = ("Texture", "PaintMesh", "ApplyTextureToMesh", "BakeTexture")


def set_by_class(graph: dict[str, Any], tune: dict[str, Any]) -> list[str]:
    """Set tunable values on every node of the matching class; returns what was set (for the trace)."""
    done = []
    for key, value in tune.items():
        if value is None or key not in TUNABLE:
            continue
        cls, field_ = TUNABLE[key]
        for nid, node in graph.items():
            if isinstance(node, dict) and node.get("class_type") == cls and field_ in (node.get("inputs") or {}) and not isinstance(node["inputs"][field_], list):
                node["inputs"][field_] = value
                done.append(f"{nid}.{field_}={value}")
    return done


def profile(graph: dict[str, Any]) -> dict[str, Any]:
    """From a graph: the LoadImage nodes (in order), whether it textures, whether it makes a 3D file."""
    loads = [nid for nid, n in graph.items() if isinstance(n, dict) and n.get("class_type") == "LoadImage"]
    classes = " ".join(str(n.get("class_type")) for n in graph.values() if isinstance(n, dict))
    return {"loads": loads, "makes_3d": any(c in classes for c in ("SaveGLB", "Save3D", "MeshToFile3D")),
            "textured": any(t in classes for t in TEXTURE_NODES)}


def _run(env: O.Env, spec: dict[str, Any], args: dict[str, Any]) -> str:
    from ..builtins import comfy as C
    from ..builtins import studio_media as S

    cf = C.Comfy()
    if not cf.alive() and not (Path(C.COMFY_DIR) / "main.py").is_file():
        raise O.Unavailable("ComfyUI is not installed and does not answer")
    values: dict[str, Any] = {}
    for name, field_key in spec["images"].items():
        if args.get(name) is None:
            raise O.OpError(f"{spec['name']}: input {name!r} is missing")
        values[field_key] = str(args[name])
    cf.ensure(env.gate, env.log)

    def to_input(v: Any, square: bool = False) -> Any:
        p = Path(str(v))
        return cf.to_input(p, f"wf_{int(time.time())}_{p.name}") if p.is_file() else v

    g = S.build_workflow(spec["workflow"], values, to_input, None, vary_seeds=True)
    tune = {**spec.get("tune", {}), **{k: args[k] for k in TUNABLE if args.get(k) is not None}}
    if tune.get("seed") is None:
        tune["seed"] = env.seed if env.seed is not None else random.SystemRandom().randint(1, 2**50)
    env.log(f"{spec['name']}: {', '.join(set_by_class(g, tune))}")
    left = max(60.0, (env.deadline - time.monotonic()) if env.deadline else 3600.0)
    files = [f for f in cf.outputs(cf.run(g, left, None)) if f.exists() and f.suffix.lower() in (".glb", ".gltf")]
    if not files:
        raise O.OpError(f"{spec['name']}: ComfyUI produced no 3D file")
    dest = env.workdir / files[-1].name
    env.workdir.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(files[-1].read_bytes())
    return str(dest)


def make_runner(spec: dict[str, Any]):
    def runner(env: O.Env, args: dict[str, Any]) -> str:
        return _run(env, spec, args)
    return runner


def register_graph(name: str, workflow: str, inputs: dict[str, str], output: str, tune: dict[str, Any] | None = None, doc: str = "",
                   cost: float = 8.0, vram_mb: int = 9000, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    """Make a ComfyUI workflow (by its name in the workflow folders) an operation. `inputs`: {operation input: 'node.field' of a
    LoadImage}. Returns the spec (persistable with ops.save_external)."""
    spec = {"name": name, "workflow": workflow, "images": inputs, "output": output, "tune": tune or {}, "doc": doc, "cost": cost,
            "provider": "comfy", "requires": {"comfy": True, "gpu_idle": True, "gpu_vram_mb": vram_mb},
            "inputs": {k: "image" for k in inputs}, "defaults": {**{k: None for k in TUNABLE}, **(defaults or {})}}
    O.register(O.Op(name, spec["inputs"], output, "comfy", make_runner(spec), doc, cost, spec["requires"], spec["defaults"]))
    return spec


def import_workflow(home: Path, workflow: str, name: str | None = None) -> dict[str, Any]:
    """Import one of the ComfyUI graphs found in the workflow folders as an operation, from the graph itself, and keep it."""
    from ..builtins import studio_media as S

    w = next((x for x in S.list_workflows() if x["name"] == workflow), None)
    if not w:
        raise O.OpError(f"unknown ComfyUI workflow {workflow!r}")
    g = json.loads(Path(w["file"]).read_text(encoding="utf-8-sig"))
    p = profile(g)
    if not p["makes_3d"]:
        raise O.OpError(f"{workflow}: not a 3D graph (no GLB output): only 3D graphs are imported as mesh operations here")
    inputs = {("image" if i == 0 else f"image{i + 1}"): f"{nid}.image" for i, nid in enumerate(p["loads"])}
    if len(inputs) == 2:
        inputs = {"front": f"{p['loads'][0]}.image", "back": f"{p['loads'][1]}.image"}
    spec = register_graph(name or f"comfy.{workflow}", workflow, inputs, "mesh_textured" if p["textured"] else "mesh_shape",
                          doc=f"ComfyUI graph {workflow} imported as an operation")
    O.save_external(home, spec)
    return spec


def runner_factory(spec: dict[str, Any]):
    return make_runner(spec)


# The 3D graphs the factory already knows, as operations. Tunables are what the factory corrects after a diagnosis; their defaults
# are the OFFICIAL ones of each model (Tencent's repository for Hunyuan: guidance 5, 50 steps), not the values saved in a template.
KNOWN = [
    # (operation, ComfyUI workflow, names of its pictures in LoadImage order, output, tune, cost, vram, doc)
    ("comfy.hunyuan_shape", "3d_hunyuan3d-v2.1", ["image"], "mesh_shape", {"cfg": 5.0, "steps": 50}, 6.0, 9000,
     "Hunyuan3D 2.1 (ComfyUI core): geometry only, from one matted picture. Official settings: guidance 5, 50 steps."),
    ("comfy.hunyuan_mv", "3d_hunyuan3d_multiview_to_model", ["front", "back"], "mesh_shape", {"cfg": 5.0, "steps": 50}, 7.0, 9000,
     "Hunyuan3D 2.0 multi-view: geometry from a front and a back picture."),
    ("comfy.pixal3d_trellis", "3d_pixal3d_trellis2_image_to_model", ["image"], "mesh_textured", {}, 9.0, 12000,
     "Pixal3D / Trellis.2 from one picture: textured model."),
    ("comfy.pixal3d_mv", "3d_pixal3d_multi_views", ["sheet"], "mesh_textured", {}, 10.0, 12000,
     "Pixal3D multi-view from a 2x2 turnaround sheet (front, left, back, right): textured model."),
]


def register_known() -> list[str]:
    """Register the known 3D graphs that exist in the workflow folders; the LoadImage nodes are read from the graph files."""
    from ..builtins import studio_media as S

    have = {w["name"]: w for w in S.list_workflows()}
    done = []
    for name, wf, pics, out, tune, cost, vram, doc in KNOWN:
        w = have.get(wf)
        if not w:
            continue
        loads = profile(json.loads(Path(w["file"]).read_text(encoding="utf-8-sig")))["loads"]
        if len(loads) < len(pics):
            continue
        spec = register_graph(name, wf, {p: f"{loads[i]}.image" for i, p in enumerate(pics)}, out, tune, doc, cost, vram)
        if pics == ["sheet"]:
            O.REGISTRY[name].inputs = {"sheet": "image_sheet"}
            spec["inputs"] = {"sheet": "image_sheet"}
        done.append(name)
    return done
