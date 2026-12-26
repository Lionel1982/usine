"""media.video: a short video made in ComfyUI (Qwen image then Wan 2.2 animation, scene by scene), joined with ffmpeg.

17/12: art direction shared by every shot and every video of a request or project (artdir.py): one fiche (style, palette, characters,
places, common seed, reference picture), shots made from the reference, a vision expert that sends back a shot that looks different.
14/12 (the owner: « une vidéo de 2 min d'un wombat contre des extraterrestres » gave nothing: no component could make a video,
the planner fell back on software capabilities). Same evening: « le studio appelle l'usine, l'usine ne doit pas appeler le
studio »: the factory drives ComfyUI itself (builtins/comfy.py, the Studio's own graphs and models), the Studio is never called.
  1. storyboard: inputs.storyboard (from an upstream content.structured task) or written here by the local model;
  2. each scene: a Qwen image (landscape), then a Wan 2.2 image-to-video of 5 s (81 frames, 16 fps), frames joined by ffmpeg;
  3. the clips are joined (ffmpeg concat, H.264) into result/video.mp4, with the storyboard next to it.
Every finished clip is kept under <home>/media/<ticket>/, so a run that stops (restart, PC off) starts again where it was.
progress.json there says which shot is being made, the step, the estimated end and the files already made (overview page).
A scene that fails twice is skipped; more than a third skipped fails.
16/12 (from OpenDirector's versions): shots.json says what made each shot. A new media.video task with redo=2,5 (image and
animation) or reanimate=3 (animation only) makes only those again, the old ones kept as plan_02.v1.*; source=<ticket>
starts from a finished ticket's video. storyboard.json can be edited by hand before asking.
"""

from __future__ import annotations

import glob
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from ..adapters.base import AdapterError, CardBusy, Result, RunContext, TransientError
from . import artdir as A
from . import comfy as C
from .llm import ask_json
from .software import _brief

STUDIO_ROOT = os.environ.get("USINE_STUDIO_ROOT", r"<WORKDIR>")  # only to read the owner's workflow files
CLIP_MAX_S = 5  # Wan 2.2: 5 s at most per animation (81 frames at 16 fps)
FPS = 16

STORYBOARD_SCHEMA = {
    "type": "object",
    "required": ["style", "scenes"],
    "properties": {
        "style": {"type": "string"},
        "bible": {"type": "object", "properties": A.BIBLE_PROPS},
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["image_prompt", "motion_prompt"],
                "properties": {
                    "title": {"type": "string"},
                    "image_prompt": {"type": "string"},
                    "motion_prompt": {"type": "string"},
                    "camera_motion": {"type": "string"},
                    "action": {"type": "string"},
                    "duration_s": {"type": "number"},
                    "characters": {"type": "array", "items": {"type": "string"}},
                    "place": {"type": "string"},
                },
            },
        },
    },
}

# 22/12 (ticket « Combat Épique en Style Animé »): the writer had never seen the attached photo. It invented a spiky-haired
# warrior in glowing tactical gear and a mysterious stranger in a long tattered coat, then every shot followed that invention.
# The photo is read first, by the vision model: the people it really shows become the cast of the video.
SOURCE_ANALYSIS_SCHEMA = {
    "type": "object",
    "required": ["people", "setting"],
    "properties": {
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "description", "closest_to_camera", "wearing_brown"],
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "position": {"type": "string"},
                    "closest_to_camera": {"type": "boolean"},
                    "wearing_brown": {"type": "boolean"},
                },
            },
        },
        "setting": {"type": "string"},
    },
}


# ------------------------------------------------------------------ pure helpers (tested)
def _analyse_source(ctx: RunContext, image: Path) -> dict[str, Any]:
    """What the attached photo really shows, before a story or a bible is invented.

    This is the missing analysis of 22/12. The writer only received the words of the request and turned them into anime
    clichés; the source picture, which fixes who the people are and what the brown garment is, was never looked at.
    A failure is fatal on purpose: producing a generic video without having read the source photo is worse than failing.
    """
    prompt = (
        "You are the visual analyst of a video production. Look carefully at the user's source photo (Image 1). "
        "This analysis is the ONLY evidence the storyboard writer will get about the real people in the photo, so accuracy "
        "matters more than style.\n\n"
        "Report ONLY what is visible. Do not guess a name, an age, an identity or a costume that is not in the picture. "
        "Do not describe the user's request instead of the photo and do not turn the people into generic anime heroes.\n\n"
        "List at most the 3 people who matter for the request. Order them from the person closest to the camera (foreground) "
        "to the others; ignore distant bystanders. For each person:\n"
        "- name: a short stable English name built from something visible, e.g. 'Man with round glasses' or "
        "'Woman in green scarf';\n"
        "- description: one precise English sentence for a character artist: apparent age, hair, facial hair, glasses, "
        "clothing, colours, build. Describe the brown garment precisely if there is one (puffer jacket? long coat?);\n"
        "- position: where they are and what they visibly do in the photo;\n"
        "- closest_to_camera: true only for the person closest to the lens;\n"
        "- wearing_brown: true if the person visibly wears a brown garment.\n\n"
        "Then describe the visible setting (where the photo was taken, objects, colours) in one English sentence. "
        "If there is no person in the photo, answer people: []. Answer in English."
    )
    # ComfyUI ran an image just before this step. Its grace period makes the gate refuse Ollama for a moment
    # (« GPU réservé : file ComfyUI occupée »): wait like the coherence expert does, instead of failing the video.
    end = time.monotonic() + 600
    while True:
        try:
            facts = ask_json(ctx, "vision", prompt, SOURCE_ANALYSIS_SCHEMA, images=[A.b64(image)])
            break
        except CardBusy as e:
            if time.monotonic() > end:
                raise AdapterError(f"could not analyse the attached source image: GPU still busy ({str(e)[:200]})") from e
            time.sleep(15)
        except Exception as e:  # noqa: BLE001 - always surface the reason, never continue on words alone
            raise AdapterError(f"could not analyse the attached source image before writing the storyboard: {str(e)[:300]}") from e
    ctx.log("source photo analysed: " + "; ".join(str(p.get("name") or "?") for p in facts.get("people") or []))
    return facts


def _required_people(facts: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The people the video must keep: who the request calls the foreground person and the one in brown."""
    people = [
        p
        for p in (facts or {}).get("people") or []
        if isinstance(p, dict) and str(p.get("name") or "").strip() and str(p.get("description") or "").strip()
    ]
    required = [p for p in people if p.get("closest_to_camera")][:1]
    brown = next((p for p in people if p.get("wearing_brown") and p not in required), None)
    if brown is not None:
        required.append(brown)
    return required or people[:1]


def _source_cast_check(sb: Any, facts: dict[str, Any] | None) -> str | None:
    """Refuse a storyboard whose bible or named shots lost the real people of the source photo."""
    required = _required_people(facts)
    if not required or not isinstance(sb, dict):
        return None
    bible = sb.get("bible") if isinstance(sb.get("bible"), dict) else {}
    known = {str(c.get("name") or "").strip().lower() for c in bible.get("characters") or [] if isinstance(c, dict)}
    missing = [str(p["name"]) for p in required if str(p["name"]).strip().lower() not in known]
    if missing:
        return (
            "the storyboard bible is missing the people actually visible in the source photo: "
            + ", ".join(repr(m) for m in missing)
            + ". Use their exact names and their analysed descriptions verbatim."
        )
    used: set[str] = set()
    for scene in sb.get("scenes") or []:
        if isinstance(scene, dict):
            used |= {str(n).strip().lower() for n in scene.get("characters") or []}
    unused = [str(p["name"]) for p in required if str(p["name"]).strip().lower() not in used]
    if unused:
        return (
            "these people from the source photo never appear in any shot's `characters` list: "
            + ", ".join(repr(m) for m in unused)
            + ". Cast them by their exact names from the source analysis."
        )
    return None


def _ground_storyboard(sb: dict[str, Any], facts: dict[str, Any] | None) -> dict[str, Any]:
    """After the writer's answer, put the analysed descriptions verbatim where the source people are named."""
    wanted = {str(p["name"]).strip().lower(): str(p["description"]).strip() for p in _required_people(facts)}
    for c in (sb.get("bible") or {}).get("characters") or []:
        if isinstance(c, dict) and str(c.get("name") or "").strip().lower() in wanted:
            c["description"] = wanted[str(c["name"]).strip().lower()]
    return sb


def _source_image(ctx: RunContext, ticket: Any = None) -> Path | None:
    """The image that fixes the identity of the video: inputs.image, else the request's first image attachment.

    The recipe path of 22/12 built the media.video task with only `request`: the attachment was in the request, but
    no input named it, so the video component did not even know that a photo existed.
    A redo ticket (`source=<ticket>`) has no request of its own: it inherits the image of the source request, so its
    art-direction key (hashed from the image) is the same and the reference sheet stays reachable.
    """
    given = _given_image(ctx)
    if given is not None:
        return given
    from ..contracts import Artifact, Request, Ticket

    store = ctx.artifacts.store
    tickets = [ticket or store.get(Ticket, ctx.task.ticket_id)]
    source_id = str(ctx.inputs.get("source") or ctx.params.get("source") or "")
    if re.fullmatch(r"[\w-]+", source_id):
        tickets.append(store.get(Ticket, source_id))
    for tk in tickets:
        rid = getattr(tk, "request_id", None) if tk is not None else None
        request = store.get(Request, rid) if rid else None
        for aid in getattr(request, "attachments", None) or []:
            art = store.get(Artifact, aid)
            if art is None:
                continue
            if str(art.mime or "").startswith("image/") or art.kind == "image":
                path = Path(ctx.artifacts.path(art))
                if path.is_file():
                    return path
    return None


def duration_from_text(text: str, default: float = 30.0) -> float:
    """'2min', '2 minutes', '90 s', '1 min 30' -> seconds; default when nothing is said."""
    t = (text or "").lower()
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:min|minutes?|mn)\b\s*(?:(\d+)\s*(?:s|sec|secondes?)?\b)?", t)
    if m:
        return float(m.group(1).replace(",", ".")) * 60 + (float(m.group(2)) if m.group(2) else 0)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:s|sec|secondes?|seconds?)\b", t)
    if m:
        return float(m.group(1).replace(",", "."))
    return default


def plan_scenes(seconds: float, clip_s: int = CLIP_MAX_S, max_scenes: int = 60) -> int:
    return max(1, min(max_scenes, math.ceil(seconds / clip_s)))


def normalise_storyboard(sb: Any, n: int) -> dict[str, Any]:
    """Whatever an upstream task produced ({"scenes": [...]}, {"scene_list": [...]}, a list...) -> {"style", "scenes"} with
    exactly n scenes (cycled when too few, cut when too many), each with an image and a motion prompt."""
    if isinstance(sb, dict) and "data" in sb and isinstance(sb["data"], dict):
        sb = sb["data"]
    style = ""
    bible: Any = None
    scenes: list[Any] = []
    if isinstance(sb, list):
        scenes = sb
    elif isinstance(sb, dict):
        style = str(sb.get("style") or sb.get("style_animation") or "")
        bible = sb.get("bible") if isinstance(sb.get("bible"), dict) else None
        for k in ("scenes", "scene_list", "storyboard", "shots", "items"):
            if isinstance(sb.get(k), list):
                scenes = sb[k]
                break
    out = []
    for s in scenes:
        if isinstance(s, str):
            out.append({"title": "", "image_prompt": s, "motion_prompt": s})
        elif isinstance(s, dict):
            img = s.get("image_prompt") or s.get("description") or s.get("prompt") or s.get("title") or ""
            scene = {"title": str(s.get("title", "")), "image_prompt": str(img), "motion_prompt": str(s.get("motion_prompt") or img)}
            for key in ("camera_motion", "action"):
                if str(s.get(key) or "").strip():
                    scene[key] = str(s[key]).strip()
            if s.get("duration_s") not in (None, ""):
                try:
                    scene["duration_s"] = float(s["duration_s"])
                except (TypeError, ValueError):
                    pass
            if isinstance(s.get("characters"), list):
                scene["characters"] = [str(c) for c in s["characters"] if str(c).strip()]
            if s.get("place"):
                scene["place"] = str(s["place"])
            out.append(scene)
    out = [s for s in out if s["image_prompt"].strip()]
    extra = {"bible": bible} if bible else {}
    if not out:
        return {"style": style, "scenes": []} | extra
    return {"style": style, "scenes": [dict(out[k % len(out)]) for k in range(n)]} | extra




# ---------------------------------------------------------------- motion plan (before spending the GPU)
MOTION_DEFAULT_CAMERA = ("slow push-in", "steady follow", "slow pull-back", "gentle pan")


def complete_motion_plan(sb: dict[str, Any]) -> dict[str, Any]:
    """Fill the minimal motion plan (camera movement, action per segment, duration) that a writer left out.
    A storyboard written by hand or by an older caller stays valid: missing fields get harmless defaults."""
    scenes = sb.get("scenes") or []
    for i, sc in enumerate(scenes):
        if not str(sc.get("camera_motion") or "").strip():
            sc["camera_motion"] = MOTION_DEFAULT_CAMERA[min(i, len(MOTION_DEFAULT_CAMERA) - 1)]
        if not str(sc.get("action") or "").strip():
            sc["action"] = str(sc.get("motion_prompt") or "").strip() or "the subject moves naturally"
        try:
            d = float(sc.get("duration_s") or 0)
        except (TypeError, ValueError):
            d = 0.0
        sc["duration_s"] = round(d, 2) if d > 0 else float(CLIP_MAX_S)
    return sb


def validate_motion_plan(sb: dict[str, Any], seconds: float | None = None) -> list[str]:
    """Compare the motion plan with the request before the GPU is used: every segment needs a camera movement and
    an action, and the planned duration must cover what was asked (within one segment)."""
    scenes = sb.get("scenes") or []
    if not scenes:
        return ["no scenes"]
    problems: list[str] = []
    total = 0.0
    for i, sc in enumerate(scenes, 1):
        if not str(sc.get("camera_motion") or "").strip():
            problems.append(f"shot {i}: no camera movement")
        if not str(sc.get("action") or "").strip():
            problems.append(f"shot {i}: no action")
        try:
            total += float(sc.get("duration_s") or 0)
        except (TypeError, ValueError):
            problems.append(f"shot {i}: invalid duration")
    if seconds is not None and total + 1e-6 < float(seconds) - CLIP_MAX_S * 0.5:
        problems.append(f"planned duration {total:.1f}s is shorter than requested {float(seconds):.1f}s")
    return problems


def ffmpeg_path() -> str | None:
    p = os.environ.get("USINE_FFMPEG") or shutil.which("ffmpeg")
    if p:
        return p
    home = os.environ.get("LOCALAPPDATA", "")
    found = sorted(glob.glob(os.path.join(home, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin", "ffmpeg.exe")))
    return found[-1] if found else None


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    """Available when ffmpeg and ComfyUI are installed (ComfyUI running or not: it is started on demand)."""
    if not ffmpeg_path():
        return False, "ffmpeg is not installed (winget install Gyan.FFmpeg)"
    if not C.Comfy().alive() and not os.path.isfile(os.path.join(C.COMFY_DIR, "main.py")):
        return False, f"ComfyUI does not answer on {C.COMFY_URL} and is not installed in {C.COMFY_DIR}"
    return True, "ComfyUI + ffmpeg"


def shot_numbers(value: Any, n: int) -> list[int]:
    """The shot numbers asked for, within 1..n: "2,5", [2, 5] or 2."""
    if value is None:
        return []
    items = value if isinstance(value, list) else re.findall(r"\d+", str(value))
    return sorted({int(x) for x in items if str(x).isdigit() and 1 <= int(x) <= n})


def _read_shots(cache: Path) -> dict[str, Any]:
    try:
        d = json.loads((cache / "shots.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"redone": list(d.get("redone") or []), "shots": dict(d.get("shots") or {}), "repair_seconds": float(d.get("repair_seconds") or 0)}


def _set_aside(cache: Path, name: str) -> tuple[Path, Path] | None:
    """plan_02.mp4 -> plan_02.v1.mp4 (next free number): a shot made again never destroys the previous one."""
    cur = cache / name
    if not cur.exists():
        return None
    v = 1
    while (old := cache / f"{cur.stem}.v{v}{cur.suffix}").exists():
        v += 1
    cur.replace(old)
    return cur, old


def _take_from(source: str, cache: Path) -> None:
    """inputs source=<ticket>: start from that ticket's video (a finished ticket takes no new task). Copied, never moved."""
    src = cache.parent / source
    if not re.fullmatch(r"[\w-]+", source) or not (src / "storyboard.json").is_file():
        raise AdapterError(f"no video to start from for ticket {source!r}")
    for f in sorted(src.iterdir()):
        if f.name in ("storyboard.json", "shots.json", "bible.json", "reference.png") or re.fullmatch(r"plan_\d+\.(png|mp4)", f.name):
            shutil.copyfile(f, cache / f.name)


def _ask_again(ctx: RunContext, cache: Path, n: int, shots: dict) -> dict[int, list[tuple[Path, Path]]]:
    """inputs or params redo=2,5 (image and animation) / reanimate=3 (animation only) on a ticket whose video exists.
    Done once per task: a retry after a stop resumes the new shots instead of setting them aside too."""
    asked = {k: ctx.inputs.get(k) or ctx.params.get(k) for k in ("redo", "reanimate")}
    redo, reanimate = shot_numbers(asked["redo"], n), shot_numbers(asked["reanimate"], n)
    if not (redo or reanimate) or ctx.task.id in shots["redone"]:
        return {}
    aside: dict[int, list[tuple[Path, Path]]] = {}
    for k in sorted(set(redo) | set(reanimate)):
        names = [f"plan_{k:02d}.mp4"]
        if k in redo and not shots["shots"].get(str(k), {}).get("from_image"):  # an image given by the user is kept
            names.append(f"plan_{k:02d}.png")
        aside[k] = [p for p in (_set_aside(cache, x) for x in names) if p]
    shots["redone"].append(ctx.task.id)
    C._write(cache / "shots.json", shots)
    ctx.log(f"shot(s) made again: {', '.join(map(str, aside))} (previous versions kept as .vN)")
    return aside


def _stage_again(ctx: RunContext, cache: Path, shots: dict) -> None:
    """params.feedback: the whole video was refused, so its storyboard and shots are set aside (.vN) and written again from
    what was said. Once per task: a retry after a stop resumes the new shots. A picture given by the user is kept."""
    if not ctx.params.get("feedback") or ctx.task.id in shots["redone"]:
        return
    for f in sorted(cache.iterdir()):
        m = re.fullmatch(r"plan_(\d+)\.(png|mp4)", f.name)
        if f.name == "storyboard.json" or (m and not (m[2] == "png" and shots["shots"].get(str(int(m[1])), {}).get("from_image"))):
            _set_aside(cache, f.name)
    shots["shots"] = {k: {"from_image": True} for k, s in shots["shots"].items() if s.get("from_image")}
    shots["redone"].append(ctx.task.id)
    shots["repair_seconds"] = 0.0
    C._write(cache / "shots.json", shots)
    ctx.log("video refused: new storyboard and new shots (previous versions kept as .vN)")


def _refused_storyboard(cache: Path) -> str:
    """The last storyboard set aside, for the writer who must do better."""
    old = max(cache.glob("storyboard.v*.json"), key=lambda f: int(re.sub(r"\D", "", f.stem) or 0), default=None)
    return old.read_text(encoding="utf-8")[:12000] if old else ""


# ------------------------------------------------------------------ the component
def _fiche_brief(bible: dict[str, Any] | None) -> str:
    if not bible:
        return (
            "bible: the art direction of the whole production, fixed once for every shot (and for the next videos): style = one "
            "sentence, palette = colours and light, characters = for each recurring character a FIXED physical description (age, "
            "face, hair, clothes, colours) written once, places = the settings. Name the characters of each shot in its "
            "'characters' list and its setting in 'place', using exactly these names; do not re-describe a character in image_prompt."
        )
    chars = "; ".join(f"{c['name']}: {c['description']}" for c in bible["characters"]) or "(none yet)"
    places = "; ".join(f"{p['name']}: {p['description']}" for p in bible["places"]) or "(none yet)"
    return (
        "The art direction is ALREADY FIXED by earlier work and must not change: "
        f"style = {bible['style']}. palette = {bible['palette'] or '(free)'}. Characters: {chars}. Places: {places}.\n"
        "Reuse these characters and places by name in each shot's 'characters' and 'place', and do not re-describe them in "
        "image_prompt. If the story really needs a new character or place, add it in bible.characters / bible.places with a full "
        "fixed description; never change an existing one."
    )


def _source_rules(source_facts: dict[str, Any], required: list[dict[str, Any]]) -> str:
    """The prompt block about the attached photo; its people rules exist only when the photo really shows people.

    23/12 (ticket B10M04, Nautilus): the people rules were added whenever an analysis existed, even for `people: []`, so a
    mechanical demonstration got an invented man in a puffer jacket. The rules are written for any photo and any style.
    """
    head = (
        "\n\nSOURCE PHOTO ANALYSIS: the attached reference picture was really looked at by a vision model. This is the "
        "visual truth about the photo; the request's words alone are not:\n"
        + json.dumps(source_facts, ensure_ascii=False, indent=1)
    )
    if not required:
        return head + (
            "\n\nThe photo shows no person that matters: do NOT invent characters or a cast. Use its setting, objects and "
            "colours as the visual reference of the shots, and show only what the request asks for."
        )
    return head + (
        "\n\nRULES FOR THE SOURCE PEOPLE (mandatory):\n"
        "- The real people seen in the photo are the characters of this video. In bible.characters use their exact "
        "`name` and copy their `description` VERBATIM; never replace them with generic archetypes or invent "
        "another face, hair, glasses or outfit.\n"
        "- Resolve the request's references to people (foreground, background, a garment or a colour) with the analysis: "
        "'closest to the camera' is the analysed person marked closest_to_camera, a reference to a brown garment is the "
        "analysed person marked wearing_brown. They are already IN the photo: do not create a second person for them.\n"
        "- Every analysed person marked closest_to_camera or wearing_brown must appear by their exact name in the "
        "`characters` list of at least one shot.\n"
        "- You may restyle them in the style the request asks for and stage the action and background the request "
        "describes, but their facial identity, glasses, facial hair, hair and clothing type and colours must stay "
        "recognisable in every shot: keep the exact garment type from the analysis (a short jacket must not become a "
        "long coat).\n"
        "- Only add a new character or place if the request truly needs one; never rename or drop the source people."
    )


def _storyboard(
    ctx: RunContext,
    n: int,
    seconds: float,
    bible: dict[str, Any] | None = None,
    source_facts: dict[str, Any] | None = None,
    refused: str = "",
) -> dict[str, Any]:
    feedback = str(ctx.params.get("feedback") or "")
    given = None if feedback else ctx.inputs.get("storyboard") or ctx.params.get("storyboard")
    sb = normalise_storyboard(given, n) if given else {"scenes": []}
    if sb["scenes"]:
        return sb
    prompt = (
        f"{_brief(ctx)}\n\nWrite the storyboard of this video: exactly {n} consecutive shots of {CLIP_MAX_S} seconds "
        f"(total {int(seconds)} s) that follow the request faithfully: show what it asks to see, in the order and at the level of detail it asks for.\n"
        "The shape of the video comes from the request itself: a story gets a beginning, a development and an end; a "
        "demonstration, a mechanism or a process is shown step by step, in the sequence given (times, parts and actions "
        "named in the request become shots); a place, a product or a scene is explored. Do not add a fight, a conflict, a "
        "climax, a character or an object that the request does not mention.\n"
        "style: one sentence describing the visual style, repeated identically for every image (characters, palette, look).\n"
        "For each shot: image_prompt = the FIRST FRAME, a precise English description for an image model (who, where, pose, "
        "framing, lighting); motion_prompt = what moves during the 5 seconds, in English (action, camera); "
        "camera_motion = the movement of the camera alone (e.g. 'slow push-in', 'steady follow', 'pan left'); "
        "action = what the subjects do during this segment; duration_s = the length of this segment in seconds (at most 5). "
        "Keep the same characters described with the same words in every shot.\n" + _fiche_brief(bible)
    )
    if feedback:
        prompt += (
            "\n\nThe previous video was REFUSED by the reviewers. Its storyboard was:\n" + (refused or "(lost)")
            + f"\n\nWhat they said:\n{feedback}\n\nWrite a NEW storyboard that puts this right. In image_prompt and motion_prompt "
            "describe only what must be SEEN: never quote or mention a fault, a remark or a file, and never name something that "
            "must not appear."
        )
    check = None
    if source_facts:
        required = _required_people(source_facts)
        prompt += _source_rules(source_facts, required)
        if required:
            check = lambda obj: _source_cast_check(obj, source_facts)  # noqa: E731
    cast, plan_said = check, []

    def check_all(obj: Any) -> str | None:
        """The source people always; the motion plan once (its gaps are then filled by complete_motion_plan)."""
        problem = cast(obj) if cast else None
        if problem or plan_said:
            return problem
        plan_said.extend(validate_motion_plan(normalise_storyboard(obj, n), seconds))
        return "the motion plan is incomplete: " + "; ".join(plan_said[:5]) if plan_said else None

    sb = normalise_storyboard(ask_json(ctx, "writer", prompt, STORYBOARD_SCHEMA, check=check_all, retries=2), n)
    if not sb["scenes"]:
        raise AdapterError("the storyboard is empty")
    if source_facts:
        sb = _ground_storyboard(sb, source_facts)
    return sb


def _shared_project(ctx: RunContext, pid: str) -> bool:
    from .. import structure as S

    try:
        return S.confirmed(ctx.artifacts.store, pid)
    except Exception:  # noqa: BLE001  (a structure that cannot be read never stops a video: it is simply not shared)
        return False


def _art_key(ctx: RunContext, ticket: Any) -> tuple[str, bool]:
    """Who shares the art direction: the project when its owner wrote one, else the request. (key, alone)."""
    key = str(getattr(ticket, "project_id", "") or getattr(ticket, "request_id", "") or "")
    if getattr(ticket, "project_id", "") and not _shared_project(ctx, str(ticket.project_id)):
        # 23/12 (B02A01 -> B02A06): a project whose owner wrote no art direction holds unrelated requests; the fiche and the
        # reference sheet of the first one (a jellyfish) must not be handed to the next (a cat). One fiche per request.
        return f"{A.safe_key(str(ticket.project_id))[:50]}-{ctx.task.ticket_id}", True
    return key, False


def _with_memory(ctx: RunContext, home: Path, pid: str, seed: dict[str, Any] | None) -> dict[str, Any] | None:
    """23/12: what the project's creative memory fixed (characters, places, style, each from a verified production or from the owner)
    completes the fiche; what the structure already said wins. Only this project's memory."""
    from .. import continuity

    try:
        mem = continuity.as_bible(home, pid)
    except Exception:  # noqa: BLE001
        return seed
    if not mem:
        return seed
    base = dict(seed or {})
    merged, _ = A.merge(A.normalise({**base, "style": base.get("style") or mem.get("style") or "x"}), mem)
    if not base.get("style"):
        merged["style"] = mem.get("style") or ""
    ctx.log("continuity: the fiche starts from the project's creative memory")
    return {"style": merged["style"], "characters": merged["characters"], "places": merged["places"]} if merged["style"] or merged["characters"] or merged["places"] else seed


def _reuse_validated_reference(ctx: RunContext, home: Path, cache: Path, key: str, pid: str) -> None:
    """The reference picture of a project is the one that was VALIDATED (owner, or a verified production), not the first good shot."""
    from .. import continuity

    if not pid or A.reference_path(home, cache, key) is not None:
        return
    refs = continuity.reference_files(home, pid, "direction artistique", limit=1)
    if refs:
        A.keep_reference(home, cache, key, refs[0])
        ctx.log("continuity: the validated reference of the project is the reference of this video")


def _quality_hints(ctx: RunContext) -> str:
    from .. import quality_loop

    try:
        home = Path(getattr(ctx.settings, "home", None) or ctx.workdir)
        return " ".join(quality_loop.hints_for(home, ctx.task.ticket_id, "video"))
    except Exception:  # noqa: BLE001
        return ""


def _fiche(ctx: RunContext, home: Path, cache: Path, key: str, sb: dict[str, Any], ticket: Any, owner_only: bool = False) -> dict[str, Any]:
    """17/12: the fiche of a video starts from what the PROJECT already says (its structure: art direction, characters, places),
    not from a story the writer invents out of one sentence of request (ticket « Vidéos n'ont pas la même DA »: a request about
    the 4 videos' look became a cyberpunk fight that had nothing to do with the project). What the writer adds beyond that goes
    back into the structure marked « à confirmer »."""
    from .. import structure as S

    store, pid = ctx.artifacts.store, str(getattr(ticket, "project_id", "") or "")
    seed = S.bible_seed(store, pid, owner_only)
    if pid and not owner_only:
        seed = _with_memory(ctx, home, pid, seed)
    if seed and not (A.scope_dir(home, cache, key) / "bible.json").is_file() and not (cache / "bible.json").is_file():
        A._write(A.scope_dir(home, cache, key) / "bible.json", A.normalise(seed))
    existed = bool(seed)
    bible = A.settle(home, cache, key, sb.get("bible"), str(sb.get("style") or ""))
    _reuse_validated_reference(ctx, home, cache, key, pid)
    if pid:
        try:
            S.record_bible(store, pid, bible, ctx.task.ticket_id, deduced=not existed)
        except Exception:
            ctx.log("structure: the fiche could not be recorded")
    hints = _quality_hints(ctx)  # corrections adopted on comparable productions, or the one this redo tests
    if hints:
        bible = {**bible, "style": f"{bible['style']}. {hints}"}
    return bible


def video(ctx: RunContext) -> Result:
    ff = ffmpeg_path()
    if not ff:
        raise AdapterError("ffmpeg is not installed (winget install Gyan.FFmpeg)")
    from ..contracts import Ticket

    ticket = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    text = " ".join(str(x) for x in (ctx.inputs.get("request"), getattr(ticket, "goal", ""), getattr(ticket, "spec", "")) if x)
    seconds = float(ctx.params.get("seconds") or duration_from_text(text, default=CLIP_MAX_S if ctx.inputs.get("image") else 30.0))
    seconds = max(CLIP_MAX_S, min(seconds, 300))
    n = plan_scenes(seconds)
    home = Path(getattr(ctx.settings, "home", None) or ctx.workdir)
    cache = home / "media" / ctx.task.ticket_id
    cache.mkdir(parents=True, exist_ok=True)
    sb_file = cache / "storyboard.json"
    key, alone = _art_key(ctx, ticket)
    start_img = _given_image(ctx)
    source_img = _source_image(ctx, ticket)
    if source_img is not None and key:
        # The photo's people take precedence over an earlier project's fiche. The poisoned generic fiche of a previous
        # production must never be inherited by a source-grounded video. Keep the hash inside safe_key's 80-character limit.
        key = f"{A.safe_key(key)[:60]}-{hashlib.sha256(source_img.read_bytes()).hexdigest()[:12]}"
    source = str(ctx.inputs.get("source") or ctx.params.get("source") or "")
    if source and not sb_file.exists():
        _take_from(source, cache)
    shots = _read_shots(cache)
    _stage_again(ctx, cache, shots)
    if sb_file.exists():
        sb = json.loads(sb_file.read_text(encoding="utf-8"))
        ctx.log(f"storyboard taken back ({len(sb['scenes'])} shots)")
    else:
        if source_img is not None:
            C.Comfy().free()  # let the vision model have the card after the previous image step (best effort)
        source_facts = _analyse_source(ctx, source_img) if source_img is not None else None
        if source_facts:
            ctx.save_json("planning/source_analysis.json", source_facts)
        sb = _storyboard(ctx, n, seconds, A.load(home, cache, key), source_facts=source_facts, refused=_refused_storyboard(cache))
        sb_file.write_text(json.dumps(sb, ensure_ascii=False, indent=1), encoding="utf-8")
    complete_motion_plan(sb)
    _motion_problems = validate_motion_plan(sb, seconds)
    if _motion_problems:
        ctx.log("motion plan: " + "; ".join(_motion_problems[:5]))
    sb_file.write_text(json.dumps(sb, ensure_ascii=False, indent=1), encoding="utf-8")
    bible = _fiche(ctx, home, cache, key, sb, ticket, owner_only=alone)
    ctx.save_json("result/storyboard.json", sb)
    ctx.save_json("result/bible.json", bible)
    quality = ctx.params.get("quality", "rapide")
    fast = quality != "qualite"
    scenes = sb["scenes"]
    title = str(getattr(ticket, "title", "") or ctx.task.title)
    aside = _ask_again(ctx, cache, len(scenes), shots)
    prog = C.Progress(cache, ctx.task.ticket_id, title, "video", total=len(scenes))
    done0 = sum(1 for k in range(1, len(scenes) + 1) if (cache / f"plan_{k:02d}.mp4").exists())
    prog.data["fichiers"] = [f"plan_{k:02d}.mp4" for k in range(1, len(scenes) + 1) if (cache / f"plan_{k:02d}.mp4").exists()]
    if start_img and not (cache / "plan_01.png").exists():  # « anime cette image »: the first shot starts from it
        shutil.copyfile(start_img, cache / "plan_01.png")
        shots["shots"].setdefault("1", {})["from_image"] = True
        A.keep_reference(home, cache, key, cache / "plan_01.png")  # the user's own picture is the identity reference
    prog.step("démarrage de ComfyUI", done0)
    cf = C.Comfy()
    cf.ticket_id = ctx.task.ticket_id
    try:
        cf.ensure(getattr(ctx, "gate", None), ctx.log)
        _free_ollama(ctx, prog)
        if quality == "qualite":
            clips, skipped = _shots_quality(ctx, cf, cache, scenes, bible, key, fast, ff, prog, shots, aside, source=source_img)
        else:
            clips, skipped = _shots(ctx, cf, cache, scenes, bible, key, fast, ff, prog, shots, aside, source=source_img)
    except BaseException:
        C.clear_busy(ctx.task.ticket_id)
        raise
    prog.step("assemblage de la vidéo", len(clips), comfy=False)
    C.clear_busy(ctx.task.ticket_id)
    if not clips or len(skipped) > len(sb["scenes"]) / 3:
        raise AdapterError(f"{len(skipped)} shot(s) out of {len(sb['scenes'])} failed: " + " | ".join(skipped[:5]))
    out = cache / "video.mp4"
    if quality == "qualite":
        out = _assemble_quality(ff, clips, cache, ctx)
        shots["final_continuity"] = _final_continuity_check(ctx, ff, out, cache, bible, source_img)
        C._write(cache / "shots.json", shots)
        fc = shots["final_continuity"]
        ctx.log("final continuity: " + ("ok" if fc.get("ok") else "issues") + " " + "; ".join(fc.get("issues") or [])[:200])
    else:
        lst = cache / "concat.txt"
        lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips), encoding="utf-8")
        cmd = [
            ff,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lst),
            "-vf",
            f"scale={C.wan_size(1344, 768)[0]}:{C.wan_size(1344, 768)[1]},fps={FPS}",  # clips made earlier by the Studio may differ
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-an",
            str(out),
        ]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if p.returncode != 0 or not out.exists():
            raise AdapterError("ffmpeg could not join the shots: " + (p.stderr or "")[-600:])
    dur = _probe_seconds(ff, out)
    ctx.save_json("result/shots.json", shots)
    art = ctx.save_file("result/video.mp4", out, kind="file", mime="video/mp4")
    prog.shot_done(0, ["video.mp4"])
    prog.finish(f"terminé : {len(clips)} plan(s), {dur} s")
    told: dict[str, Any] = {}
    if quality == "qualite":  # what the inspectors saw goes to the judge and the experts (review._inspection)
        told = {
            "refused": [{"shot": int(k), "score": (r.get("segment_verdict") or {}).get("score"), "issues": (r.get("segment_verdict") or {}).get("issues") or []}
                        for k, r in sorted(shots["shots"].items(), key=lambda x: int(x[0])) if r.get("refused")],
            "continuity": shots.get("final_continuity") or {}, "repair_seconds": shots["repair_seconds"],
        }
    return Result(
        outputs={"video": art.id, "seconds": dur, "shots": len(clips), "skipped": skipped, "folder": str(cache), **told},
        log=f"{len(clips)} shot(s), {dur} s" + (f", {len(skipped)} skipped" if skipped else ""),
    )


def _given_image(ctx: RunContext) -> Path | None:
    v = ctx.inputs.get("image")
    if isinstance(v, dict):
        v = (v.get("images") or [None])[0]
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, str) and v.startswith("art_"):
        from ..contracts import Artifact

        a = ctx.artifacts.store.get(Artifact, v)
        return Path(ctx.artifacts.path(a)) if a else None
    return Path(v) if isinstance(v, str) and os.path.isfile(v) else None


def _free_ollama(ctx: RunContext, prog: Any = None) -> None:
    """The code models leave the card to ComfyUI (Wan 2.2 needs almost all of it).
    15/12 (PC très lent le 14/12 au soir): unloading was not enough while a developer (Aider) was already running: it
    called Ollama again at its next step and reloaded its model next to Wan. The busy marker is already written (no new
    code-model work starts); wait until the running ones have handed the card back, then unload."""
    gate = getattr(ctx, "gate", None)
    if gate is not None:
        from ..host import wait_ollama_idle

        if not wait_ollama_idle(2, every_s=1):
            if prog is not None:
                prog.step("attend que le modèle de code rende la carte graphique")
            ctx.log("waiting for the code model to hand the card back")
            wait_ollama_idle(3600, tick=getattr(prog, "tick", None))
        names = gate.unload_ollama()
        if names:
            ctx.log("Ollama unloaded for ComfyUI: " + ", ".join(names))


def _shots(
    ctx: RunContext,
    cf: C.Comfy,
    cache: Path,
    scenes: list,
    bible: dict[str, Any],
    key: str,
    fast: bool,
    ff: str,
    prog: C.Progress,
    shots: dict,
    aside: dict,
    source: Path | None = None,
):
    """Three passes, each one resumable from the files already there: every missing image (Qwen, common seed, made from the
    reference picture), the expert's look at them (the card goes to the vision model for a moment), then the animations (Wan)."""
    home = Path(getattr(ctx.settings, "home", None) or ctx.workdir)
    n = len(scenes)
    clip_of = lambda k: cache / f"plan_{k:02d}.mp4"  # noqa: E731
    todo = [k for k in range(1, n + 1) if not (clip_of(k).exists() and clip_of(k).stat().st_size > 0)]
    failed: dict[int, str] = {}
    _ensure_sheet(ctx, cf, cache, home, key, bible, fast, prog, source=source)
    for k in todo:  # pass 1: images
        png = cache / f"plan_{k:02d}.png"
        if png.exists():
            continue
        for attempt in (1, 2):
            try:
                ctx.log(f"shot {k}/{n}: image (attempt {attempt})")
                prog.step(f"plan {k} : image (Qwen)", n - len(todo))
                made = _make_image(ctx, cf, cache, home, key, k, scenes[k - 1], bible, fast, prog, shots["shots"].setdefault(str(k), {}))
                if A.keep_reference(home, cache, key, made):  # the first picture made becomes the reference of the fiche
                    shots["shots"][str(k)]["is_reference"] = True
                failed.pop(k, None)
                break
            except TransientError:
                raise
            except AdapterError as e:
                failed[k] = str(e)
                ctx.log(f"shot {k} image failed: {e}")
    C._write(cache / "shots.json", shots)
    if ctx.params.get("coherence", True) is not False:  # pass 2: the expert
        _expert_pass(ctx, cf, cache, home, key, [k for k in todo if k not in failed], scenes, bible, fast, prog, shots)
    done = n - len(todo)
    for k in todo:  # pass 3: animations
        if k in failed:
            continue
        clip = clip_of(k)
        png = cache / f"plan_{k:02d}.png"
        record = shots["shots"].setdefault(str(k), {})
        sc = scenes[k - 1]
        for attempt in (1, 2):
            t0 = time.monotonic()
            try:
                ctx.log(f"shot {k}/{n}: animation (attempt {attempt})")
                prog.step(f"plan {k} : animation (Wan 2.2, 5 s)", done)
                W, H = C.wan_size(1344, 768)
                start = cf.to_input(png, f"{ctx.task.ticket_id}_plan_{k:02d}.png")
                record.update(motion_prompt=sc["motion_prompt"], motion_seed=C.seed(), fast=fast)
                g = C.wan_i2v_graph(
                    A.motion_prompt(bible, sc),
                    start,
                    W,
                    H,
                    C.wan_length(CLIP_MAX_S),
                    record["motion_seed"],
                    fast,
                    f"usine/{ctx.task.ticket_id}_p{k:02d}_f",
                )
                frames = sorted(f for f in cf.outputs(cf.run(g, _left(ctx), prog.tick)) if f.suffix.lower() == ".png")
                if len(frames) < 5:
                    raise AdapterError(f"shot {k}: the animation gave {len(frames)} frame(s)")
                prog.step(f"plan {k} : montage du plan", done)
                _frames_to_clip(ff, frames, clip)
                C._write(cache / "shots.json", shots)
                done += 1
                prog.shot_done(time.monotonic() - t0, [png.name, clip.name])
                prog.step(f"plan {k} fini", done)
                failed.pop(k, None)
                break
            except TransientError:
                raise
            except AdapterError as e:
                failed[k] = str(e)
                ctx.log(f"shot {k} failed: {e}")
    skipped = [f"{k}: {failed[k][:160]}" for k in sorted(failed)]
    for k in failed:
        if aside.get(k):  # made again and failed: the previous version goes back in the video
            for cur, old in aside[k]:
                shutil.copyfile(old, cur)
    clips = [clip_of(k) for k in range(1, n + 1) if clip_of(k).exists() and clip_of(k).stat().st_size > 0]
    return clips, skipped


def _ensure_sheet(ctx, cf, cache, home, key, bible, fast, prog, source: Path | None = None) -> None:
    """A fiche with characters gets a reference sheet (characters alone on a plain background), made once for the project or
    request. Without characters the first shot made stays the reference (see _shots). Never fatal."""
    if not bible["characters"] or A.reference_path(home, cache, key):
        return
    try:
        ctx.log("making the character reference sheet")
        prog.step("fiche des personnages (référence)", 0)
        images = None
        if source is not None:
            # Redraw the real people of the photo as the anime cast, so their faces and clothes carry over to every shot.
            images = [cf.to_input(source, f"{ctx.task.ticket_id}_source.png")]
        tmp = cache / "sheet.png"
        hint = ""
        for attempt in (1, 2):
            g = C.qwen_graph(
                A.sheet_prompt(bible, from_photo=source is not None, hint=hint),
                bible["seed"] + (attempt - 1) * 7919,
                4 if fast else 40,
                f"usine/{ctx.task.ticket_id}_sheet",
                "paysage",
                images=images,
            )
            files = [f for f in cf.outputs(cf.run(g, _left(ctx), prog.tick)) if f.suffix.lower() == ".png"]
            if not files:
                return
            shutil.copyfile(files[0], tmp)
            if source is not None:  # the photo decides what the people look like: nothing to compare with the words
                break
            seen = _judge_sheet(ctx, bible, tmp)
            if seen["ok"]:
                break
            hint = "; ".join(seen["issues"]) or "draw each subject exactly as described, with its own anatomy"
            ctx.log(f"reference sheet refused (attempt {attempt}): {hint[:200]}")
            if attempt == 2:  # a sheet that contradicts the fiche would be copied into every shot: the first shot decides instead
                ctx.log("reference sheet still wrong: not used, the first shot will be the reference")
                return
        A.keep_reference(home, cache, key, tmp)
    except TransientError:
        raise
    except AdapterError as e:
        ctx.log(f"no reference sheet ({e}): the first shot will be the reference")


def _make_image(ctx, cf, cache, home, key, k, sc, bible, fast, prog, record, hint="", variant=None) -> Path:
    """One shot's first frame. Common seed of the fiche; a shot made again only adds a small variant to it. From the reference
    picture of the fiche when there is one (a shot never uses its own previous picture as reference)."""
    png = cache / f"plan_{k:02d}.png"
    ref = A.reference_path(home, cache, key)
    if variant is None:
        variant = len(list(cache.glob(f"plan_{k:02d}.v*.png")))
    seed = (bible["seed"] + variant) % (2**31 - 1) or 1
    refname = cf.to_input(ref, f"{ctx.task.ticket_id}_reference.png") if ref else None
    prompt = A.image_prompt(bible, sc, with_reference=bool(refname), hint=hint)
    record.update(image_prompt=sc["image_prompt"], full_prompt=prompt, image_seed=seed, fast=fast, reference=bool(refname), bible_version=bible["version"])
    g = C.qwen_graph(prompt, seed, 4 if fast else 40, f"usine/{ctx.task.ticket_id}_p{k:02d}_img", "paysage", images=[refname] if refname else None)
    files = [f for f in cf.outputs(cf.run(g, _left(ctx), prog.tick)) if f.suffix.lower() == ".png"]
    if not files:
        raise AdapterError(f"shot {k}: ComfyUI made no image")
    shutil.copyfile(files[0], png)
    return png


def _expert_pass(ctx, cf, cache, home, key, ks, scenes, bible, fast, prog, shots) -> None:
    """The vision expert looks at each new image next to the reference; a shot that does not belong is made again once, with
    the expert's remarks in the prompt, and the better of the two stays. Never fatal: no expert, no verdict, the video goes on."""
    todo = [k for k in ks if "coherence" not in shots["shots"].get(str(k), {})]
    if not todo:
        return
    ref = A.reference_path(home, cache, key)
    C.clear_busy(ctx.task.ticket_id)  # the card goes to the vision model for a moment
    try:
        cf.free()
        _free_ollama(ctx, prog)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"could not free the card for the expert: {e}")
    verdicts: dict[int, dict[str, Any]] = {}
    for k in todo:
        png = cache / f"plan_{k:02d}.png"
        own = bool(shots["shots"].get(str(k), {}).get("is_reference")) or ref is None
        # 23/12 (B02A01): the shot that becomes the reference used to get 10/10 unseen, so a wrong first picture was copied by all
        # the others. It is now checked against the words of the fiche alone (nothing to be consistent with yet).
        verdicts[k] = _judge(ctx, bible, scenes[k - 1], png, None if own else ref)
    for k in todo:
        v = verdicts[k]
        record = shots["shots"].setdefault(str(k), {})
        record["coherence"] = v
        if v.get("score") is None or v["score"] >= A.PASS_SCORE or not v.get("issues"):
            continue
        own = bool(record.get("is_reference")) or ref is None
        for _ in range(A.MAX_REROLLS):
            png = cache / f"plan_{k:02d}.png"
            ctx.log(f"shot {k}: the expert gives {v['score']}/10 ({'; '.join(v['issues'])[:200]}): made again")
            prog.step(f"plan {k} : image refaite (cohérence)", 0)
            best = cache / f"plan_{k:02d}.first.png"
            shutil.copyfile(png, best)
            if own and ref is not None:  # a wrong reference must not be the model's reference for its own redo
                ref.unlink(missing_ok=True)
            try:
                _make_image(ctx, cf, cache, home, key, k, scenes[k - 1], bible, fast, prog, record,
                            hint="; ".join(v["issues"])[:300], variant=int(record.get("image_seed", 0)) % 997 + 1 + len(list(cache.glob(f"plan_{k:02d}.v*.png"))))
            except AdapterError as e:
                shutil.copyfile(best, png)
                ctx.log(f"shot {k}: made again failed, the first image stays ({e})")
                break
            C.clear_busy(ctx.task.ticket_id)
            try:
                cf.free()
                _free_ollama(ctx, prog)
            except Exception:  # noqa: BLE001
                pass
            second = _judge(ctx, bible, scenes[k - 1], png, None if own else ref)
            if (second.get("score") or 0) >= (v.get("score") or 0):
                record["coherence"] = second | {"rerolled": True, "first_score": v.get("score")}
            else:
                shutil.copyfile(best, png)
                record["coherence"] = v | {"rerolled": True, "kept_first": True, "second_score": second.get("score")}
            best.unlink(missing_ok=True)
        if own:  # the shot that stays (first or redone) is the reference of the fiche again
            A.keep_reference(home, cache, key, cache / f"plan_{k:02d}.png")
    C._write(cache / "shots.json", shots)


def _judge_sheet(ctx, bible: dict[str, Any], png: Path) -> dict[str, Any]:
    """The vision expert looks at the reference sheet next to the words of the fiche. An expert that cannot answer accepts
    (never fatal), but a clear mismatch (brief 5 or less) sends the sheet back."""
    from .llm import ask_json

    end = time.monotonic() + 600
    while True:
        try:
            v = ask_json(ctx, "writer", A.sheet_judge_prompt(bible), A.VERDICT_SCHEMA, images=[A.b64(png)])
            break
        except CardBusy as e:
            if time.monotonic() > end:
                ctx.log(f"sheet expert unavailable: {str(e)[:200]}")
                return {"ok": True, "issues": [], "note": "unchecked"}
            time.sleep(15)
        except Exception as e:  # noqa: BLE001
            ctx.log(f"sheet expert unavailable: {str(e)[:200]}")
            return {"ok": True, "issues": [], "note": "unchecked"}
    brief = max(0, min(10, int(v.get("brief_score", v.get("score", 0)))))
    score = max(0, min(10, int(v.get("score", brief))))
    return {"ok": min(brief, score) > 5, "score": min(brief, score), "issues": [str(x) for x in v.get("issues") or []][:5]}


def _judge(ctx, bible, sc, png: Path, ref: Path | None) -> dict[str, Any]:
    from .llm import ask_json

    images = [A.b64(p) for p in ([ref] if ref else []) + [png]]
    end = time.monotonic() + 600
    while True:
        try:
            v = ask_json(ctx, "writer", A.judge_prompt(bible, sc, bool(ref)), A.VERDICT_SCHEMA, images=images)
            break
        except CardBusy as e:  # ComfyUI worked a moment ago: the card is handed over after a short grace period, wait for it
            if time.monotonic() > end:
                ctx.log(f"expert unavailable: {str(e)[:200]}")
                return {"score": None, "issues": [], "note": "unchecked"}
            time.sleep(15)
        except Exception as e:  # noqa: BLE001  (an expert that cannot answer never stops a video)
            ctx.log(f"expert unavailable: {str(e)[:200]}")
            return {"score": None, "issues": [], "note": "unchecked"}
    score = max(0, min(10, int(v.get("score", 0))))
    brief = max(0, min(10, int(v.get("brief_score", score))))
    return {"score": min(score, brief), "consistency": score, "brief": brief, "issues": [str(x) for x in v.get("issues") or []][:5],
            "same_characters": v.get("same_characters"), "same_style": v.get("same_style")}




# ---------------------------------------------------------------- quality pipeline: identity anchoring, sampled check, targeted repair, temporal continuity
SEGMENT_PASS = 6  # out of 10: below it a sampled segment is refused
IDENTITY_PASS = 6  # out of 10: the subject must still be the person of the ORIGINAL photo
SEGMENT_VERDICT_SCHEMA = {
    "type": "object",
    "required": ["score", "identity_score", "anatomy_ok", "counts_ok", "style_ok", "artifacts_ok", "issues"],
    "properties": {
        "score": {"type": "integer"},
        "identity_score": {"type": "integer"},
        "anatomy_ok": {"type": "boolean"},
        "counts_ok": {"type": "boolean"},
        "style_ok": {"type": "boolean"},
        "artifacts_ok": {"type": "boolean"},
        "defect_region": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
}
CONTINUITY_SCHEMA = {
    "type": "object",
    "required": ["continuity_ok", "score", "issues"],
    "properties": {
        "continuity_ok": {"type": "boolean"},
        "score": {"type": "integer"},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
}


def _sample_frames(ff: str, clip: Path, out_dir: Path, n: int = 4) -> list[Path]:
    """Extract n evenly spaced frames (3 to 5 for the visual check) from a clip. Returns the frames really written."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("frame_*.png"):
        old.unlink(missing_ok=True)
    dur = _probe_seconds(ff, clip) or float(CLIP_MAX_S)
    count = max(3, min(5, int(n)))
    rate = max(0.01, count / max(0.1, dur))
    pattern = out_dir / "frame_%02d.png"
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(clip), "-vf", f"fps={rate:.4f}", "-frames:v", str(count), str(pattern)],
        capture_output=True, text=True, timeout=120,
    )
    return sorted(p for p in out_dir.glob("frame_*.png") if p.stat().st_size > 0)


def _last_frame(ff: str, clip: Path, out: Path) -> Path | None:
    """The TRUE last frame of a clip: the next segment starts from it (identity anchoring), never from a fresh still."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    r = subprocess.run(
        [ff, "-y", "-loglevel", "error", "-sseof", "-0.1", "-i", str(clip), "-update", "1", "-frames:v", "1", str(out)],
        capture_output=True, text=True, timeout=120,
    )
    if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
        return out
    return None


def _frames_hash(frames: list[Path]) -> str:
    """Fingerprint of the sampled frames: the brake stops when a refused segment comes back unchanged."""
    h = hashlib.sha256()
    for f in frames:
        try:
            h.update(f.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:16]


def _ask_vision(ctx: RunContext, prompt: str, schema: dict[str, Any], images: list[str]) -> dict[str, Any]:
    """Ask the vision model, waiting for the card: ComfyUI worked a moment ago, so the gate refuses for a short grace period.
    23/12: the inspectors took that refusal for « nothing to say », and no segment was ever checked in production."""
    from .llm import ask_json

    end = time.monotonic() + 600
    while True:
        try:
            return ask_json(ctx, "vision", prompt, schema, images=images)
        except CardBusy:
            if time.monotonic() > end:
                raise
            time.sleep(15)


def _lend_card(ctx: RunContext, cf: C.Comfy, prog: C.Progress) -> None:
    """The card goes from ComfyUI to the vision model (our own « busy » marker would refuse it)."""
    C.clear_busy(ctx.task.ticket_id)
    try:
        cf.free()
        _free_ollama(ctx, prog)
    except Exception as e:  # noqa: BLE001
        ctx.log(f"could not free the card for the inspector: {e}")


def _repair_prompt(ctx: RunContext, prompt: str, issues: list[str]) -> str:
    """The animation prompt written again from the defects seen; the defects themselves never go into it (a video model draws
    what it reads). Never fatal: without a rewrite the same prompt runs with a new seed."""
    from . import llm
    from .studio_media import _corrected_prompt

    if not issues:
        return prompt
    try:
        return _corrected_prompt(ctx, prompt, "; ".join(issues), made="video clip", ask=llm.ask_json)
    except TransientError as e:
        ctx.log(f"the animation prompt could not be rewritten: {str(e)[:200]}")
        return prompt


def _repair_over_budget(ctx: RunContext, shots: dict, started: float) -> bool:
    """The one budget of the ticket (section [meta]) also covers the attempts made inside a video: the corrections asked by the
    judge, plus this run when it is one of them, else its repairs."""
    from .. import review

    cfg = getattr(ctx.settings, "meta", None)
    if cfg is None:
        return False
    used = review.correction_usage(ctx.artifacts.store, ctx.task.ticket_id)["gpu_seconds"]
    used += time.monotonic() - started if review._is_redo(ctx.task) else float(shots.get("repair_seconds") or 0)
    return used >= cfg.max_gpu_seconds


def _verify_segment(ctx: RunContext, bible: dict[str, Any], scene: dict[str, Any], frames: list[Path], source_photo: Path | None) -> dict[str, Any]:
    """After a segment, a vision model checks sampled frames against the ORIGINAL photo (identity) and against
    anatomy, counts, style and artefacts. Never fatal: no model → verdict skipped and the segment is kept."""
    log = getattr(ctx, "log", None) or (lambda *a, **k: None)
    if not frames:
        return {"ok": True, "checked": False, "issues": [], "score": None, "identity_score": None}
    images = [A.b64(p) for p in frames] + ([A.b64(source_photo)] if source_photo else [])
    prompt = (
        "You are the visual inspector of a generated video segment. You receive, in order, several sampled frames "
        "of ONE segment, and (when given) the ORIGINAL reference photo as the last image.\n"
        f"Segment action: {scene.get('action') or scene.get('motion_prompt') or ''}\n"
        f"Camera: {scene.get('camera_motion') or ''}\n"
        f"Style: {bible.get('style') or ''}. Palette: {bible.get('palette') or ''}.\n"
        "Check and score 0-10:\n"
        "- anatomy_ok: no extra/missing limb, hand or face; no melted or duplicated body part;\n"
        "- counts_ok: the number of characters/objects stays consistent across the frames;\n"
        "- style_ok: same visual style as the description and the reference;\n"
        "- artifacts_ok: no flicker, warping, blur, ghosting, text or watermark;\n"
        "- score: overall quality of this segment;\n"
        "- identity_score: how recognisable the subjects still are vs the ORIGINAL photo (face, clothes, colours); "
        "0 if the reference is unrelated;\n"
        "- defect_region: optional, the local area concerned (e.g. 'hand', 'face') when a defect is localised;\n"
        "- issues: short, precise defects to fix.\n"
        "Answer JSON only."
    )
    try:
        v = _ask_vision(ctx, prompt, SEGMENT_VERDICT_SCHEMA, images)
    except CardBusy:
        log("segment inspector busy: verdict skipped")
        return {"ok": True, "checked": False, "issues": [], "score": None, "identity_score": None}
    except Exception as e:  # noqa: BLE001 - an inspector that cannot answer never stops a video
        log(f"segment inspector unavailable: {str(e)[:200]}")
        return {"ok": True, "checked": False, "issues": [], "score": None, "identity_score": None}
    score = max(0, min(10, int(v.get("score", 0) or 0)))
    ident = v.get("identity_score")
    ident = score if ident is None else max(0, min(10, int(ident or 0)))
    flags = all(bool(v.get(k, True)) for k in ("anatomy_ok", "counts_ok", "style_ok", "artifacts_ok"))
    ok = flags and score >= SEGMENT_PASS and ident >= IDENTITY_PASS
    return {
        "ok": ok, "checked": True, "score": score, "identity_score": ident,
        "anatomy_ok": bool(v.get("anatomy_ok", True)), "counts_ok": bool(v.get("counts_ok", True)),
        "style_ok": bool(v.get("style_ok", True)), "artifacts_ok": bool(v.get("artifacts_ok", True)),
        "defect_region": str(v.get("defect_region") or ""), "issues": [str(x) for x in v.get("issues") or []][:6],
    }


def _shots_quality(ctx, cf, cache, scenes, bible, key, fast, ff, prog, shots, aside, source=None):
    """Quality loop, segment by segment:
      - segment k>1 starts from the TRUE last frame of segment k-1 (identity anchoring), segment 1 from its still;
      - after each segment 3-5 frames are sampled and a vision model compares them to the ORIGINAL photo
        (face, clothes, colours) and checks anatomy, counts, style and artefacts;
      - only the refused segment is regenerated (new seed, prompt rewritten from the defects), and the best attempt stays;
        the attempts stop when one is not better than the best so far, or when the ticket's budget is spent;
      - a segment still refused is recorded (record["refused"]) and never handed on: the next one gets its own first frame.
    A finished clip is kept (resumable), like the fast pipeline."""
    home = Path(getattr(ctx.settings, "home", None) or ctx.workdir)
    n = len(scenes)
    clip_of = lambda k: cache / f"plan_{k:02d}.mp4"  # noqa: E731
    failed: dict[int, str] = {}
    _ensure_sheet(ctx, cf, cache, home, key, bible, fast, prog, source=source)

    reference_photo = source  # the ORIGINAL photo stays the single identity reference
    prev_last: Path | None = None
    attempts_max = max(1, int(ctx.params.get("segment_attempts", 2)))
    done = 0
    started = time.monotonic()

    for k in range(1, n + 1):
        clip = clip_of(k)
        png = cache / f"plan_{k:02d}.png"
        sc = scenes[k - 1]
        record = shots["shots"].setdefault(str(k), {})

        if clip.exists() and clip.stat().st_size > 0:  # resumable: segment already produced
            last = _last_frame(ff, clip, cache / f"plan_{k:02d}.last.png")
            prev_last = None if record.get("refused") else last or prev_last
            done += 1
            continue

        # start image: segment 1 = its still (given image or generated); k>1 = the real last frame of k-1
        if k > 1 and prev_last is not None and prev_last.exists():
            shutil.copyfile(prev_last, png)
            record["anchored_from"] = f"plan_{k - 1:02d}.mp4"
            ctx.log(f"shot {k}: starts from the true last frame of shot {k - 1}")
        elif not png.exists():
            try:
                ctx.log(f"shot {k}/{n}: image")
                prog.step(f"plan {k} : image (Qwen)", k - 1)
                _make_image(ctx, cf, cache, home, key, k, sc, bible, fast, prog, record)
            except TransientError:
                raise
            except AdapterError as e:
                failed[k] = str(e)
                ctx.log(f"shot {k} image failed: {e}")
                continue
            if reference_photo is None:
                reference_photo = png

        best: tuple[tuple, Path, dict[str, Any], str] | None = None  # (rank, clip, verdict, frames hash)
        prompt = A.motion_prompt(bible, sc)
        extra = [f"{name}: {sc[key_]}" for name, key_ in (("camera", "camera_motion"), ("action", "action")) if sc.get(key_)]
        if extra:
            prompt = prompt + ". " + "; ".join(extra) + "."
        record.pop("brake", None)
        t0 = time.monotonic()
        for attempt in range(1, attempts_max + 1):
            if best is not None and _repair_over_budget(ctx, shots, started):
                ctx.log(f"shot {k}: still refused, but the correction budget of the ticket is spent")
                record["brake"] = "budget"
                break
            t0 = time.monotonic()
            trial = cache / f"plan_{k:02d}.essai{attempt}.mp4"  # becomes the shot only once it was looked at
            try:
                ctx.log(f"shot {k}/{n}: animation (attempt {attempt})")
                prog.step(f"plan {k} : animation (Wan 2.2, 5 s)", done)
                if best is not None:
                    _free_ollama(ctx, prog)  # the inspector gives the card back
                W, H = C.wan_size(1344, 768)
                start = cf.to_input(png, f"{ctx.task.ticket_id}_plan_{k:02d}.png")
                record.update(motion_prompt=sc["motion_prompt"], motion_seed=C.seed(), fast=fast)
                g = C.wan_i2v_graph(
                    prompt, start, W, H, C.wan_length(CLIP_MAX_S), record["motion_seed"], fast,
                    f"usine/{ctx.task.ticket_id}_p{k:02d}_f",
                )
                frames = sorted(f for f in cf.outputs(cf.run(g, _left(ctx), prog.tick)) if f.suffix.lower() == ".png")
                if len(frames) < 5:
                    raise AdapterError(f"shot {k}: the animation gave {len(frames)} frame(s)")
                prog.step(f"plan {k} : montage du plan", done)
                _frames_to_clip(ff, frames, trial)
            except TransientError:
                raise
            except AdapterError as e:
                ctx.log(f"shot {k} failed: {e}")
                if best is None:
                    failed[k] = str(e)
                continue
            finally:
                if best is not None:
                    shots["repair_seconds"] = round(float(shots.get("repair_seconds") or 0) + time.monotonic() - t0, 1)
            failed.pop(k, None)
            sampled = _sample_frames(ff, trial, cache / "frames" / f"seg_{k:02d}", n=4)
            record["sampled_frames"] = [p.name for p in sampled]
            _lend_card(ctx, cf, prog)
            verdict = _verify_segment(ctx, bible, sc, sampled, reference_photo)
            fh = _frames_hash(sampled)
            score, ident = verdict.get("score") or 0, verdict.get("identity_score") or 0
            rank = (bool(verdict.get("ok", True)), min(score, ident), score + ident)
            previous = best
            if best is None or rank > best[0]:
                best = (rank, trial, verdict, fh)
            if rank[0]:
                break
            ctx.log(f"shot {k}: segment refused ({'; '.join(verdict.get('issues') or [])[:200]})")
            if previous is not None and best is previous:  # brake: another seed did no better, a third would not either
                record["brake"] = "unchanged" if previous[3] == fh else "no_progress"
                ctx.log(f"shot {k}: the repair is not better ({record['brake']}): the best attempt stays")
                break
            if attempt < attempts_max:
                prompt = _repair_prompt(ctx, prompt, verdict.get("issues") or [])
                record["repair_attempt"] = attempt + 1
        if best is not None:
            _, chosen, verdict, fh = best
            record.update(segment_verdict=verdict, frames_hash=fh, refused=not verdict.get("ok", True))
            shutil.copyfile(chosen, clip)
            for f in cache.glob(f"plan_{k:02d}.essai*"):
                f.unlink(missing_ok=True)
            done += 1
            prog.shot_done(time.monotonic() - t0, [png.name, clip.name])
            prog.step(f"plan {k} fini", done)
            _free_ollama(ctx, prog)  # the inspector gives the card back before the next shot
            prev_last = None if record["refused"] else _last_frame(ff, clip, cache / f"plan_{k:02d}.last.png")
        C._write(cache / "shots.json", shots)

    for k in failed:
        for cur, old in aside.get(k) or []:  # made again and failed: the previous version goes back in the video
            shutil.copyfile(old, cur)
    C._write(cache / "shots.json", shots)
    clips = [clip_of(k) for k in range(1, n + 1) if clip_of(k).exists() and clip_of(k).stat().st_size > 0]
    skipped = [f"{k}: {failed[k][:160]}" for k in sorted(failed)]
    return clips, skipped


def _assemble_quality(ff: str, clips: list[Path], cache: Path, ctx: RunContext | None = None) -> Path:
    """Join the segments with overlap + cross-fade, same framing and a light colour/exposure normalisation,
    then interpolate frames for smoothness. Falls back to a plain concat if a filter fails."""
    W, H = C.wan_size(1344, 768)
    out = cache / "video.mp4"
    n = len(clips)
    durs = [(_probe_seconds(ff, c) or float(CLIP_MAX_S)) for c in clips]
    overlap = max(0.0, min(0.5, min(durs) / 4.0)) if n > 1 else 0.0
    base = (
        f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,"
        f"setsar=1,fps={FPS},settb=AVTB,eq=contrast=1.02:saturation=1.03:brightness=0.01"
    )
    inputs: list[str] = []
    parts: list[str] = []
    for i, c in enumerate(clips):
        inputs += ["-i", str(c)]
        parts.append(f"[{i}:v]{base}[v{i}]")
    if n > 1 and overlap > 0.02:
        acc = "v0"
        cur = durs[0]
        for i in range(1, n):
            off = max(0.0, cur - overlap)
            nxt = f"x{i}"
            parts.append(f"[{acc}][v{i}]xfade=transition=fade:duration={overlap:.3f}:offset={off:.3f}[{nxt}]")
            acc = nxt
            cur = cur + durs[i] - overlap
        tail = f"[{acc}]"
    else:
        tail = "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0"
        parts.append(tail + "[cat]")
        tail = "[cat]"
    # frame interpolation (16 -> 32 fps) only on the final stream
    filter_complex = ";".join(parts) + f";{tail}minterpolate=fps={FPS * 2}:mi_mode=blend[out]"
    cmd = [
        ff, "-y", "-loglevel", "error", *inputs, "-filter_complex", filter_complex,
        "-map", "[out]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "20", "-an", str(out),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        # fallback: plain concat + scale (never lose the video because an optional filter is missing)
        lst = cache / "concat.txt"
        lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips), encoding="utf-8")
        fb = [ff, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-vf", f"scale={W}:{H},fps={FPS}",
              "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "20", "-an", str(out)]
        rf = subprocess.run(fb, capture_output=True, text=True, timeout=1800)
        if rf.returncode != 0 or not out.exists():
            raise AdapterError("ffmpeg could not join the shots: " + ((r.stderr or rf.stderr or "")[-600:]))
    return out


def _final_continuity_check(ctx: RunContext, ff: str, out: Path, cache: Path, bible: dict[str, Any], source_photo: Path | None) -> dict[str, Any]:
    """Last look at the assembled video before delivery: the vision model checks that segments flow consistently
    (same characters, style, no jump). Never fatal: no model -> checked False and the video is still delivered."""
    log = getattr(ctx, "log", None) or (lambda *a, **k: None)
    frames = _sample_frames(ff, out, cache / "frames" / "final", n=5)
    if not frames:
        return {"ok": True, "checked": False, "issues": []}
    images = [A.b64(p) for p in frames] + ([A.b64(source_photo)] if source_photo else [])
    prompt = (
        "You are the continuity inspector of an assembled video. The images are frames sampled across the WHOLE "
        "assembled video in temporal order (and the ORIGINAL reference photo last, when given). Check: continuity of "
        "characters (faces, clothes, colours vs the reference photo), style, counts, and that consecutive frames do "
        "not jump incoherently. Answer JSON: continuity_ok (bool), score 0-10, issues (short list)."
    )
    try:
        v = _ask_vision(ctx, prompt, CONTINUITY_SCHEMA, images)
    except Exception as e:  # noqa: BLE001
        log(f"continuity inspector unavailable: {str(e)[:200]}")
        return {"ok": True, "checked": False, "issues": []}
    ok = bool(v.get("continuity_ok", True))
    score = max(0, min(10, int(v.get("score", 0) or 0)))
    return {"ok": ok and score >= SEGMENT_PASS, "checked": True, "score": score,
            "issues": [str(x) for x in v.get("issues") or []][:6]}


def _left(ctx: RunContext) -> float:
    return max(60.0, ctx.remaining_s - 60)


def _frames_to_clip(ff: str, frames: list[Path], clip: Path) -> None:
    lst = clip.with_suffix(".txt")
    lst.write_text("".join(f"file '{f.as_posix()}'\nduration {1 / FPS:.6f}\n" for f in frames), encoding="utf-8")
    tmp = clip.with_name(clip.stem + ".part.mp4")
    cmd = [
        ff,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(lst),
        "-r",
        str(FPS),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "18",
        "-an",
        str(tmp),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if p.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        raise AdapterError("ffmpeg could not make the shot: " + (p.stderr or "")[-400:])
    os.replace(tmp, clip)
    lst.unlink(missing_ok=True)


def _probe_seconds(ff: str, f: Path) -> float | None:
    probe = str(Path(ff).with_name("ffprobe.exe" if ff.endswith(".exe") else "ffprobe"))
    try:
        p = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)], capture_output=True, text=True, timeout=60
        )
        return round(float(p.stdout.strip()), 1)
    except Exception:
        return None
