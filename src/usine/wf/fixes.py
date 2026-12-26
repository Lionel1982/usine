"""A correction adapted to the defect found -- never the same graph with the same parameters again.

Each fix takes the workflow that just produced a defective result and returns a CHANGED copy (or None when it does not apply): a
picture prepared, a generation setting moved, a repair added, a texture projected. `candidates` orders the fixes that fit the
defects seen, by how well each cured that defect before (learning.fix_rate), and the solver refuses any variant whose signature was
already tried for the method. The seed is the weakest correction: it is only offered once per method, after everything else.
"""

from __future__ import annotations

import copy
import random
from typing import Any

from . import learning
from . import ops as O

# defect -> fixes in the order they are tried when nothing is known about their rate (the ledger reorders them)
FOR_DEFECT: dict[str, list[str]] = {
    "backplate": ["prepare_input", "tune_generation", "new_seed"],
    "flat_slab": ["prepare_input", "tune_generation", "new_seed"],
    "stray_slab": ["refine", "tune_generation", "new_seed"],
    "fragments": ["refine", "tune_generation", "new_seed"],
    "copies": ["refine", "tune_generation", "new_seed"],
    "open_surface": ["refine", "tune_generation"],
    "no_colour": ["add_texture"],
    "no_uv": ["add_texture"],
    "silhouette_mismatch": ["prepare_input", "new_seed"],
    "proportion_aspect": ["prepare_input", "refine_proportions"],
    "proportion_head_large": ["refine_proportions"],
    "proportion_head_small": ["refine_proportions"],
    "proportion_legs": ["refine_proportions"],
    "input_bg_not_white": ["prepare_input"],
    "input_background": ["prepare_input"],
    "input_clipped": ["prepare_input"],
    "input_tight": ["prepare_input"],
    "input_small": ["prepare_input"],
    "views_inconsistent": [],  # not repairable here: another method (single view) is the answer
}


def _image_inputs(wf: dict[str, Any]) -> list[str]:
    return [k for k, t in (wf.get("inputs") or {}).items() if t == "image"]


def _main_image_input(wf: dict[str, Any]) -> str | None:
    pics = _image_inputs(wf)
    return next((k for k in ("image", "front") if k in pics), pics[0] if pics else None)


def _final(wf: dict[str, Any]) -> dict[str, Any]:
    return next(n for n in wf["nodes"] if n["id"] == wf["outputs"]["result"])


def _is_op(node: dict[str, Any], *names: str) -> bool:
    return node["op"] in names


def _next_id(wf: dict[str, Any], base: str) -> str:
    ids = {n["id"] for n in wf["nodes"]}
    if base not in ids:
        return base
    return next(f"{base}{i}" for i in range(2, 99) if f"{base}{i}" not in ids)


def prepare_input(wf: dict[str, Any], defects: list[dict[str, Any]], tried: set[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Matte the picture, centre it with a margin, on white: the generator then sees a subject, not a scene."""
    w = copy.deepcopy(wf)
    pics = _image_inputs(w)
    if not pics:
        return None
    preps = [n for n in w["nodes"] if n["op"] == "image.prepare"]
    if not preps:
        for inp in pics:
            prep = {"id": _next_id(w, "prep_" + inp), "op": "image.prepare", "args": {"image": {"$in": inp}}}
            for n in w["nodes"]:
                for k, v in (n.get("args") or {}).items():
                    if v == {"$in": inp}:
                        n["args"][k] = {"$ref": prep["id"]}
            w["nodes"].insert(0, prep)
        return w, {"margin": 0.10}
    margin = round(float(preps[0]["args"].get("margin") or 0.10) + 0.05, 2)
    if margin > 0.25:
        return None
    for prep in preps:
        prep["args"]["margin"] = margin
    return w, {"margin": margin}


def tune_generation(wf: dict[str, Any], defects: list[dict[str, Any]], tried: set[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Move the generation settings of a ComfyUI operation toward what the defect asks: a flatter, noisier or broken surface comes from
    over-guidance or too coarse an octree. Each call moves one more step (guidance down, finer octree), never back."""
    w = copy.deepcopy(wf)
    codes = {d["code"] for d in defects}
    for n in w["nodes"]:
        o = O.REGISTRY.get(n["op"])
        if not o or o.provider != "comfy" or "cfg" not in o.defaults:
            continue
        a = n.setdefault("args", {})
        cfg = float(a.get("cfg") or (o.defaults.get("cfg") or 5.0) or 5.0)
        change: dict[str, Any] = {}
        if codes & {"backplate", "flat_slab", "stray_slab", "fragments", "copies"} and cfg > 3.0:
            change["cfg"] = round(max(3.0, cfg - 1.0), 1)
        if codes & {"open_surface", "fragments", "silhouette_mismatch"} and (a.get("octree") or 256) < 384:
            change["octree"] = 384
        if not change:
            return None
        a.update(change)
        return w, change
    return None


def new_seed(wf: dict[str, Any], defects: list[dict[str, Any]], tried: set[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    w = copy.deepcopy(wf)
    for n in w["nodes"]:
        o = O.REGISTRY.get(n["op"])
        if o and "seed" in o.defaults:
            s = random.SystemRandom().randint(1, 2**50)
            n.setdefault("args", {})["seed"] = s
            return w, {"seed": s}
    return None


def refine(wf: dict[str, Any], defects: list[dict[str, Any]], tried: set[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    w = copy.deepcopy(wf)
    if any(n["op"] == "mesh.refine" for n in w["nodes"]):
        return None
    codes = {d["code"] for d in defects}
    fin = _final(w)
    ops = [x for c, x in (("fragments", "fragments"), ("stray_slab", "fragments"), ("copies", "fragments"), ("open_surface", "holes")) if c in codes]
    nid = _next_id(w, "refine")
    w["nodes"].append({"id": nid, "op": "mesh.refine", "args": {"mesh": {"$ref": fin["id"]}, "ops": sorted(set(ops)) + ["normals", "ground"]}, "passthrough": "mesh"})
    w["outputs"]["result"] = nid
    return w, {"ops": sorted(set(ops))}


def refine_proportions(wf: dict[str, Any], defects: list[dict[str, Any]], tried: set[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    text = " ".join({"proportion_head_large": "head is too big", "proportion_head_small": "head is too small",
                     "proportion_aspect": ""}.get(d["code"], "") for d in defects).strip()
    if not text:
        return None
    w = copy.deepcopy(wf)
    ref = next((n for n in w["nodes"] if n["op"] == "mesh.refine"), None)
    if ref is None:
        fin = _final(w)
        nid = _next_id(w, "refine")
        ref = {"id": nid, "op": "mesh.refine", "args": {"mesh": {"$ref": fin["id"]}}, "passthrough": "mesh"}
        w["nodes"].append(ref)
        w["outputs"]["result"] = nid
    if ref["args"].get("feedback") == text:
        return None
    ref["args"]["feedback"] = text
    ref["args"]["ops"] = ["proportions", "ground"]
    return w, {"feedback": text}


def add_texture(wf: dict[str, Any], defects: list[dict[str, Any]], tried: set[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The result is geometry only (grey): project the picture on it."""
    w = copy.deepcopy(wf)
    fin = _final(w)
    o = O.REGISTRY.get(fin["op"])
    if any(n["op"] == "mesh.texture_project" for n in w["nodes"]) or o is None or not O.accepts(o.output, "mesh_shape") or o.output == "mesh_textured":
        return None
    inp = _main_image_input(w)
    if inp is None:
        return None
    img = next((n["id"] for n in w["nodes"] if n["op"] == "image.prepare" and (n["args"]["image"] in ({"$in": inp},))), None)
    nid = _next_id(w, "tex")
    w["nodes"].append({"id": nid, "op": "mesh.texture_project", "args": {"mesh": {"$ref": fin["id"]}, "image": {"$ref": img} if img else {"$in": inp}}})
    w["outputs"]["result"] = nid
    return w, {}


FIXES = {"prepare_input": prepare_input, "tune_generation": tune_generation, "new_seed": new_seed, "refine": refine,
         "refine_proportions": refine_proportions, "add_texture": add_texture}


def signature(wf: dict[str, Any]) -> str:
    """The workflow without its seeds: two runs with the same signature repeat the same computation (a seed alone is a lottery)."""
    import json

    def clean(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: clean(x) for k, x in sorted(v.items()) if k != "seed"}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v

    return json.dumps([clean(wf["nodes"]), wf["outputs"]], sort_keys=True)


def candidates(defects: list[dict[str, Any]], rows: list[dict[str, Any]], tried_fixes: set[str]) -> list[str]:
    """Fix names that fit these defects, most effective first (blocking defects first), the seed always last, without those just tried."""
    scored: dict[str, float] = {}
    for d in sorted(defects, key=lambda d: -d["severity"]):
        for rank, fix in enumerate(FOR_DEFECT.get(d["code"], [])):
            if fix in tried_fixes or fix not in FIXES:
                continue
            rate, _ = learning.fix_rate(rows, fix, d["code"])
            scored[fix] = max(scored.get(fix, 0.0), rate * d["severity"] - 0.05 * rank - (0.5 if fix == "new_seed" else 0.0))
    return sorted(scored, key=lambda f: -scored[f])


def bake(wf: dict[str, Any], fix: str, arg_history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Write an effective fix into a workflow as its default (the most recent arguments that cured)."""
    if fix not in FIXES or fix == "new_seed":
        return None
    out = FIXES[fix](wf, [], set()) if fix in ("prepare_input", "add_texture") else None
    if out is not None:
        return out[0]
    if fix == "tune_generation" and arg_history:
        w = copy.deepcopy(wf)
        last = arg_history[-1]
        for n in w["nodes"]:
            o = O.REGISTRY.get(n["op"])
            if o and o.provider == "comfy":
                n.setdefault("args", {}).update({k: v for k, v in last.items() if k in ("cfg", "octree", "steps")})
                return w
    return None
