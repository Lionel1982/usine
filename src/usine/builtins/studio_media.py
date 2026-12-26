"""media.image and media.workflow: images and the owner's own ComfyUI workflows, made in ComfyUI by the factory itself.

14/12 (the owner: « tu as ComfyUI de dispo… quand on demande une image il faut utiliser ces capacités ; j'ai créé des workflows
ComfyUI qui doivent être réexploités », then « le studio appelle l'usine mais l'usine ne doit pas appeler le studio »). Both talk
to ComfyUI directly (builtins/comfy.py); the Studio is never called nor started. Only the owner's workflow FILES are read where he
keeps them (projets/comfy of the Studio's folder, ComfyUI/user/default/workflows):
  media.image    : Qwen Image (the Studio's own graph and models), N images from a prompt, optional source image (edit);
  media.workflow : one of the workflows of projets/comfy or ComfyUI/user/default/workflows (API format), run with the values
                   the planner chose ("<node>.<field>": value), every file it produces kept (images, 3D models, video).
The planner sees the list of workflows (workflows_for_planner) with their display names and editable fields.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .. import modeler
from .. import start_image as SI
from ..adapters.base import AdapterError, CardBusy, Result, RunContext, TransientError
from . import artdir as AD
from . import comfy as C
from . import video as V
from .llm import ask_json

COMFY_DIR = C.COMFY_DIR
PAID_PROVIDERS = (
    "Tencent",
    "Kling",
    "Luma",
    "Runway",
    "OpenAI",
    "Gemini",
    "Recraft",
    "Ideogram",
    "Stability",
    "Pika",
    "Pixverse",
    "Veo",
    "Moonvalley",
    "Rodin",
    "Tripo",
    "Meshy",
    "Bfl",
    "Vidu",
    "ByteDance",
    "Hailuo",
)
TEXT_FIELDS = {
    "text",
    "prompt",
    "positive",
    "negative",
    "image",
    "seed",
    "width",
    "height",
    "length",
    "steps",
    "frames",
    "duration",
    "seconds",
    "filename_prefix",
}

# 22/12 (golem ticket): a media.image step feeding image-to-3D used the ticket SPEC as its prompt ("un modèle 3D texturé ... .glb ...
# rendus multi-angles"). Qwen drew a 2x2 turnaround sheet of wireframed golems, and the modeler faithfully made four 3D golems in one
# GLB. A concept image for 3D is a finished 2D illustration of ONE subject in ONE view, never a mesh drawing nor a character sheet.
CONCEPT_FOR_3D_RULES = (
    "2D concept art only, NOT a 3D render and NOT a technical drawing: ONE single subject, entire body fully visible, ONE single "
    "front view, centred on a plain uniform neutral background. No turnaround or character sheet, no multiple views, no duplicate figures, no grid, no wireframe "
    "or visible polygon edges, no construction lines or sketch guides, no blueprint dimensions, no text, no labels."
)

# 23/12 (ticket 3D d'une personne sur photo): the redesign drew a stranger because its prompt described nobody. When a reference picture
# exists, the final prompt STARTS with this instruction, added after the prompt was rewritten so that no rewrite can lose it.
IDENTITY_RULE = (
    "Redraw exactly the same character or subject as the reference image: same face, hairstyle, outfit, colours, emblems and "
    "accessories. Change only what the request or the reviewers' remarks require (style, posture). One single subject, seen from the "
    "front, on a plain uniform background."
)


def _has_reference(ctx: RunContext) -> bool:
    if ctx.params.get("original_reference"):
        return True
    return bool(ctx.params.get("remake") and (ctx.inputs.get("image") or ctx.inputs.get("images")))



# 23/12 (the owner, ticket): an attached photo of a character went straight into image-to-3D. The modeler
# copies everything it sees (room, furniture, dramatic pose) because nobody understood the character first. This study is
# the missing step: the vision model describes the subject before the image model draws one clean canonical reference for
# the 3D workflow. `render_prompt` is written by the vision model from what it really sees; the image model then makes a
# single full-body front view, never a turnaround sheet (see CONCEPT_FOR_3D_RULES and the golem incident).
REFERENCE_STUDY_SCHEMA = {
    "type": "object",
    "required": ["subject", "is_character", "identity", "silhouette", "colours", "hidden", "must_keep", "pose", "render_prompt"],
    "properties": {
        "subject": {"type": "string"},
        "is_character": {"type": "boolean"},
        "identity": {"type": "string"},
        "silhouette": {"type": "string"},
        "colours": {"type": "string"},
        "hidden": {"type": "array", "items": {"type": "string"}},
        "must_keep": {"type": "array", "items": {"type": "string"}},
        "pose": {"type": "string"},
        "render_prompt": {"type": "string"},
    },
}

REFERENCE_VIEW_RULE = (
    "Redraw the SAME subject as ONE clean finished 2D reference image for a 3D artist: exactly ONE subject, whole body from "
    "head to feet fully visible, facing the viewer in a simple relaxed standing pose with arms slightly away from the body, "
    "plain uniform light neutral background, no scenery, no furniture, no props, no other person, no shadow, no text, no labels."
)


def _reference_study_prompt(request: str) -> str:
    return (
        "You are preparing the brief a character artist needs BEFORE any 3D model is generated. Look carefully at the "
        "reference image (Image 1). Do not describe the final 3D deliverable and do not make a model.\n\n"
        f"USER REQUEST: {(request or '').strip() or '(no text)'}\n\n"
        "Understand the SUBJECT of the image as a character/design: its identity, distinctive features, shape and colours. "
        "Use ONLY visible evidence and the request. Never guess a name, backstory, costume, accessory or attribute you "
        "cannot see. Do not describe the room, furniture, lighting, other people, props, action or pose when they are "
        "staging and not part of the design. If the picture shows a person, describe the character as an artist would: "
        "apparent age, face, eyes, hair (cut, fringe, length), skin tone, build and proportions, permanent features, "
        "visible clothing and accessories, or the absence of clothing. Describe the character design, not the staging "
        "or a sexual act.\n\n"
        "The next image will be drawn by an image model from Image 1 and this study. It must be a clean 2D reference for a "
        "3D artist: exactly ONE subject, whole body from head to feet, one front view, simple relaxed standing pose, plain "
        "uniform light neutral background, no scenery, no furniture, no props, no other figure, no shadow, no text. It is "
        "one single view, never a turnaround sheet or a grid of views.\n\n"
        "Return JSON. subject: a short visible English name, e.g. 'Woman with black bob'; is_character: true for a "
        "person, animal or creature; identity: a precise English paragraph another artist could draw from; silhouette: "
        "build and proportions; colours: main colours and materials; hidden: parts not clearly visible in the source; "
        "must_keep: 3 to 6 short defining features; pose: a neutral standing pose for the reference; render_prompt: one "
        "complete English prompt for the clean reference picture, naming every defining feature and asking for ONE "
        "single full-body front-view subject with no scene. Answer in English."
    )


def _reference_prompt(study: dict[str, Any]) -> str:
    brief = str(study.get("render_prompt") or "").strip()
    if not brief:
        details = [str(study.get(k) or "").strip() for k in ("subject", "identity", "silhouette", "colours")]
        brief = "Character reference for one 3D asset: " + ". ".join(p for p in details if p)
    parts = [brief.rstrip(".")]
    identity = str(study.get("identity") or "").strip().rstrip(".")
    if identity and identity.lower() not in brief.lower():
        parts.append("Identity to preserve exactly: " + identity)
    keeps = [str(x).strip().rstrip(".") for x in study.get("must_keep") or [] if str(x).strip()]
    if keeps:
        parts.append("Defining features that must stay visible: " + "; ".join(keeps))
    parts += [REFERENCE_VIEW_RULE, CONCEPT_FOR_3D_RULES]
    return ". ".join(p.rstrip(".") for p in parts if p.rstrip(".")) + "."


def _study_reference(ctx: RunContext, image: Path, request: str) -> dict[str, Any]:
    """Ask the vision model to understand the reference subject before any 3D reference image is drawn."""
    prompt = _reference_study_prompt(request)
    end = time.monotonic() + 600
    while True:
        try:
            study = ask_json(ctx, "vision", prompt, REFERENCE_STUDY_SCHEMA, images=[AD.b64(image)])
            break
        except CardBusy as e:  # a ComfyUI grace period after the previous image step: wait, do not fail the 3D line
            if time.monotonic() > end:
                raise AdapterError(f"could not study the reference image: GPU still busy ({str(e)[:200]})") from e
            time.sleep(15)
        except Exception as e:  # noqa: BLE001 - no study means no blind 3D generation
            raise AdapterError(f"could not study the reference image before making the 3D reference: {str(e)[:300]}") from e
    if not isinstance(study, dict) or not str(study.get("identity") or "").strip() or not str(study.get("render_prompt") or "").strip():
        raise AdapterError("the vision model did not understand the reference subject (empty study)")
    ctx.log("reference studied: " + str(study.get("subject") or "?"))
    return study


def _concept_for_3d(ctx: RunContext) -> bool:
    """Is this media.image the reference picture that a later media.workflow step will turn into a 3D model?"""
    from ..contracts import Task

    if ctx.task.capability != "media.image":
        return False
    for t in ctx.artifacts.store.find(Task, ticket_id=ctx.task.ticket_id):
        if t.id == ctx.task.id or t.capability != "media.workflow":
            continue
        if ctx.task.id in (t.depends_on or []):
            return True
        if any(isinstance(v, dict) and v.get("from_task") == ctx.task.id for v in (t.inputs or {}).values()):
            return True
    return False


def _concept_prompt(ctx: RunContext) -> str:
    """A picture brief for the concept art, built from the blueprint's subject instead of the final 3D deliverable's words."""
    from .. import product
    from ..contracts import Ticket

    store, tid = ctx.artifacts.store, ctx.task.ticket_id
    bp = product.load_json(store, ctx.artifacts, tid, product.BLUEPRINT_NAME) or {}
    assets = [a for a in bp.get("assets") or [] if a.get("asset_id") in set(ctx.params.get("asset_ids") or [])] or list(bp.get("assets") or [])
    entities = {e.get("entity_id"): e for e in bp.get("entities") or []}
    details: list[str] = []
    for asset in assets[:1]:
        entity = entities.get(asset.get("entity_id")) or {}
        for text in (entity.get("description"), asset.get("description"), bp.get("description")):
            text = str(text or "").strip().strip(".")
            if text and text.lower() not in {d.lower() for d in details} and not text.lower().startswith("image de référence"):
                details.append(text)
    if not details:
        ticket = store.get(Ticket, tid)
        details = [str((ticket.goal if ticket else "") or ctx.task.title).strip().strip(".")]
    style = str((bp.get("art_direction") or {}).get("style") or "").strip()
    palette = ", ".join((bp.get("art_direction") or {}).get("palette") or [])
    out = "2D concept art for a single 3D asset: " + ". ".join(details) + "."
    if style:
        out += f" Art direction: {style}."
    if palette:
        out += f" Palette: {palette}."
    return out


def workflow_dirs() -> list[Path]:
    return [Path(V.STUDIO_ROOT) / "projets" / "comfy", Path(COMFY_DIR) / "user" / "default" / "workflows"]


def list_workflows(dirs: list[Path] | None = None, settings_file: Path | None = None) -> list[dict[str, Any]]:
    """Same listing as the Studio's workflows.js (first folder wins on a name), API format only (a UI-format file cannot be
    run), with the fields a request would change and the display name the owner gave."""
    names = {}
    try:
        names = json.loads((settings_file or Path(V.STUDIO_ROOT) / "data" / "workflows_reglages.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    out: dict[str, dict[str, Any]] = {}
    for d in dirs if dirs is not None else workflow_dirs():
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            name = f.name[: -len(".api.json")] if f.name.endswith(".api.json") else f.name[: -len(".json")]
            if name in out:
                continue
            try:
                g = json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(g, dict) or "nodes" in g:
                continue  # interface format: the Studio refuses it too
            fields = []
            paid = False
            for nid, node in g.items():
                if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                    continue
                ct = str(node.get("class_type", ""))
                if ct.endswith("Node") and any(x in ct for x in PAID_PROVIDERS):
                    paid = True  # the Studio refuses these (workflow_execution.js, noeudsPayants): not offered
                for k, v in node["inputs"].items():
                    if isinstance(v, (str, int, float, bool)) and (k in TEXT_FIELDS or ct == "LoadImage"):
                        fields.append({"key": f"{nid}.{k}", "node": ct, "value": v if not isinstance(v, str) else v[:80]})
            r = names.get(name) or {}
            out[name] = {
                "name": name,
                "title": r.get("nom_affiche") or name,
                "fields": [f for f in fields if f["node"] == "LoadImage"] + [f for f in fields if f["node"] != "LoadImage"][: max(0, 12 - sum(f["node"] == "LoadImage" for f in fields))],
                "paid_api": paid,
                "file": str(f),
                "profile": modeler.profile_of(name, g),
            }
    return [w for w in out.values() if not w["paid_api"]]


def inventory(dirs: list[Path] | None = None, settings_file: Path | None = None) -> list[dict[str, Any]]:
    """18/12 (the owner: « que je vérifie les workflows à dispo et existants »): EVERY workflow file of the two folders, with why a
    file is not offered to the factory (interface format, paid API) next to the ones it can run."""
    usable = {w["name"]: w for w in list_workflows(dirs, settings_file)}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in dirs if dirs is not None else workflow_dirs():
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json")):
            name = f.name[: -len(".api.json")] if f.name.endswith(".api.json") else f.name[: -len(".json")]
            if name in seen:
                continue
            seen.add(name)
            if name in usable:
                w = usable[name]
                out.append({"name": name, "title": w["title"], "file": w["file"], "state": "usable", "why_not": "", "profile": w["profile"],
                            "inputs": [x for x in w["fields"] if x["node"] == "LoadImage"]})
                continue
            try:
                g = json.loads(f.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                out.append({"name": name, "title": name, "file": str(f), "state": "unreadable", "why_not": "fichier illisible", "profile": None, "inputs": []})
                continue
            ui = isinstance(g, dict) and "nodes" in g
            out.append({"name": name, "title": name, "file": str(f), "state": "interface" if ui else "paid",
                        "why_not": "format interface : l'usine ne sait lancer que le format API (« Save (API format) » dans ComfyUI)" if ui
                        else "utilise une API payante : refusé", "profile": None, "inputs": []})
    return out


def workflows_for_planner() -> str:
    from .. import comfy_resources as CR

    ws = [w for w in list_workflows() if not (w.get("profile") or {}).get("needs_several_views")]
    if not ws:
        return ""
    lines = []
    for w in ws:
        f = ", ".join(f"{x['key']} ({x['node']}={x['value']!r})" for x in w["fields"][:6])
        lines.append(f"- {w['name']} — {w['title']}: {w['profile']['summary']}. Fields: {f}")
    return (
        "COMFYUI WORKFLOWS OF OWNER (capability media.workflow, params.workflow = the name, params.values = "
        '{"<node>.<field>": value}; an attached image goes into a LoadImage field as "{attachment:N}"):\n' + "\n".join(lines)
        + "\nOptional on media.workflow: params.auto_lora (default true for an image or a video: the factory picks and chains the content LoRA that fit the request; false to run the workflow as it is; fast=true also takes a speed LoRA and sets the sampler to its steps), "
        "params.loras=[files], params.ops=[set/add/remove edits of the graph].\n" + CR.summary(CR.scan())
    )


def _local_file(ctx: RunContext, value: Any) -> Path | None:
    """An attached file (artifact id or absolute path) -> its path on disk."""
    if isinstance(value, str) and value.startswith("art_"):
        from ..contracts import Artifact

        a = ctx.artifacts.store.get(Artifact, value)
        return Path(ctx.artifacts.path(a)) if a else None
    if isinstance(value, str) and os.path.isabs(value) and os.path.isfile(value):
        return Path(value)
    if isinstance(value, str) and value.strip() and not value.startswith("{") and ("/" in value or "." in value):
        # 25/12 : le planificateur donne parfois le NOM d'un artefact (ex. "assets/planche_turnaround.png"), pas son id ni un
        # chemin absolu (valeurs d'un champ image d'un media.workflow). On resout vers la derniere version de ce nom.
        from ..contracts import Artifact

        base = value.rsplit("/", 1)[-1]
        found = [a for a in ctx.artifacts.store.find(Artifact, ticket_id=ctx.task.ticket_id) if a.name in (value, base)]
        if found:
            a = max(found, key=lambda x: x.version)
            return Path(ctx.artifacts.path(a))
    return None


def _as_list(v: Any) -> list[Any]:
    """An image given as an id, a path, a list, or the outputs of an upstream task ({"images": [...]} / {"files": [...]})."""
    if not v:
        return []
    if isinstance(v, dict):
        return _as_list(v.get("images") or v.get("files") or v.get("image"))
    return list(v) if isinstance(v, (list, tuple)) else [v]


def _assemble(ctx: RunContext, name: str, g: dict) -> dict:
    """23/12 (the owner): the factory picks the LoRA that fit the request (comfy_resources) and chains them. For a workflow that makes an
    image or a video this is on unless params.auto_lora is false; only content LoRA are taken, an accelerator (fewer steps) only with
    params.fast = true, because it also needs the sampler set to its steps and cfg 1. params.loras = [files] names them,
    params.ops = [{"op": "set"|"add"|"remove", ...}] edits the graph (comfy_compose). The choice is logged with its reason."""
    from .. import comfy_compose as CC
    from .. import comfy_resources as CR

    if ctx.params.get("ops"):
        g = CC.apply_ops(g, list(ctx.params["ops"]))
    w = next(x for x in list_workflows() if x["name"] == name)
    auto = ctx.params.get("auto_lora")
    if auto is None:
        auto = w["profile"].get("gives") in ("image", "video")
    if auto or ctx.params.get("loras"):
        if ctx.params.get("loras"):
            picks = [{"file": str(f), "strength": 1.0, "stage": ""} for f in ctx.params["loras"]]
            g, notes = CC.add_loras(g, picks)
        else:
            out = CC.compose(g, w["profile"], _prompt_text(ctx), CR.scan(home=getattr(ctx.settings, "home", None)), fast=bool(ctx.params.get("fast", False)))
            g, notes = out["graph"], [f"{p['file']} x{p['strength']}: {p['reason']}" for p in out["picks"]]
        ctx.log(f"workflow {name}: LoRA chosen by the factory: {notes or 'none'}")
    bad = CC.validate(g)
    if bad:
        raise AdapterError(f"workflow {name}: the assembled graph would be refused: {bad[:4]}")
    return g


def _prompt(ctx: RunContext) -> str:
    from .. import structure

    base = _prompt_text(ctx)
    if _concept_for_3d(ctx) and "no wireframe" not in base.lower():
        base = f"{base}. {CONCEPT_FOR_3D_RULES}"
    art = structure.facts(ctx, "art", 300)  # 17/12: the project's art direction goes into every picture of the project
    out = f"{base}. Art direction of the project: {art}" if art and art.lower() not in base.lower() else base
    return _with_continuity(ctx, out)


CONTINUITY_REF_RULE = (
    "Take from the reference image(s) ONLY the identity of the characters (same faces, hair, clothes, colours) and the art style; "
    "do NOT copy their setting, pose or framing."
)


def _continuity_refs(ctx: RunContext, prompt: str) -> list[Path]:
    from .. import continuity
    from ..contracts import Ticket

    t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    home = getattr(ctx.settings, "home", None) or ctx.workdir
    return continuity.reference_files(home, str(getattr(t, "project_id", "") or ""), prompt)


def _with_continuity(ctx: RunContext, prompt: str) -> str:
    """23/12: the project's validated characters, objects and places named by the request, and its rules of coherence, as they were
    fixed. Elements that belong to ANOTHER project are never mixed in: they are reported and the prompt is left as asked."""
    from .. import continuity
    from ..contracts import Ticket

    t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    pid = str(getattr(t, "project_id", "") or "")
    block, foreign = continuity.for_prompt(getattr(ctx.settings, "home", None) or ctx.workdir, pid, prompt)
    if foreign:
        ctx.log("continuity: " + ", ".join(f"{f['name']} ({f['project']})" for f in foreign[:4]) + " belong to other projects: not used")
    from .. import quality_loop

    home = getattr(ctx.settings, "home", None) or ctx.workdir
    hints = quality_loop.hints_for(home, ctx.task.ticket_id, "image")  # corrections adopted on evidence, or the one this redo tests
    out = f"{prompt}. {block}" if block and block not in prompt else prompt
    return f"{out}. {' '.join(hints)}" if hints else out


def _prompt_text(ctx: RunContext) -> str:
    from ..contracts import Ticket

    t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    explicit = ctx.params.get("prompt") or ctx.inputs.get("prompt") or ctx.inputs.get("request")
    if explicit:
        return str(explicit)
    # Never give the final 3D spec ("textured 3D model, .glb, triangle budget") to an image model that must draw the concept.
    if _concept_for_3d(ctx):
        return _concept_prompt(ctx)
    return str((t.spec or t.goal if t else "") or ctx.task.title)


def _start(ctx: RunContext, kind: str, total: int) -> tuple[C.Comfy, C.Progress]:
    from ..contracts import Ticket

    t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    home = Path(getattr(ctx.settings, "home", None) or ctx.workdir)
    prog = C.Progress(home / "media" / ctx.task.ticket_id, ctx.task.ticket_id, str(getattr(t, "title", "") or ctx.task.title), kind, total)
    prog.step("démarrage de ComfyUI", 0)
    cf = C.Comfy()
    cf.ticket_id = ctx.task.ticket_id
    try:
        cf.ensure(getattr(ctx, "gate", None), ctx.log)
        V._free_ollama(ctx, prog)
    except BaseException:
        C.clear_busy(ctx.task.ticket_id)
        raise
    return cf, prog


def _left(ctx: RunContext) -> float:
    return max(60.0, ctx.remaining_s - 30)


def _save_as(value: Any) -> str:
    """params.save_as: where the picture goes inside the ticket, without extension ("app/assets/cat")."""
    p = str(value or "").replace("\\", "/").strip().lstrip("/")
    if p.lower().endswith(".png"):
        p = p[:-4]
    if p and (".." in p.split("/") or ":" in p):
        raise AdapterError(f"refused path: {value!r}")
    return p


REWRITE_SCHEMA = {"type": "object", "properties": {"prompt": {"type": "string"}}, "required": ["prompt"]}

# 23/12 (owner: the reworked 3D model is much more faithful; the judge will refuse details and the factory must correct it
# partially). A partial correction starts from the factory's own reference image (not the original photo) and changes only
# what the review named: same character, pose, framing, colours and background everywhere else.
PARTIAL_EDIT_RULE = (
    "This is a PARTIAL CORRECTION of the attached existing reference image, not a new illustration. Change ONLY the specific "
    "details described above. Keep everything else identical: same character, same face, hair, silhouette, body proportions, "
    "pose and framing, clothing, accessories, colours, background and lighting. Do not redesign the character, do not change "
    "the composition, do not add scenery, props, other figures or text."
)


def _corrected_prompt(ctx: RunContext, prompt: str, feedback: str, made: str = "picture", ask: Any = None) -> str:
    """The prompt written again so that the picture (or the video clip) answers the remark. 23/12 (ticket « combat »): the remark itself was glued
    to the prompt; an image model draws what it reads, so « les cheveux verts » written as a fault gave green hair, and the
    longer complaints came out as text in the picture. No rewrite possible: the original prompt alone."""
    try:
        ans = (ask or ask_json)(
            ctx, "writer",
            f"A model made a {made} from this prompt:\n{prompt}\n\nThe reviewers said:\n{feedback}\n\n"
            "Write the prompt again so that the new one is right. Keep the subject, style and framing of the original. Describe "
            "only what must be SEEN. Never quote or mention a fault, a remark or a file, and never name something that must "
            "not appear: describe what stands in its place. "
            f"Ignore the remarks that are not about this {made}.",
            REWRITE_SCHEMA, retries=1,
        )
        return str(ans.get("prompt") or "").strip() or prompt
    except TransientError:
        raise
    except AdapterError as e:
        ctx.log(f"the prompt could not be rewritten, the original one is used: {e}")
        return prompt


def _image_loras(ctx: RunContext, g: dict, prompt: str) -> dict:
    """23/12 (the owner, « oui, avec garde-fous »): the ordinary image line also lets the factory pick the content LoRA that fit the
    request (same generic function as media.workflow). Off with params.auto_lora = false or "image_auto": false in comfy_resources.json;
    any failure leaves the graph as it was (no LoRA). What was chosen is logged."""
    from .. import comfy_compose as CC
    from .. import comfy_resources as CR

    if ctx.params.get("auto_lora") is False:
        return g
    try:
        home = getattr(ctx.settings, "home", None)
        if not CR.load_settings(home).get("image_auto", True):
            return g
        profile = {"gives": "image", "takes": ["image"] if any(n.get("class_type") == "LoadImage" for n in g.values()) else []}
        out = CC.compose(g, profile, prompt, CR.scan(home=home), fast=False)
        bad = CC.validate(out["graph"])
        if bad:
            raise ValueError(f"graph refused: {bad[:3]}")
        notes = [f"{p['file']} x{p['strength']}: {p['reason']}" for p in out["picks"]]
        ctx.log(f"image: LoRA chosen by the factory: {notes or 'none'}")
        return out["graph"]
    except Exception as e:  # noqa: BLE001 - guard: never lose the image because of the LoRA choice
        ctx.log(f"image: LoRA choice skipped, made without ({type(e).__name__}: {e})")
        return g


def _figure_request(ctx: RunContext) -> str:
    """The words of the whole request of the ticket (the pose is asked there, not always in the step's own text)."""
    from ..contracts import Ticket

    try:
        t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
        if t is not None:
            return str(t.goal or t.spec or t.title or "")
    except Exception:  # noqa: BLE001
        pass
    return str(ctx.inputs.get("request") or ctx.task.title or "")


def _sheet_from_views(ctx: RunContext, cf: Any, prog: Any, names: list[Any], fast: bool, lora_source: str) -> tuple[list[Path], dict[str, Any]]:
    """The 2x2 turnaround sheet made of FOUR pictures (front, back, left, right), each drawn from the same reference and composed
    here: an exact grid, and four different views (a view that equals another is drawn once more). Returns (the sheet, its check)."""
    made: dict[str, Path] = {}
    redrawn: list[str] = []
    for view, _desc in SI.SHEET_VIEWS:
        for attempt in (1, 2):
            g = C.qwen_graph(SI.view_prompt("3D character turnaround view", view), C.seed(), 4 if fast else 40,
                             f"usine/{ctx.task.ticket_id}_v_{view}", "portrait", names)
            g = _image_loras(ctx, g, lora_source)
            files = [f for f in cf.outputs(cf.run(g, _left(ctx), prog.tick)) if f.suffix.lower() == ".png"]
            if not files:
                raise AdapterError(f"no picture for the {view} view")
            others = [made[o] for o in ("front", "back", "left") if o in made and not (view == "right" and o in ("front", "left"))]
            if attempt == 1 and view != "front" and any(SI.views_alike(files[0], o) for o in others):
                redrawn.append(view)
                continue
            made[view] = files[0]
            break
    out = ctx.workdir / f"{ctx.task.ticket_id}_turnaround_sheet.png"
    SI.compose_sheet(made, out)
    return [out], {"composed_from_views": list(made), "redrawn_views": redrawn, "sheet_problems": SI.sheet_problems(out)}


def image(ctx: RunContext) -> Result:
    count = max(1, min(int(ctx.params.get("count", 1)), 6))
    fast = ctx.params.get("quality", "qualite") != "qualite"
    fmt = ctx.params.get("format", "carre")
    src = [_local_file(ctx, x) for x in _as_list(ctx.inputs.get("images")) + _as_list(ctx.inputs.get("image"))]
    prompt = _prompt(ctx)
    if not any(src) and not ctx.params.get("study_reference"):
        # 23/12: the validated pictures of the characters and the style this request names are given to the image model, not only
        # described in words: same face, same clothes, same look as in the earlier productions of the PROJECT
        src = _continuity_refs(ctx, prompt)
        if src:
            ctx.log(f"continuity: {len(src)} validated reference picture(s) given to the image model")
            prompt = f"{prompt}. {CONTINUITY_REF_RULE}"
    study_id: str | None = None
    lora_source: str | None = None
    if ctx.params.get("study_reference") and any(src):
        # 23/12: understand the character/object BEFORE drawing the clean reference that feeds image-to-3D.
        study = _study_reference(ctx, next(p for p in src if p), str(ctx.inputs.get("request") or ctx.task.title))
        study_id = ctx.save_json("planning/reference_study.json", study).id
        prompt = _reference_prompt(study)
        lora_source = prompt
    save_as = _save_as(ctx.params.get("save_as"))
    if ctx.params.get("feedback"):  # made again after a review or the owner's remark
        prompt = _corrected_prompt(ctx, prompt, str(ctx.params["feedback"]))
    if ctx.params.get("partial_edit"):
        prompt = f"{prompt}. {PARTIAL_EDIT_RULE}"
    if ctx.params.get("suffix"):  # e.g. the 3D line: the object alone on a plain background
        prompt = f"{prompt}. {ctx.params['suffix']}"
    if ctx.params.get("from_sketches"):
        prompt = (
            f"{prompt}. The attached image is the sketch sheet made first: use it to choose ONE pose and the style of "
            "the same single character, then draw that ONE character as the final finished concept art. "
            "Do not reproduce the sheet or several figures, do not copy its pencil lines or its background."
        )
    if _has_reference(ctx) and not prompt.startswith(IDENTITY_RULE):
        prompt = f"{IDENTITY_RULE} {prompt}"
    if ctx.params.get("from_sketches") and any(src):  # 24/12: ONE pose of the sheet goes to the final picture, never the whole sheet
        src = [SI.pick_panel(x, ctx) if x else x for x in src]
    cf, prog = _start(ctx, "image", count)
    ids: list[str] = []
    start_check: dict[str, Any] | None = None
    figure_check: dict[str, Any] | None = None
    sheet_check: dict[str, Any] | None = None
    try:
        names = [cf.to_input(p, f"{ctx.task.ticket_id}_src{k}{p.suffix.lower()}") for k, p in enumerate(src, 1) if p][:3]
        for k in range(1, count + 1):
            prog.step(f"image {k} sur {count} (Qwen)", k - 1)
            t0 = time.monotonic()
            def _run(extra: str = "", k: int = k) -> list[Path]:
                g = C.qwen_graph(f"{prompt}. {extra}" if extra else prompt, C.seed(), 4 if fast else 40, f"usine/{ctx.task.ticket_id}_img{k}", fmt, names)
                g = _image_loras(ctx, g, lora_source or _prompt_text(ctx))
                return [f for f in cf.outputs(cf.run(g, _left(ctx), prog.tick)) if f.suffix.lower() == ".png"]

            files = None
            if count == 1 and SI.sheet_guard_on(ctx) and names:
                # 26/12 (the owner) : la planche est COMPOSEE de quatre images (face, dos, gauche, droite), une vue par image, comme Studio creation
                try:
                    files, sheet_check = _sheet_from_views(ctx, cf, prog, names, fast, lora_source or _prompt_text(ctx))
                except TransientError:
                    raise
                except Exception as e:  # noqa: BLE001 - the one-picture sheet below is the fallback
                    ctx.log(f"sheet from four views failed ({e!r}): the sheet is drawn in one picture")
                    files = None
            sheet_done = files is not None
            if files is None:
                files = _run()
            if count == 1 and SI.figure_guard_on(ctx, _figure_request(ctx)):  # 24/12: one figure, large (no turnaround sheet to the 3D)
                files, figure_check = SI.figure_guard(ctx, files, _run)
            if count == 1 and not sheet_done and SI.sheet_guard_on(ctx):  # 26/12: the 4-view sheet is a real 2x2 grid before it goes to the multi-view 3D
                files, sheet_check = SI.sheet_guard(ctx, files, _run)
            if count == 1 and SI.enabled(ctx, _figure_request(ctx)):  # 24/12: the starting picture of a figure is looked at before the 3D
                files, start_check = SI.gate(ctx, files, _run, _figure_request(ctx))
            for j, f in enumerate(files):
                suffix = ("" if count == 1 else f"_{k}") + ("" if not j else f"_{j}")
                name = f"{save_as}{suffix}.png" if save_as else f"result/image_{k}{'' if not j else f'_{j}'}.png"
                ids.append(ctx.save_file(
                    name, f, kind="file", mime="image/png",
                    metadata={
                        "asset_ids": list(ctx.params.get("asset_ids") or []),
                        "blueprint_id": ctx.params.get("blueprint_id"),
                        "provider": "comfyui/qwen-image",
                        "task_title": ctx.task.title,
                        "prompt": prompt,
                    },
                ).id)
            prog.shot_done(time.monotonic() - t0, [f"image_{k}.png"])
    finally:
        C.clear_busy(ctx.task.ticket_id)
    if not ids:
        raise AdapterError("ComfyUI made no image")
    prog.data["fait"] = count
    prog.finish(f"terminé : {len(ids)} image(s)")
    out = {"images": ids, "count": len(ids), "prompt": prompt}
    if study_id:
        out["reference_study"] = study_id
    if start_check:
        out["start_image_check"] = start_check
    if figure_check:
        out["start_figure_check"] = figure_check
    if sheet_check:
        out["sheet_check"] = sheet_check
    return Result(outputs=out, log=f"{len(ids)} image(s) made in ComfyUI")


def _fresh_seeds(g: dict, values: dict[str, Any], rng: Any = None) -> list[str]:
    """24/12 (Hunyuan, FIG01): the template's seed is a number saved with the graph, so every run of a workflow redid the SAME
    computation (1,015,212 triangles three times, 802,242 four times, days apart) and a retry after a refusal could not differ.
    Every seed input that holds a plain number and that the request did not set gets a new one; the file itself is untouched."""
    import random

    rng = rng or random.SystemRandom()
    changed: list[str] = []
    for nid, node in g.items():
        ins = node.get("inputs") if isinstance(node, dict) else None
        for field in ("seed", "noise_seed"):
            if isinstance(ins, dict) and isinstance(ins.get(field), int) and not isinstance(ins.get(field), bool) and f"{nid}.{field}" not in values:
                ins[field] = rng.randint(1, 2**50)
                changed.append(f"{nid}.{field}")
    return changed


def _square_nodes(g: dict[str, Any]) -> set[str]:
    """The LoadImage nodes whose picture is read through a CENTRE CROP (CLIPVisionEncode crop = "center").

    24/12 (FIG01 v3b): the Hunyuan 2.1 graph encodes its picture with crop=center, which keeps the central square of the image. A
    tall full-body picture (765 x 1340) lost its head and feet: the 3D model came out without a head and with legs cut at the
    calves, and every tall picture sent to that workflow was decapitated the same way. Such a picture must be completed to a
    square, with its own background, BEFORE it reaches the node."""
    found: set[str] = set()

    def up(ref: Any, seen: set[str]) -> None:
        nid = str(ref[0]) if isinstance(ref, (list, tuple)) and ref else None
        if nid is None or nid in seen or not isinstance(g.get(nid), dict):
            return
        seen.add(nid)
        node = g[nid]
        if node.get("class_type") == "LoadImage":
            found.add(nid)
            return
        for k, v in (node.get("inputs") or {}).items():
            if k in ("image", "images") and isinstance(v, (list, tuple)):
                up(v, seen)

    for node in g.values():
        if isinstance(node, dict) and node.get("class_type") == "CLIPVisionEncode" and str((node.get("inputs") or {}).get("crop", "")).lower() == "center":
            up((node.get("inputs") or {}).get("image"), set())
    return found


def squared(path: Path, out_dir: Path) -> Path:
    """The picture cropped to its subject (with a margin) and completed to a square with its own background colour (the median of
    its border). A wide picture whose subject is small (a figure in the middle of a 16:9 canvas) would otherwise reach the model as a
    tiny figure in a big square. A picture that is already nearly square, with a subject that fills it, is returned as it is."""
    from PIL import Image, ImageChops, ImageFilter

    im = Image.open(path)
    w, h = im.size
    rgba = im.convert("RGBA")
    flat = Image.new("RGB", im.size, (255, 255, 255))
    flat.paste(rgba, mask=rgba.split()[3])
    edge = [flat.getpixel((x, y)) for x in range(0, w, max(1, w // 40)) for y in (0, h - 1)] + [
        flat.getpixel((x, y)) for y in range(0, h, max(1, h // 40)) for x in (0, w - 1)
    ]
    bg = tuple(sorted(c[i] for c in edge)[len(edge) // 2] for i in range(3))
    diff = ImageChops.difference(flat, Image.new("RGB", im.size, bg)).convert("L").point(lambda p: 255 if p > 40 else 0)
    box = diff.filter(ImageFilter.MinFilter(5)).getbbox()  # the filter drops specks and noise of the background
    if box:
        m = int(0.06 * max(box[2] - box[0], box[3] - box[1]))
        box = (max(0, box[0] - m), max(0, box[1] - m), min(w, box[2] + m), min(h, box[3] + m))
    else:
        box = (0, 0, w, h)
    cw, ch = box[2] - box[0], box[3] - box[1]
    if box == (0, 0, w, h) and abs(w - h) <= 0.05 * max(w, h):
        return path
    side = max(cw, ch)
    out = Image.new("RGB", (side, side), bg)
    out.paste(flat.crop(box), ((side - cw) // 2, (side - ch) // 2))
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"{path.stem}_carre.png"
    out.save(dest)
    return dest


def _feed(to_input: Any, v: Any, square: bool) -> Any:
    """to_input(v), asking for the squared picture when the callable knows how (a `square` parameter)."""
    import inspect

    if square:
        try:
            if "square" in inspect.signature(to_input).parameters:
                return to_input(v, square=True)
        except (TypeError, ValueError):
            pass
    return to_input(v)


def build_workflow(name: str, values: dict[str, Any], to_input: Any, filled: list[str] | None = None, vary_seeds: bool = True) -> dict:
    """The graph of one of the owner's workflows with the values set, like the Studio's construire() (the file is never changed):
    keys "<node>.<field>"; an attached file given to a LoadImage field is copied into ComfyUI's input folder."""
    w = next((x for x in list_workflows() if x["name"] == name), None)
    if not w:
        raise AdapterError(f"unknown ComfyUI workflow {name!r}; available: {sorted(x['name'] for x in list_workflows())}")
    g = json.loads(Path(w["file"]).read_text(encoding="utf-8-sig"))
    squares = _square_nodes(g)
    for key, v in values.items():
        nid, _, field = key.partition(".")
        node = g.get(nid)
        if not isinstance(node, dict) or not field:
            raise AdapterError(f"workflow {name}: unknown input {key}")
        if node.get("class_type") == "LoadImage" and field == "image" and to_input is not None:
            v = _feed(to_input, v, nid in squares)
        node.setdefault("inputs", {})[field] = v
    # 18/12: a LoadImage nobody set keeps the picture saved in the template ("Sans titre 4.png", an old creation of the owner's):
    # the multi-view 3D workflow drew a character that had nothing to do with the request. Every image input the request
    # did not fill takes the request's own picture (the first one given), so no stale image can reach a model.
    given = [v for k, v in values.items() if g.get(k.partition(".")[0], {}).get("class_type") == "LoadImage" and k.endswith(".image")]
    if given and to_input is not None:
        for nid, node in g.items():
            if isinstance(node, dict) and node.get("class_type") == "LoadImage" and f"{nid}.image" not in values:
                node.setdefault("inputs", {})["image"] = _feed(to_input, given[0], nid in squares)
                if filled is not None:
                    filled.append(f"{nid}.image")
    if vary_seeds:
        _fresh_seeds(g, values)
    return g


def _is_image_field(name: str, key: str) -> bool:
    return any(f["key"] == key and f["node"] == "LoadImage" for w in list_workflows() if w["name"] == name for f in w["fields"])


def _upstream_images(ctx: RunContext) -> list[Any]:
    """The pictures made by the nearest earlier step this one depends on (directly or through other steps)."""
    from ..contracts import Task

    store, seen, todo = ctx.artifacts.store, set(), list(ctx.task.depends_on)
    while todo:
        t = store.get(Task, todo.pop(0))
        if t is None or t.id in seen:
            continue
        seen.add(t.id)
        imgs = _as_list((t.outputs or {}).get("images"))
        if imgs:
            return imgs
        todo += list(t.depends_on)
    return []


def _single_figure(ctx: RunContext, p: Path, workflow_name: str) -> Path:
    """Last guard before ANY 3D generation (26/12, FIG25: a row of four figures went to a one-picture workflow, which modelled the
    four of them in one GLB). A picture with several figures never enters a workflow as it is: unless it is a clean 2x2 four-view
    sheet going to a multi-view workflow, the front figure (the first, on the left) is cut out and goes alone. Never blocks."""
    try:
        from .. import start_image as _si

        if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            return p
        multi = "multi_view" in workflow_name.lower() or "multiview" in workflow_name.lower()
        if multi and not _si.sheet_problems(p):
            return p
        bands = _si.figure_bands(p)
        if len(bands) < 2:
            return p
        out = _si.crop_band(p, min(bands, key=lambda b: b[0]), Path(ctx.workdir) / f"{p.stem}_one_figure.png")
        ctx.log(f"workflow {workflow_name}: the picture shows {len(bands)} figures; the first one goes alone to the 3D")
        return out
    except Exception as e:  # noqa: BLE001 - a picture that cannot be read goes as it is
        ctx.log(f"single figure check skipped ({e!r})")
        return p


def _input_is_sheet(ctx: RunContext) -> bool:
    """True when the picture given to a multi-view step is a clean 2x2 four-view sheet (read from the pixels). An unreadable
    or missing picture counts as a sheet: the planned choice is kept when nothing can be checked."""
    try:
        from .. import start_image as SI

        files = [p for p in (_local_file(ctx, v) for v in _as_list(ctx.inputs.get("image")) + _as_list(ctx.inputs.get("images"))) if p]
        if len(files) != 1:
            return True  # several pictures (front + back...) : deliberate multi-view
        return not SI.sheet_problems(files[0])
    except Exception:  # noqa: BLE001
        return True


def choose_again(ctx: RunContext, name: str) -> tuple[str, str | None]:
    """25/12 (GLB 108): a 3D step planned a day earlier kept the workflow chosen THEN (Hunyuan, shape only, grey, melted hands) while
    the journal now ranks another one first. The step chooses again when it is about to run, with what the factory knows now,
    unless the request names the workflow, a person fixed it, or the step is a deliberate retry (it carries a feedback) or the
    workflow is the only one left (the ones already tried in this ticket are excluded). Returns (workflow, its image field) or
    (name, None) when nothing changes."""
    p = ctx.params
    if p.get("workflow_locked") or p.get("feedback") or p.get("remake") or p.get("prerequisite"):
        return name, None
    # 25/12 : un workflow MULTI-VUES (planche turnaround ou face+dos) est un choix delibere de la ligne model-3d : il ne se
    # remplace pas par le "meilleur" workflow mono-image du journal (3d_pixal3d_multi_views -> trellis2 image_to_model).
    # 26/12 (FIG22 « Umbrella Girl », GLB 135, coupe en deux) : un plan date du matin gardait 3d_pixal3d_multi_views alors que son
    # entree etait UNE image de face (pas une planche) : le workflow la decoupe en 4 quarts, chaque « vue » n'est qu'un morceau.
    # Le choix multi-vues n'est garde que si l'image donnee est reellement une planche 2x2 propre ; sinon il est re-decide.
    multi_view = "multi_view" in name.lower() or "multiview" in name.lower()
    if multi_view and _input_is_sheet(ctx):
        return name, None
    try:
        from .. import modeler, skills
        from ..contracts import Task, Ticket
        from ..lines import first_load_image, named_workflow, norm

        store = ctx.artifacts.store
        ticket = store.get(Ticket, ctx.task.ticket_id)
        text = (ticket.goal or ticket.title) if ticket else ""
        wfs = [w for w in list_workflows() if first_load_image(w)]
        if not text or named_workflow(norm(text), wfs):
            return name, None
        tried = {t.params.get("workflow") for t in store.find(Task, ticket_id=ctx.task.ticket_id)
                 if t.capability == "media.workflow" and t.id != ctx.task.id} - {None}
        rows = modeler.history(skills.journal(ctx.settings.home))
        # only a workflow that takes ONE picture and that the journal has already judged: a new one (the multi-views one, 25/12)
        # is tried by the night exploration, not by a production step that was planned with another
        judged = {r.get("workflow") for r in rows}
        wfs = [w for w in wfs if (w["name"] == name and not multi_view) or (w["name"] in judged and sum(1 for f in w.get("fields") or [] if f.get("node") == "LoadImage") == 1
              and not (w.get("profile") or {}).get("needs_several_views"))]
        pick = modeler.best(wfs, text, True, rows, exclude=tried)
        if not pick or pick["workflow"]["name"] == name:
            return name, None
        w = pick["workflow"]
        ctx.log(f"workflow {name} planned earlier; the journal now ranks {w['name']} first ({pick['why'][:120]}): used instead")
        return w["name"], first_load_image(w)
    except Exception:  # noqa: BLE001 - a choice that cannot be recomputed keeps the planned workflow
        return name, None


def workflow(ctx: RunContext) -> Result:
    name = ctx.params.get("workflow") or ctx.inputs.get("workflow")
    values = dict(ctx.params.get("values") or ctx.inputs.get("values") or {})
    image_field = ctx.params.get("image_field")
    if name in {w["name"] for w in list_workflows()}:
        again, again_field = choose_again(ctx, name)
        if again != name:
            name, values, image_field = again, {}, again_field
    if name not in {w["name"] for w in list_workflows()}:
        raise AdapterError(f"unknown ComfyUI workflow {name!r}; available: {sorted(x['name'] for x in list_workflows())}")
    cf, prog = _start(ctx, "workflow", 1)
    ids: list[str] = []
    sent: dict[str, Any] = {}
    try:

        # 26/12: a geometry-only generator (Hunyuan3D) reads a grey background as a board behind the subject and returns an uncoloured
        # file the judge refuses: it gets the picture matted on white (wf.bridge), and its result is coloured from that same picture
        geometry_only = False
        prepared: list[Path] = []
        try:
            from ..wf import bridge as _bridge

            wf_file = next(w["file"] for w in list_workflows() if w["name"] == name)
            geometry_only = _bridge.geometry_only(json.loads(Path(wf_file).read_text(encoding="utf-8-sig")))
        except Exception:  # noqa: BLE001 - the native preparation is an improvement, never a requirement
            geometry_only = False

        def to_input(v: Any, square: bool = False) -> Any:
            p = _local_file(ctx, v)
            if p:
                p = _single_figure(ctx, Path(p), name)
            if p and geometry_only:
                try:
                    p = _bridge.prepare_for_generator(Path(p), Path(ctx.workdir) / "prepared")
                    prepared.append(p)
                except Exception as e:  # noqa: BLE001
                    ctx.log(f"picture preparation skipped ({e})")
            elif p and square:
                p = squared(Path(p), Path(ctx.workdir) / "carres")
            return cf.to_input(p, f"{ctx.task.ticket_id}_{p.name}") if p else v

        up = _as_list(ctx.inputs.get("image"))
        # 18/12 (ticket): the same « {from: gen_images} » written by a planner as the INPUT image of the step is not a
        # file either (ComfyUI refused it three times): the picture is the one an earlier step of this ticket made
        holders = [x for x in up if isinstance(x, str) and re.fullmatch(r"\{[^}]*\}", x.strip())]
        if holders:
            up = [x for x in up if x not in holders] or _upstream_images(ctx)
            if not up:
                raise AdapterError(f"workflow {name}: the picture {holders[0]!r} given as input does not exist (no earlier step of this ticket made one)")
        for k, v in list(values.items()):
            # 18/12: « {from: gen_cartoon_image} » written by a planner as the value of an image field is not a file: the picture
            # is the one an earlier step of this ticket made (looked for through the steps this one depends on)
            if isinstance(v, str) and re.fullmatch(r"\{[^}]*\}", v.strip()) and _is_image_field(name, k):
                del values[k]
                up = up or _upstream_images(ctx)
                if not up:
                    raise AdapterError(f"workflow {name}: the picture {v!r} given to {k} does not exist (no earlier step of this ticket made one)")
        for k in [k for k, v in values.items() if isinstance(v, (int, float, bool)) and _is_image_field(name, k)]:
            del values[k]  # a number in an image field (a seed put there by mistake) cannot be a file: the upstream image is used
        field_ = image_field or next(
            (f["key"] for f in next(w for w in list_workflows() if w["name"] == name)["fields"] if f["node"] == "LoadImage"), None
        )
        if up and field_ and field_ not in values:  # an image made by an earlier step (3D line) goes into the workflow's image
            values[field_] = up[0]
        # 25/12 : workflow multi-vues : les autres images d'entree (ex. "back") remplissent les champs LoadImage restants
        extra = []
        for k, v in (ctx.inputs or {}).items():
            if k != "image":
                extra.extend(x for x in _as_list(v) if isinstance(x, str) and (x.startswith("art_") or os.path.isabs(x)))
        if extra:
            for f in next(w for w in list_workflows() if w["name"] == name)["fields"]:
                if f["node"] == "LoadImage" and f["key"] not in values and f["key"] != field_:
                    if not extra:
                        break
                    values[f["key"]] = extra.pop(0)
        filled: list[str] = []
        g = build_workflow(name, values, to_input, filled)
        sent = {k: g[k.partition(".")[0]]["inputs"][k.partition(".")[2]] for k in [*values, *filled]}
        g = _assemble(ctx, name, g)
        if filled:
            ctx.log(f"workflow {name}: image inputs {filled} took the request's picture (the template's own images are never used)")
        prog.step(f"workflow {name}", 0)
        t0 = time.monotonic()
        files = cf.outputs(cf.run(g, _left(ctx), prog.tick))
        seen: set[str] = set()
        for f in files:
            if not f.exists():
                continue
            fn = f.name if f.name not in seen else f"{len(seen)}_{f.name}"
            # 25/12 (AVENT: « Livrer : figurine.glb » and the file was ComfyUI_00092.glb): the model is saved under the name the
            # request gave it (save_as), once, for the first file of the same format
            want = str(ctx.params.get("save_as") or "")
            if want.lower().endswith((".glb", ".gltf")) and f.suffix.lower() == Path(want).suffix.lower() and not any(
                    x.startswith("result/" + Path(want).name) for x in seen):
                fn = Path(want).name
            seen.add(fn)
            grey = None
            if geometry_only and prepared and f.suffix.lower() == ".glb":
                try:
                    coloured, rep = _bridge.colour_the_result(f, prepared[0], Path(ctx.workdir) / "coloured", prepared[1] if len(prepared) > 1 else None)
                    ctx.log(f"{fn}: inspection {_bridge.report_json(rep)[:400]}")
                    ctx.save_text(f"result/{Path(fn).stem}_inspection.json", _bridge.report_json(rep))
                    if coloured != f:
                        grey, f = f, coloured  # the coloured model is THE result (first), the grey geometry is kept beside it
                        ctx.log(f"{fn}: geometry only -> the picture was projected on it (colour + UV)")
                except Exception as e:  # noqa: BLE001
                    ctx.log(f"{fn}: colouring skipped ({e})")
            ids.append(ctx.save_file(f"result/{fn}", f, kind="file").id)
            if grey is not None:
                ctx.save_file(f"result/{Path(fn).stem}_shape.glb", grey, kind="file")
        prog.shot_done(time.monotonic() - t0, sorted(seen))
    finally:
        C.clear_busy(ctx.task.ticket_id)
    if not ids:
        raise AdapterError(f"workflow {name} produced no file")
    prog.data["fait"] = 1
    prog.finish(f"terminé : {len(ids)} fichier(s)")
    return Result(outputs={"files": ids, "workflow": name, "values": sent}, log=f"workflow {name}: {len(ids)} file(s) from ComfyUI")


def check(manifest: Any, settings: Any) -> tuple[bool, str]:
    if not C.Comfy().alive() and not os.path.isfile(os.path.join(C.COMFY_DIR, "main.py")):
        return False, f"ComfyUI does not answer on {C.COMFY_URL} and is not installed in {C.COMFY_DIR}"
    return True, "ComfyUI"
