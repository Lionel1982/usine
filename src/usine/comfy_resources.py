"""23/12 (the owner): « que l'usine liste les safetensors de ComfyUI et sache en tirer profit ».

The factory discovers what ComfyUI has on disk and understands what each file is for, from the file itself (the header of a
.safetensors lists its tensors and often its training metadata), not from a table written in the code:

  scan          every model file under ComfyUI/models, with its folder, size and, for a LoRA or a base model, its family
                (wan, qwen, minimax_h3 ...), its role (accelerator = fewer steps, or content/style) and the words that describe it
  choose_loras  for a request and the base family of a workflow: the LoRA that fit, with a strength and the reason
  settings      <home>/comfy_resources.json: {"exclude": [file, ...], "notes": {file: "what it is for"}}; an excluded file is
                listed but never chosen automatically (the owner can exclude a resource at any time)

Nothing here starts or calls ComfyUI: it only reads files.
"""

from __future__ import annotations

import json
import os
import re
import struct
from pathlib import Path
from typing import Any

SETTINGS = "comfy_resources.json"
MODEL_EXT = (".safetensors", ".gguf", ".pt", ".pth", ".ckpt", ".bin")
# words in a file name or its metadata that say it makes a base model need fewer steps
ACCELERATOR = re.compile(r"lightx2v|lightning|turbo|distill|\b\d+\s?steps?\b|\d+step|lcm|hyper|fast", re.I)
# family of a model, read from the tensor names of a LoRA (the layer layout is the model's signature) or from a file name
FAMILY_NAMES = (
    ("minimax_h3", re.compile(r"minimax", re.I)),
    ("wan", re.compile(r"wan[\d_.\-]|lightx2v", re.I)),
    ("qwen_image", re.compile(r"qwen", re.I)),
    ("hunyuan3d", re.compile(r"hunyuan", re.I)),
    ("trellis", re.compile(r"trellis", re.I)),
    ("pixal3d", re.compile(r"pixal", re.I)),
)
RELATED = {"i2v": {"fl2v", "r2v"}, "t2v": {"r2v"}}  # a first-frame/reference LoRA also fits an image-to-video graph
STOP = {"v1", "v2", "v3", "bf16", "fp16", "fp8", "int8", "safetensors", "lora", "comfyui", "the", "and", "for", "with", "base", "model"}


def comfy_models() -> Path:
    return Path(os.environ.get("USINE_COMFY_DIR", r"<COMFYUI_DIR>")) / "models"


def read_header(path: str | Path) -> dict[str, Any]:
    """The JSON header of a .safetensors file (8 bytes of length, then the header). {} if it is not readable."""
    try:
        with open(path, "rb") as h:
            n = struct.unpack("<Q", h.read(8))[0]
            if n <= 0 or n > 64 * 1024 * 1024:
                return {}
            j = json.loads(h.read(n))
            return j if isinstance(j, dict) else {}
    except (OSError, ValueError, struct.error):
        return {}


def family_from_keys(keys: list[str], meta: dict[str, Any]) -> str:
    """The base model a LoRA was trained for. Metadata first (base_model, ss_base_model_version), then the layer layout."""
    said = " ".join(str(meta.get(k, "")) for k in ("base_model", "ss_base_model_version", "modelspec.architecture"))
    for fam, rx in FAMILY_NAMES:
        if said and rx.search(said):
            return fam
    sample = " ".join(keys[:400])
    if "transformer_blocks." in sample and "add_k_proj" in sample:
        return "qwen_image"
    if re.search(r"blocks\.\d+\.attn\.(out_proj|qkv_proj)", sample):
        return "minimax_h3"
    if re.search(r"blocks\.\d+\.(cross_attn|self_attn)\.", sample):
        return "wan"
    return ""


def family_from_name(name: str) -> str:
    for fam, rx in FAMILY_NAMES:
        if rx.search(name):
            return fam
    return ""


def words(text: str) -> list[str]:
    """Lower-case words of a file name or a request (split on case changes, digits stay with their letters)."""
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    out = [w for w in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if len(w) > 2 and w not in STOP and not w.isdigit()]
    return list(dict.fromkeys(w[:-1] if len(w) > 4 and w.endswith("s") else w for w in out))  # light plural stemming


def _describe(path: Path, folder: str) -> dict[str, Any]:
    name = path.name
    r: dict[str, Any] = {"file": name, "folder": folder, "size_mb": round(path.stat().st_size / 1e6, 1), "family": "", "role": "model",
                         "keywords": [], "stage": "", "modes": [], "source": "name"}
    if path.suffix == ".safetensors":
        head = read_header(path)
        meta = head.get("__metadata__") or {}
        keys = [k for k in head if k != "__metadata__"]
        r["tensors"] = len(keys)
        fam = family_from_keys(keys, meta) if folder == "loras" else ""
        if fam:
            r["source"] = "header"
        r["family"] = fam or family_from_name(name)
        text = name + " " + " ".join(str(meta.get(k, "")) for k in ("base_model", "training_strategy", "ss_output_name", "modelspec.title"))
    else:
        r["family"] = family_from_name(name)
        text = name
    if folder == "loras":
        r["role"] = "accelerator" if ACCELERATOR.search(text) else "content"
        low = name.lower()
        r["stage"] = "high" if "high" in low else "low" if "low" in low else ""
        for mode in ("i2v", "t2v", "r2v", "fl2v", "v2v", "edit"):
            if mode in low or mode in text.lower():
                r["modes"].append(mode)
    elif folder in ("vae", "text_encoders", "clip", "clip_vision", "upscale_models", "controlnet", "style_models"):
        r["role"] = folder.rstrip("s")
    r["keywords"] = words(re.sub(r"\.(safetensors|gguf|pt|pth|ckpt|bin)$", "", name))
    return r


def load_settings(home: str | Path | None) -> dict[str, Any]:
    if not home:
        return {"exclude": [], "notes": {}, "image_auto": True}
    try:
        d = json.loads((Path(home) / SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"exclude": list(d.get("exclude") or []), "notes": dict(d.get("notes") or {}), "image_auto": d.get("image_auto", True) is not False}


def save_settings(home: str | Path, st: dict[str, Any]) -> None:
    p = Path(home) / SETTINGS
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"exclude": sorted(set(st.get("exclude") or [])), "notes": st.get("notes") or {}, "image_auto": st.get("image_auto", True) is not False}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def set_excluded(home: str | Path, file: str, excluded: bool) -> dict[str, Any]:
    st = load_settings(home)
    ex = set(st["exclude"])
    (ex.add if excluded else ex.discard)(file)
    st["exclude"] = sorted(ex)
    save_settings(home, st)
    return st


def scan(root: Path | None = None, home: str | Path | None = None) -> list[dict[str, Any]]:
    """Every model file of ComfyUI/models (placeholder files « put_*_here » ignored), described from the file itself."""
    base = root or comfy_models()
    st = load_settings(home)
    out: list[dict[str, Any]] = []
    if not base.is_dir():
        return out
    for folder in sorted(p for p in base.iterdir() if p.is_dir()):
        for f in sorted(folder.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in MODEL_EXT or f.name.startswith("put_"):
                continue
            try:
                r = _describe(f, folder.name)
            except OSError:
                continue
            if folder != f.parent:
                r["file"] = str(f.relative_to(folder)).replace("\\", "/")
            r["excluded"] = r["file"] in st["exclude"]
            r["note"] = st["notes"].get(r["file"], "")
            out.append(r)
    return out


def summary(resources: list[dict[str, Any]]) -> str:
    """Short text for the planner: what exists, by folder."""
    lines = []
    for folder in sorted({r["folder"] for r in resources}):
        mine = [r for r in resources if r["folder"] == folder]
        if folder == "loras":
            lines.append("loras: " + "; ".join(f"{r['file']} [{r['family'] or '?'}, {r['role']}{', excluded' if r['excluded'] else ''}]" for r in mine))
        else:
            lines.append(f"{folder}: {len(mine)} file(s)")
    return "COMFYUI RESOURCES ON DISK:\n" + "\n".join(lines)


def choose_loras(
    resources: list[dict[str, Any]],
    request: str,
    family: str,
    mode: str = "",
    fast: bool = True,
    rows: list[dict[str, Any]] | None = None,
    staged: bool | None = None,
    base_names: list[str] | None = None,
) -> list[dict[str, Any]]:
    """The LoRA to put on a base model of this family for this request. Nothing is forced:
      - an accelerator of the family is taken when speed is wanted (fast) and its mode fits the workflow (i2v/t2v ...);
        a HIGH/LOW pair is taken together, each half on the matching model;
      - a content LoRA is taken only when the request shares a word with its name or description, or the user wrote a note on it;
      - an excluded file is never chosen; a LoRA of another family is never chosen.
    `rows` (the journal of verdicts: dicts with 'lora' and 'ok') lowers the strength of a LoRA whose last results were refused."""
    want = set(words(request))
    picks: list[dict[str, Any]] = []
    for r in resources:
        if r["folder"] != "loras" or r["excluded"] or not family or r["family"] != family:
            continue
        versions = re.findall(r"(?<!\d)(\d{4})(?!\d)", r["file"])  # « 2511 »: a LoRA made for one release of a model
        if versions and base_names and not any(v in n for v in versions for n in base_names):
            continue
        if mode and r["modes"] and not ({mode} | RELATED.get(mode, set())) & set(r["modes"]):
            continue
        if r["role"] == "accelerator":
            if staged is not None and bool(r["stage"]) != staged:
                continue  # a HIGH/LOW pair belongs to a graph with two noise models; a single one to a graph with one
            if fast:
                picks.append({"file": r["file"], "strength": 1.0, "stage": r["stage"], "role": "accelerator", "reason": "fewer steps, same family"})
            continue
        hit = sorted(want & (set(r["keywords"]) | set(words(r["note"]))))
        if hit:
            picks.append({"file": r["file"], "strength": 0.8, "stage": r["stage"], "role": "content", "reason": "the request mentions: " + ", ".join(hit)})
    for p in picks:
        mine = [x for x in (rows or []) if x.get("lora") == p["file"]][-3:]
        if len(mine) >= 2 and not any(x.get("ok") for x in mine):
            p["strength"] = round(p["strength"] * 0.6, 2)
            p["reason"] += " (strength lowered: recent results refused)"
    return picks
