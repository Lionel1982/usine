"""Scene from a photo: understand it, cut it into reusable elements, keep the same scene across styles (23/12).

the owner: from ONE photo the factory must build a complete scene, declinable in several styles, and the deep analysis of a photo
(characters, objects, background cut out, filed in folders, described) must be reusable by the whole project.

Rules kept here:
  * the factory does not pre-analyse the photo to guess what matters: the human says it (comment + focus marks). In `deep` mode
    with neither, the factory never blocks on a question: it takes every element it detects and records that choice
    (`auto_all` + `note` in the scene). In `one_shot` nothing is analysed, nothing stored.
  * the picture is read by the local vision model already in the factory (no new tool, no paid API). If it is missing or cannot
    answer, the step fails with `CapabilityMissing` and a readable message; nothing is invented.
  * the human's words are kept word for word (`comment`, `focus_notes`) in the scene file and given to the model as they are.
  * what is cut goes to  <home>/scenes/<scene id>/<folder>/  with  crop.png + fiche.json  (personnage-1, personnage-2, animal-1,
    objet-1, decor). Characters and objects are also remembered in the project's creative memory (continuity.py) with the crop
    as the owner-validated reference, so later productions of the project reuse them.
  * styles: `style_variants` keeps the scene text, the element references and the seed IDENTICAL and changes only the style
    sentence, so a new style never changes who is where.

3D of an isolated element is NOT done here: it goes through the modeler (modeler.py / review.py) like any other 3D request.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("usine.scene")

FOCUS = ("all_characters", "some_characters", "background", "animal", "objects", "other")
MODES = ("one_shot", "deep")
KIND_FOLDER = {"character": "personnage", "animal": "animal", "object": "objet"}
KIND_MEMORY = {"character": "character", "animal": "character", "object": "object"}  # continuity.KINDS
MARGIN = 0.06  # share of the box added around each crop so that nothing is cut at the edge
MIN_SIDE = 24  # px: a smaller crop is noise, not an element
DEFAULT_STYLES = ("photorealistic", "anime", "watercolor", "pixel art", "3D render")
MAX_3D_ELEMENTS = 3  # elements modelled in 3D per scene: the GPU has one slot, each model is a long production
SCENERY_WIDTH = 800  # of 1000: an object at least this wide is the setting (mountains, ground), left to the decor
KIND_ORDER = {"character": 0, "animal": 1, "object": 2}  # who matters most in a scene when nothing else says it

ELEMENT_SCHEMA = {
    "type": "object",
    "required": ["kind", "label", "description", "bbox"],
    "properties": {
        "kind": {"type": "string", "enum": ["character", "animal", "object"]},
        "label": {"type": "string"},
        "description": {"type": "string"},
        "position": {"type": "string"},
        "bbox": {"type": "array", "minItems": 4},
    },
}
SCENE_SCHEMA = {
    "type": "object",
    "required": ["elements", "setting", "lighting", "layout"],
    "properties": {
        "elements": {"type": "array", "items": ELEMENT_SCHEMA},
        "setting": {"type": "string"},
        "lighting": {"type": "string"},
        "layout": {"type": "string"},
        "palette": {"type": "string"},
    },
}


class CapabilityMissing(RuntimeError):
    """The vision capability needed to read the photo is absent or failed: « capacité manquante: lecture de photo »."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _slug(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", str(text or "")).strip("._")[:60] or "x"


def scene_id(photo: str | Path) -> str:
    return "sc_" + hashlib.sha256(Path(photo).read_bytes()).hexdigest()[:12]


def _wanted_kinds(focus: list[str]) -> set[str]:
    """Which kinds of element the human's marks allow. No mark = everything the comment allows (the model reads the comment)."""
    if not focus:
        return {"character", "animal", "object"}
    kinds: set[str] = set()
    if {"all_characters", "some_characters"} & set(focus):
        kinds.add("character")
    if "animal" in focus:
        kinds.add("animal")
    if "objects" in focus:
        kinds.add("object")
    if "other" in focus:
        kinds |= {"character", "animal", "object"}  # « autre »: the human's own words decide, see the prompt
    return kinds


def _prompt(comment: str, focus: list[str], notes: dict[str, str], take_all: bool = False) -> str:
    if take_all:  # deep analysis chosen with no mark and no comment: the human wants the whole photo, not nothing
        return (
            "You read ONE photo for a creative factory. The human asked for a COMPLETE analysis and gave no mark: list EVERY distinct "
            "character, animal, creature and prominent object you can see (a creature such as a dragon is an animal). For each give: "
            "kind (character, animal, object), a short label, a precise description of what is VISIBLE (colours, materials, pose, "
            "shape) with no invention, its position in words, and bbox = [x0, y0, x1, y1] on a 0-1000 grid of the full picture "
            "(0,0 = top-left). Also describe the setting (background), the lighting (direction, hardness, colour, time of day), the "
            "layout (who is where, depth, camera angle) and the palette. The elements list must NOT be empty if anything is visible. "
            "Answer JSON only."
        )
    marks = ", ".join(focus) if focus else "(none)"
    notes_txt = "\n".join(f"- {k}: {v}" for k, v in notes.items() if v) or "(none)"
    return (
        "You read ONE photo for a creative factory. List what the HUMAN asked to keep, nothing else.\n"
        f"The human's own words about this photo (verbatim): {comment or '(none)'}\n"
        f"Marks ticked by the human: {marks}\nHuman notes per mark:\n{notes_txt}\n\n"
        "Rules: list only the elements the marks and words cover (« all_characters » = every person; « some_characters » = only "
        "those the notes describe, e.g. the one on the left). For each element give: kind (character, animal, object), a short "
        "label, a precise description of what is VISIBLE (clothes, colours, pose, expression, material) with no invention, its "
        "position in words, and bbox = [x0, y0, x1, y1] on a 0-1000 grid of the full picture (0,0 = top-left). Also describe "
        "the setting (background), the lighting (direction, hardness, colour, time of day), the layout (who is where, depth, "
        "camera angle) and the palette. Answer JSON only."
    )


def _check_bbox(bbox: Any) -> list[float] | None:
    try:
        x0, y0, x1, y1 = (float(v) for v in list(bbox)[:4])
    except (TypeError, ValueError):
        return None
    x0, x1 = sorted((max(0.0, min(1000.0, x0)), max(0.0, min(1000.0, x1))))
    y0, y1 = sorted((max(0.0, min(1000.0, y0)), max(0.0, min(1000.0, y1))))
    return [x0, y0, x1, y1] if x1 - x0 >= 5 and y1 - y0 >= 5 else None


def analyze(photo: str | Path, ask: Callable[..., Any], *, mode: str = "deep", comment: str = "",
            focus: list[str] | None = None, focus_notes: dict[str, str] | None = None) -> dict[str, Any]:
    """Read the photo ONLY on the human's terms. `ask(prompt, schema, images)` returns the parsed JSON of the vision model."""
    focus = [f for f in (focus or []) if f in FOCUS]
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r} (expected one of {MODES})")
    if mode == "one_shot":
        return {"mode": "one_shot", "elements": [], "note": "one shot: the photo is an example of the request, nothing analysed"}
    take_all = not focus and not str(comment).strip()  # never block on a question: deep with no mark = take everything seen
    try:
        raw = ask(_prompt(comment, focus, focus_notes or {}, take_all), SCENE_SCHEMA, [str(photo)])
    except Exception as e:  # the adapters raise their own errors; all mean the same here
        raise CapabilityMissing(f"capacité manquante: lecture de photo (vision locale): {e}") from e
    if not isinstance(raw, dict):
        raise CapabilityMissing("capacité manquante: lecture de photo (la vision n'a pas rendu de JSON exploitable)")
    wanted, elements, dropped = _wanted_kinds(focus), [], []
    for e in raw.get("elements") or []:
        box = _check_bbox(e.get("bbox"))
        kind = e.get("kind")
        if kind not in KIND_FOLDER or kind not in wanted or box is None:
            dropped.append({"label": e.get("label"), "why": "kind not asked" if box else "unusable box"})
            continue
        elements.append({"kind": kind, "label": str(e.get("label", "")).strip(), "position": str(e.get("position", "")).strip(),
                         "description": " ".join(str(e.get("description", "")).split()), "bbox": box})
    note = "deep without marks or comment: every detected element taken (the human chose the full analysis)" if take_all else ""
    return {"mode": "deep", "auto_all": take_all, "note": note, "comment": comment, "focus": focus, "focus_notes": focus_notes or {}, "elements": elements,
            "dropped": dropped, "setting": str(raw.get("setting", "")).strip(), "lighting": str(raw.get("lighting", "")).strip(),
            "layout": str(raw.get("layout", "")).strip(), "palette": str(raw.get("palette", "")).strip()}


def cut(photo: str | Path, analysis: dict[str, Any], out_dir: str | Path) -> list[dict[str, Any]]:
    """Cut each element into  <out_dir>/<personnage-N|animal-N|objet-N>/crop.png + fiche.json, and file the background as `decor`."""
    from PIL import Image  # already a dependency of the factory (renders, reviews)

    out = Path(out_dir)
    img = Image.open(photo).convert("RGB")
    w, h = img.size
    counters: dict[str, int] = {}
    made: list[dict[str, Any]] = []
    for el in analysis.get("elements", []):
        x0, y0, x1, y1 = el["bbox"]
        mx, my = (x1 - x0) * MARGIN, (y1 - y0) * MARGIN
        box = (int(max(0, x0 - mx) * w / 1000), int(max(0, y0 - my) * h / 1000),
               int(min(1000, x1 + mx) * w / 1000), int(min(1000, y1 + my) * h / 1000))
        if box[2] - box[0] < MIN_SIDE or box[3] - box[1] < MIN_SIDE:
            el["skipped"] = "crop too small"
            continue
        n = counters[el["kind"]] = counters.get(el["kind"], 0) + 1
        folder = f"{KIND_FOLDER[el['kind']]}-{n}"
        d = out / folder
        d.mkdir(parents=True, exist_ok=True)
        img.crop(box).save(d / "crop.png")
        fiche = {"folder": folder, "kind": el["kind"], "label": el["label"] or folder, "description": el["description"],
                 "position": el["position"], "bbox_1000": el["bbox"], "crop_px": list(box), "source": Path(photo).name,
                 "seen": el["description"], "at": _now()}
        (d / "fiche.json").write_text(json.dumps(fiche, ensure_ascii=False, indent=1), encoding="utf-8")
        made.append({**fiche, "file": str(d / "crop.png")})
    if analysis.get("setting"):
        d = out / "decor"
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(photo, d / "crop.png")  # the whole photo IS the setting reference (characters stay: they place the layout)
        fiche = {"folder": "decor", "kind": "background", "label": "decor", "description": analysis["setting"],
                 "lighting": analysis.get("lighting", ""), "layout": analysis.get("layout", ""),
                 "palette": analysis.get("palette", ""), "source": Path(photo).name, "at": _now()}
        (d / "fiche.json").write_text(json.dumps(fiche, ensure_ascii=False, indent=1), encoding="utf-8")
        made.append({**fiche, "file": str(d / "crop.png")})
    return made


def build(home: str | Path, photo: str | Path, ask: Callable[..., Any], *, project_id: str = "", mode: str = "deep",
          comment: str = "", focus: list[str] | None = None, focus_notes: dict[str, str] | None = None) -> dict[str, Any]:
    """Analyse + cut + file + remember. Returns the scene dict (also written to <home>/scenes/<id>/scene.json)."""
    analysis = analyze(photo, ask, mode=mode, comment=comment, focus=focus, focus_notes=focus_notes)
    if mode == "one_shot":
        return analysis
    sid = scene_id(photo)
    out = Path(home) / "scenes" / sid
    pieces = cut(photo, analysis, out)
    remembered: list[str] = []
    if project_id:
        from . import continuity

        mem = continuity.Memory(home, project_id)
        for p in pieces:
            if p["kind"] not in KIND_MEMORY:
                continue
            name = f"{p['label']}"  # the model's label; the folder name stays the stable handle
            try:
                mem.remember(KIND_MEMORY[p["kind"]], name, p["description"] or name, source="photo")
                mem.validate_reference(KIND_MEMORY[p["kind"]], name, p["file"], validator="owner",
                                       note=f"cut from the owner's photo ({p['folder']})")
                remembered.append(name)
            except continuity.Refused as e:  # a refused entity must not sink the scene
                log.warning("scene %s: %s not kept in memory: %s", sid, name, e)
    scene = {"id": sid, "project": project_id, "photo": Path(photo).name, "created": _now(), **analysis,
             "pieces": [{k: v for k, v in p.items() if k != "file"} for p in pieces], "remembered": remembered}
    (out / "scene.json").write_text(json.dumps(scene, ensure_ascii=False, indent=1), encoding="utf-8")
    return scene


def scene_text(scene: dict[str, Any]) -> str:
    """The style-free description of the scene: identical for every style."""
    parts = []
    for e in scene.get("elements", []):
        parts.append(f"{e['label']} ({e['position']}): {e['description']}" if e.get("position") else f"{e['label']}: {e['description']}")
    return " | ".join([f"Setting: {scene.get('setting', '')}", f"Layout: {scene.get('layout', '')}",
                       f"Lighting: {scene.get('lighting', '')}", *parts]).strip()


def style_variants(scene: dict[str, Any], styles: list[str] | tuple[str, ...] = DEFAULT_STYLES, *, home: str | Path = "") -> list[dict[str, Any]]:
    """One generation request per style. Same scene text, same seed, same reference crops: only the style sentence changes."""
    seed = int(hashlib.sha256(scene.get("id", "").encode()).hexdigest()[:8], 16)
    base = scene_text(scene)
    refs = [str(Path(home) / "scenes" / scene["id"] / p["folder"] / "crop.png") for p in scene.get("pieces", [])
            if home and p.get("kind") != "background"]
    return [{"style": s, "seed": seed, "scene": base, "references": refs,
             "prompt": f"{base}\nSame scene, same people, same placement and lighting direction. Style: {s}."}
            for s in styles]


def rank_for_3d(scene: dict[str, Any], cap: int = MAX_3D_ELEMENTS) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The elements to model in 3D, most important first (characters, then animals, then objects; larger in the photo first),
    and those left aside with the reason. The background is never modelled alone."""
    pieces = [p for p in scene.get("pieces", []) if p.get("kind") in KIND_ORDER and p.get("bbox_1000")]

    def area(p: dict[str, Any]) -> float:
        x0, y0, x1, y1 = p["bbox_1000"]
        return (x1 - x0) * (y1 - y0)

    def scenery(p: dict[str, Any]) -> bool:  # mountains, ground, sky: an "object" as wide as the picture is the setting itself
        x0, _, x1, _ = p["bbox_1000"]
        return p["kind"] == "object" and (x1 - x0) >= SCENERY_WIDTH

    setting = [p for p in pieces if scenery(p)]
    ranked = sorted((p for p in pieces if not scenery(p)), key=lambda p: (KIND_ORDER[p["kind"]], -area(p)))
    cap = max(0, int(cap))
    left = [{"folder": p["folder"], "label": p.get("label", ""), "why": "part of the setting (as wide as the picture), not modelled alone"}
            for p in setting]
    return ranked[:cap], left + [{"folder": p["folder"], "label": p.get("label", ""), "why": f"over the cap of {cap} modelled element(s)"}
                                 for p in ranked[cap:]]
