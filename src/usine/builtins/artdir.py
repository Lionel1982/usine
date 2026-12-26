"""Shared art direction for the videos of a request or of a project (17/12).

the owner: « les plans d'une vidéo n'ont aucune cohérence entre eux, et les 4 vidéos ne respectent pas la même direction
artistique ». Cause, read in the shots.json / storyboard.json of the four videos:
  * every shot was a text-to-image call with its OWN random seed and no picture of the previous shots;
  * the "style" sentence and the description of the characters were written again by the model for every video, and the
    characters were re-described in new words in every shot ("a woman with messy hair", "a blonde woman"...);
  * nothing looked at the result.
The "bible" fixes this. One small JSON file, shared by every shot and every video of a project (or of a request when there is
no project):
    style      one sentence, repeated word for word in every image and animation prompt
    palette    colours and light
    negative   what the look never has
    seed       the common seed of every image of the bible (a redo adds a small variant to it, never a new random seed)
    characters [{name, description}] a description is copied word for word into every shot where the name appears
    places     [{name, description}] same for the settings
    reference  a picture kept next to the bible (reference.png): the first good shot. Every other shot of every video is made
               from it with Qwen Image Edit, so faces, clothes and colours carry over.
An expert (the local vision model) compares each image with the reference and the bible; a shot judged different is made again
once with the expert's remarks added to the prompt.

Where it lives: <home>/art/<project id or request id>/bible.json (+ reference.png), and a frozen copy in the folder of each
video (<home>/media/<ticket>/bible.json) so that « refaire un seul plan » or a resume after a stop uses the same fiche even if
the shared one moved on. The files can be edited by hand.
"""

from __future__ import annotations

import base64
import json
import random
import re
import shutil
from pathlib import Path
from typing import Any

PASS_SCORE = 6  # out of 10: below it the expert wants the shot made again
MAX_REROLLS = 1

BIBLE_PROPS = {
    "style": {"type": "string"},
    "palette": {"type": "string"},
    "characters": {
        "type": "array",
        "items": {
            "type": "object",
            "required": ["name", "description"],
            "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
        },
    },
    "places": {
        "type": "array",
        "items": {
            "type": "object",
            "required": ["name", "description"],
            "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
        },
    },
}

VERDICT_SCHEMA = {
    "type": "object",
    "required": ["score", "brief_score", "issues"],
    "properties": {
        "score": {"type": "integer"},
        "brief_score": {"type": "integer"},
        "same_characters": {"type": "boolean"},
        "same_style": {"type": "boolean"},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
}


def safe_key(key: str) -> str:
    return re.sub(r"[^\w.-]+", "_", str(key or "")).strip("._")[:80]


def scope_dir(home: Path, cache: Path, key: str) -> Path:
    """The shared folder of a project / request; the video's own folder when it has neither."""
    k = safe_key(key)
    return home / "art" / k if k else cache


def normalise(b: Any, seed: int | None = None) -> dict[str, Any]:
    b = b if isinstance(b, dict) else {}

    def named(items: Any) -> list[dict[str, str]]:
        out = []
        for x in items if isinstance(items, list) else []:
            if isinstance(x, dict) and str(x.get("name") or "").strip() and str(x.get("description") or "").strip():
                out.append({"name": str(x["name"]).strip(), "description": " ".join(str(x["description"]).split())})
        return out

    return {
        "style": " ".join(str(b.get("style") or "").split()),
        "palette": " ".join(str(b.get("palette") or "").split()),
        "negative": " ".join(str(b.get("negative") or "").split()),
        "seed": int(b.get("seed") or seed or random.randint(1, 2**31 - 1)),
        "characters": named(b.get("characters")),
        "places": named(b.get("places")),
        "reference": str(b.get("reference") or ""),
        "version": int(b.get("version") or 1),
    }


def _read(path: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return normalise(d) if isinstance(d, dict) and d.get("style") else None


def _write(path: Path, bible: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(bible, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def load(home: Path, cache: Path, key: str) -> dict[str, Any] | None:
    """The fiche this video was made with (its frozen copy), else the shared one, else None."""
    return _read(cache / "bible.json") or _read(scope_dir(home, cache, key) / "bible.json")


def shared(home: Path, cache: Path, key: str) -> dict[str, Any] | None:
    return _read(scope_dir(home, cache, key) / "bible.json")


def merge(base: dict[str, Any], extra: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Characters and places the story needs that the shared fiche does not know yet are added; nothing existing changes."""
    out = normalise(base)
    changed = False
    for field in ("characters", "places"):
        known = {x["name"].lower() for x in out[field]}
        for x in normalise(extra)[field]:
            if x["name"].lower() not in known:
                out[field].append(x)
                known.add(x["name"].lower())
                changed = True
    return out, changed


def settle(home: Path, cache: Path, key: str, wanted: Any, fallback_style: str = "") -> dict[str, Any]:
    """The fiche for this video. An existing one wins (new characters are merged into it); otherwise the one the writer
    proposed (or a bare style sentence) becomes the shared fiche. A frozen copy goes into the video's folder."""
    mine = _read(cache / "bible.json")
    if mine:
        return mine
    sdir = scope_dir(home, cache, key)
    have = _read(sdir / "bible.json")
    if have:
        if wanted:
            have, changed = merge(have, wanted)
            if changed:
                have["version"] += 1
                _write(sdir / "bible.json", have)
    else:
        proposal = dict(wanted) if isinstance(wanted, dict) else {}
        proposal.setdefault("style", fallback_style)
        have = normalise(proposal)
        if not have["style"]:
            have["style"] = "consistent cinematic look, same colour palette and lighting in every shot"
        _write(sdir / "bible.json", have)
    _write(cache / "bible.json", have)
    return have


def reference_path(home: Path, cache: Path, key: str) -> Path | None:
    for d in (scope_dir(home, cache, key), cache):
        p = d / "reference.png"
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None


def keep_reference(home: Path, cache: Path, key: str, png: Path) -> bool:
    """The first good shot becomes the reference of the fiche (never replaced afterwards: a shot made again keeps the same one)."""
    if reference_path(home, cache, key) is None:
        d = scope_dir(home, cache, key)
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png, d / "reference.png")
        return True
    return False


# 23/12 (B02A01): a jellyfish was drawn with a human body and legs. The sheet asked for "characters standing, full body"
# and nothing said that a non-human subject keeps its own anatomy; the judge then compared every shot with that same sheet.
ANATOMY_RULE = (
    "Each subject keeps exactly the anatomy of its description: an animal, creature, plant or object is drawn as itself, never "
    "as a human or humanoid figure, and gets no human body, arms, legs, hands, feet or face unless its description says so; "
    "respect every count given in the description."
)


def sheet_prompt(bible: dict[str, Any], from_photo: bool = False, hint: str = "") -> str:
    """The reference picture of a fiche with characters: they alone, full body, on a plain background. A reference that is a
    scene makes the model copy its setting and pose into every shot (seen on the first real trial)."""
    who = ". ".join(f"{c['name']}: {c['description']}" for c in bible["characters"])
    source = (
        "Using the attached photo of the real people as the identity reference, redraw these same people as the anime "
        "characters described here. Keep their faces, hair, glasses, facial hair, build and clothing colours from the photo. "
        if from_photo
        else ""
    )
    text = (
        f"{bible['style']}. {bible['palette']}. {source}Character reference sheet: {who}. All the subjects side by side, "
        "whole body, seen from the front, plain light neutral background, no scenery, no props, even lighting. "
        f"{ANATOMY_RULE}"
    ).strip()
    return f"{text} Correction: {hint}" if hint else text


def sheet_judge_prompt(bible: dict[str, Any]) -> str:
    """Check of the reference sheet itself, against the words of the fiche: every shot copies it, so a defect here spreads."""
    who = ". ".join(f"{c['name']}: {c['description']}" for c in bible["characters"])
    return (
        "You check the character reference sheet of a production. The image must show the subjects below, each drawn as "
        f"described.\nSubjects: {who}\nArt direction: {bible['style']}. {bible['palette']}\n"
        f"{ANATOMY_RULE} Compare what you really see with each description, part by part. Give brief_score from 0 to 10: how "
        "faithfully the sheet shows the described subjects (a part that does not belong to the described subject, for example "
        "human legs, arms or a human body on an animal or an object, an extra or missing part, or a wrong count, is 3 or less). "
        "score = the same as brief_score unless the drawing style is also wrong. issues: short concrete things to fix, empty "
        "when both scores are 8 or more."
    )


def cast(bible: dict[str, Any], scene: dict[str, Any]) -> str:
    """The words of the fiche for the characters and the place a shot names, copied as they are written there."""
    names = {str(n).lower() for n in scene.get("characters") or []}
    place = str(scene.get("place") or "").lower()
    parts = [f"{c['name']}: {c['description']}" for c in bible["characters"] if c["name"].lower() in names]
    parts += [f"Setting, {p['name']}: {p['description']}" for p in bible["places"] if place and p["name"].lower() == place]
    return ". ".join(parts)


def image_prompt(bible: dict[str, Any], scene: dict[str, Any], with_reference: bool, hint: str = "") -> str:
    """With a reference picture the model copies too much of it (setting, pose, framing): the new scene comes first and the
    reference is only asked for the identity of the characters and the look."""
    shot = str(scene.get("image_prompt") or "").strip(". ")
    look = ". ".join(b.strip(". ") for b in (bible["style"], bible["palette"], cast(bible, scene)) if b and b.strip())
    if with_reference:
        text = (
            f"Create a completely NEW scene: {shot}. Take from the reference image ONLY the identity of the characters (same faces, "
            f"hair, clothes, colours) and the art style; do NOT copy its setting, its pose or its framing. {look}. {ANATOMY_RULE}"
        )
    else:
        text = f"{look}. {shot}"
    if hint:
        text += f". Correction: {hint}"
    return text.strip()


def motion_prompt(bible: dict[str, Any], scene: dict[str, Any]) -> str:
    return f"{scene.get('motion_prompt') or ''}. {bible['style']}".strip(". ")


def judge_prompt(bible: dict[str, Any], scene: dict[str, Any], with_reference: bool) -> str:
    chars = cast(bible, scene) or "(no named character)"
    first = "Image 1 is the REFERENCE of the production. Image 2 is the shot to check.\n" if with_reference else "The image is the shot to check.\n"
    return (
        f"You are the art-direction consistency expert of a video production.\n{first}"
        f"Art direction: {bible['style']}. {bible['palette']}\nExpected characters: {chars}\n"
        f"What the shot must show: {scene.get('image_prompt') or ''}\n"
        "Give two scores from 0 to 10. score = consistency with the reference and the art direction: same character faces, hair, "
        "clothes and body, same drawing or render style, same palette (a different person, outfit or style is 4 or less; the setting, "
        "pose and framing are supposed to change and cost nothing here). brief_score = how well the shot shows what it must show: "
        "the right setting, action and characters, and not a near copy of the reference (a copy of the reference's setting or pose "
        "when the shot asks for another is 4 or less). Also check the anatomy against the DESCRIPTIONS above: a part that does not belong "
        "to the described subject (human legs, arms, face or body on an animal, creature or object; an extra or missing part; a wrong "
        "count) makes brief_score 3 or less, even when the reference shows the same defect: the descriptions decide, the reference "
        "only gives the look. issues: short concrete things to fix, empty when both scores are 8 or more."
    )


def b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")
