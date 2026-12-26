"""23/12 (the owner): the factory creates and modifies ComfyUI workflows (API format) according to the request.

A workflow here is the API graph: {node id: {"class_type", "inputs": {name: value | [node id, slot]}}}. The original file is never
changed: a composed workflow is a copy saved under a new name (prefix « usine_ ») in ComfyUI's own workflow folder, where the owner
sees it too.

  add_loras     chains LoRA loaders after every model loader of the graph (a HIGH/LOW pair goes on the matching model)
  apply_ops     small edits: set a value, add a node, remove a node (its consumers are re-linked to its own model/image input)
  validate      links to missing nodes, unknown node classes / missing required inputs (when ComfyUI's /object_info is given),
                LoRA files that are not installed
  compose       workflow + request -> graph with the right LoRA, ready to validate and save (no generation is started)
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from . import comfy_resources as R
from . import modeler

MODEL_LOADERS = {"UNETLoader", "UnetLoaderGGUF", "CheckpointLoaderSimple", "DiffusionModelLoaderKJ"}
LORA_LOADERS = {"LoraLoader", "LoraLoaderModelOnly"}
PREFIX = "usine_"


def _is_link(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], (str, int)) and isinstance(v[1], int)


def _new_id(g: dict[str, Any]) -> str:
    nums = [int(k) for k in g if str(k).isdigit()]
    return str(max(nums, default=0) + 1)


def _stage_of(node: dict[str, Any]) -> str:
    text = " ".join(str(v).lower() for k, v in node["inputs"].items() if isinstance(v, str))
    return "high" if "high" in text else "low" if "low" in text else ""


def add_loras(graph: dict[str, Any], picks: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """A copy of the graph with each pick chained after the model loaders it applies to. Returns (graph, notes)."""
    g = copy.deepcopy(graph)
    notes: list[str] = []
    present = {str(n["inputs"].get("lora_name")) for n in g.values() if isinstance(n, dict) and n.get("class_type") in LORA_LOADERS}
    for sid in [k for k, n in g.items() if isinstance(n, dict) and n.get("class_type") in MODEL_LOADERS]:
        stage = _stage_of(g[sid])
        consumers = [(n, k) for n in g.values() if isinstance(n, dict) for k, v in n["inputs"].items() if _is_link(v) and str(v[0]) == sid and v[1] == 0]
        tip = sid
        for p in picks:
            if p["file"] in present and not p.get("force"):
                continue
            if p.get("stage") and stage and p["stage"] != stage:
                continue
            nid = _new_id(g)
            g[nid] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": [tip, 0], "lora_name": p["file"], "strength_model": p.get("strength", 1.0)}}
            tip = nid
            notes.append(f"LoRA {p['file']} x{p.get('strength', 1.0)} after node {sid}")
        for n, k in consumers:
            n["inputs"][k] = [tip, 0]
    return g, notes


def apply_ops(graph: dict[str, Any], ops: list[dict[str, Any]]) -> dict[str, Any]:
    g = copy.deepcopy(graph)
    for op in ops:
        kind = op.get("op")
        if kind == "set":
            node = g.get(str(op["node"]))
            if not node:
                raise ValueError(f"unknown node {op['node']}")
            node["inputs"][op["field"]] = op["value"]
        elif kind == "add":
            nid = str(op.get("id") or _new_id(g))
            if nid in g:
                raise ValueError(f"node {nid} already exists")
            g[nid] = {"class_type": op["class_type"], "inputs": dict(op.get("inputs") or {})}
        elif kind == "remove":
            nid = str(op["node"])
            node = g.pop(nid, None)
            if node is None:
                raise ValueError(f"unknown node {nid}")
            via = next((v for v in node["inputs"].values() if _is_link(v)), None)
            for n in g.values():
                for k, v in n["inputs"].items():
                    if _is_link(v) and str(v[0]) == nid:
                        if via is None:
                            raise ValueError(f"node {nid} is used by another node and has no input to bypass to")
                        n["inputs"][k] = list(via)
        else:
            raise ValueError(f"unknown operation {kind!r}")
    return g


def validate(graph: dict[str, Any], object_info: dict[str, Any] | None = None, models_root: Path | None = None) -> list[str]:
    """What would make ComfyUI refuse this graph. [] = nothing found."""
    problems: list[str] = []
    for nid, n in graph.items():
        if not isinstance(n, dict) or "class_type" not in n or not isinstance(n.get("inputs"), dict):
            problems.append(f"node {nid}: not a node")
            continue
        ct = n["class_type"]
        for k, v in n["inputs"].items():
            if _is_link(v) and str(v[0]) not in graph:
                problems.append(f"node {nid}.{k}: links to missing node {v[0]}")
        if ct in LORA_LOADERS and not modeler.installed(ct, str(n["inputs"].get("lora_name", "")), models_root):
            problems.append(f"node {nid}: LoRA {n['inputs'].get('lora_name')} is not installed")
        if object_info is not None:
            spec = object_info.get(ct)
            if spec is None:
                problems.append(f"node {nid}: ComfyUI does not know the node class {ct}")
                continue
            for k in (spec.get("input") or {}).get("required") or {}:
                if k not in n["inputs"]:
                    problems.append(f"node {nid} ({ct}): required input {k} is missing")
    return problems


def save(graph: dict[str, Any], name: str, folder: Path) -> Path:
    """Saves a composed workflow as <folder>/usine_<name>.api.json. Never overwrites a file that is not one of ours."""
    safe = re.sub(r"[^A-Za-z0-9_\-]+", "_", name).strip("_") or "workflow"
    if not safe.startswith(PREFIX):
        safe = PREFIX + safe
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{safe}.api.json"
    p.write_text(json.dumps(graph, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def family_of(profile: dict[str, Any], graph: dict[str, Any] | None = None) -> str:
    """The family of the BASE model (the one a model loader of the graph loads), not of a VAE or text encoder next to it."""
    base = [str(v) for n in (graph or {}).values() if isinstance(n, dict) and n.get("class_type") in MODEL_LOADERS
            for k, v in n["inputs"].items() if k.endswith("_name") and isinstance(v, str)]
    for m in base or profile.get("models", []):
        f = R.family_from_name(m)
        if f:
            return f
    return ""


def mode_of(profile: dict[str, Any]) -> str:
    if profile.get("gives") != "video":
        return "edit" if "image" in profile.get("takes", []) and profile.get("gives") == "image" else ""
    return "i2v" if "image" in profile.get("takes", []) else "t2v"


def _base_names(graph: dict[str, Any]) -> list[str]:
    return [v for n in graph.values() if isinstance(n, dict) and n.get("class_type") in MODEL_LOADERS
            for k, v in n["inputs"].items() if k.endswith("_name") and isinstance(v, str)]


def compose(graph: dict[str, Any], profile: dict[str, Any], request: str, resources: list[dict[str, Any]], fast: bool = True,
            rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Graph + what the factory knows -> {graph, picks, notes}. The picks say why each LoRA was taken."""
    fam = family_of(profile, graph)
    staged = any(_stage_of(n) for n in graph.values() if isinstance(n, dict) and n.get("class_type") in MODEL_LOADERS)
    picks = R.choose_loras(resources, request, fam, mode_of(profile), fast, rows, staged, _base_names(graph))
    g, notes = add_loras(graph, picks)
    for p in picks:
        if p["role"] != "accelerator":
            continue
        m = re.search(r"(\d+)\s?-?steps?", p["file"], re.I)
        if not m:
            continue
        for nid, n in g.items():  # a speed LoRA needs the sampler at its steps and cfg 1 (a plain KSampler; advanced ones are left alone)
            if isinstance(n, dict) and n.get("class_type") == "KSampler":
                n["inputs"]["steps"], n["inputs"]["cfg"] = int(m.group(1)), 1.0
                notes.append(f"sampler {nid}: steps {m.group(1)}, cfg 1.0 for {p['file']}")
    return {"graph": g, "family": fam, "picks": picks, "notes": notes}
