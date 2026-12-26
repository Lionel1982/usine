"""The review at the end of a production (16/12, owner): a judge names experts, each gives an opinion, the judge decides.

Three kinds of remark:
  block    must be argued; the judge checks the argument; if it holds, the step is made again (at most MAX_REDOS times)
  improve  a next version (started by itself only from a first version, so versions cannot chain for ever)
  suggest  for information

The owner has the last word: contest an opinion (the expert looks again, the judge decides), ignore an expert, or have it
made again whatever the experts say.

It is an ordinary part of the task graph (capabilities review.panel, review.expert, review.verdict), so any other component
can provide one of them.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from datetime import UTC
from pathlib import Path
from typing import Any

from . import followup, grading, improvements, lines, modeler, skills
from .adapters.base import AdapterError, Result, RunContext, TransientError
from .builtins.llm import ask_json
from .contracts import TASK_FINAL, Artifact, Request, Run, Task, TaskStatus, Ticket, TicketStatus, new_id

PANEL, EXPERT, VERDICT = "review.panel", "review.expert", "review.verdict"
PROGRAM = ("software.generate", "software.change")
KINDS = ("block", "improve", "suggest")
MAX_REDOS = 6  # per ticket (18/12: was 2, the factory gave up after 3 workflows): then the remaining blockers are shown as reservations
MAX_CONTESTS = 2  # times the owner can send one expert's opinion back
MAX_EXPERTS = 4
USER_KEY = "review.user"  # expert task id -> {"ignored": bool}
FINAL_REVIEW_KEY = "review.final_once"  # ticket id: exactly one verdict, no automatic correction loop (recovery)
VISION_MODEL = "qwen3-vl:8b"
FILE_CHARS, ALL_CHARS = 12000, 40000  # raised 21/12 after the an earlier production loop: 4k cut game.js mid-function
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
MAX_PICTURES = 4  # pictures attached to a review call (the vision model reads them all)
SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)|class\s+([A-Za-z_$][\w$]*)|def\s+([A-Za-z_]\w*)\s*\(|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>)",
    re.M,
)


def _file_symbols(text: str) -> list[str]:
    """Light structural outline (names are evidence; the body stays in the file)."""
    out: list[str] = []
    for m in SYMBOL_RE.finditer(text):
        name = next((g for g in m.groups() if g), "")
        if not name:
            continue
        line = text.count("\n", 0, m.start()) + 1
        head = text[m.start() : text.find("\n", m.start()) if "\n" in text[m.start() :] else len(text)].strip()
        out.append(f"L{line} {name} ({head[:110]})")
        if len(out) >= 40:
            break
    return out


def _file_excerpt(text: str, budget: int) -> tuple[str, bool]:
    """Return the excerpt and whether it is the WHOLE file. Over budget: beginning + targeted tail, visibly marked."""
    if len(text) <= budget:
        return text, True
    marker = (
        f"\n\n...[INSPECTION PARTIELLE DE L'INSPECTEUR : extrait de {budget} caractères sur {len(text)} "
        f"({len(text.splitlines())} lignes dans le fichier réel). Ce n'est PAS une preuve que le fichier source est tronqué. "
        "Ne conclus jamais à une troncature sur cet extrait : demande une inspection complémentaire ciblée.]...\n\n"
    )
    room = max(0, budget - len(marker))
    head_n = int(room * 0.67)
    tail_n = room - head_n
    body = text[:head_n] + marker + (text[-tail_n:] if tail_n else "")
    return body, False


def quality_decision(inspection: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Make the domain-neutral decision consumed by a production graph.

    Inspectors provide evidence, an optional ``accepted`` flag, defects and
    measures.  No universal score is invented: the inspector owns the domain
    criteria, while this function handles the common state machine and guards
    against accepting an inspection with no usable proof.
    """
    previous = previous or {}
    evidence = inspection.get("evidence") or inspection.get("proof") or []
    defects = inspection.get("defects") or inspection.get("problems") or []
    if not isinstance(evidence, list):
        evidence = [evidence]
    if not isinstance(defects, list):
        defects = [defects]
    usable = bool(evidence) or bool(inspection.get("measures")) or bool(inspection.get("checks"))
    if not usable:
        return {"decision": "insufficient_evidence", "defects": defects, "reason": "inspection has no exploitable evidence"}
    regressions = inspection.get("regressions") or []
    if regressions:
        return {"decision": "correct", "defects": defects + [{"kind": "regression", "detail": x} for x in regressions], "reason": "regression detected"}
    if defects:
        old = previous.get("defects") or []
        same = [str(x) for x in defects] == [str(x) for x in old]
        return {"decision": "correct", "defects": defects, "no_progress": same, "reason": "defects remain"}
    if inspection.get("accepted") is True:
        return {"decision": "accepted", "defects": [], "reason": "criteria satisfied with evidence"}
    if inspection.get("acceptable") is True:
        return {"decision": "accepted_with_reservations", "defects": [], "reason": "acceptable under stated reservations"}
    return {"decision": "insufficient_evidence", "defects": [], "reason": "inspection did not establish acceptance"}
# 20/12 (interactive, 7+ repeats): a blocker about the LOOK of the production, not its logic.
_VISUAL_WORDS = re.compile(
    r"\b(image|picture|sprite|asset|artwork|visual|graphic|art.?direction|style.?guide|look|"
    r"visuel|graphisme|dessin|illustration|direction.?artistique|incoh[ée]rente?s?|ne correspond(?:ent)? pas|"
    r"d[ée]calage|coh[ée]rence graphique|style graphique)\b",
    re.I,
)

PANEL_SCHEMA = {
    "type": "object",
    "required": ["experts"],
    "properties": {
        "experts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "focus"],
                "properties": {"name": {"type": "string"}, "focus": {"type": "string"}},
            },
        }
    },
}
SCORE_RULES = (
    "Give `score`, your own percentage (0-100) of how well the production succeeds on what you look at. Calibrate it strictly: "
    "no remark is NOT 100. 100 means nothing at all to reproach on every close-up; a result that merely looks clean at normal distance "
    "is 90-95. For a 3D figure judge SEPARATELY the SHAPE and the PAINT: `geometry_score` from the CLAY close-ups (holes, torn or "
    "shard-like hair, fused or missing parts, wrong counts, rough surfaces), `paint_score` from the TEXTURE close-ups (smeared or dirty "
    "make-up around the mouth or eyes, stains or spots on the clothes, wrong or muddy colours); your `score` cannot be above the lower of the two. "
    "List in `seen` at least three concrete things you actually observed on the close-ups (face, clothes, profile, hands, feet). "
    "Below 70 = clearly failed. Reference judged by the owner (FIG25 refined, a very good realisation): about 97-98 on the shape, "
    "with torn hair edges and a few geometry defects, while the paint was poor (dirty make-up around the mouth, stains on the t-shirt) : "
    "so never above 97 overall, the paint being the weakest point."
)
OPINION_SCHEMA = {
    "type": "object",
    "required": ["summary", "items"],
    "properties": {
        "summary": {"type": "string"},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "geometry_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "paint_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "seen": {"type": "array", "items": {"type": "string"}},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["kind", "text"],
                "properties": {"kind": {"type": "string", "enum": list(KINDS)}, "text": {"type": "string"}, "argument": {"type": "string"}},
            },
        },
    },
}
VERDICT_SCHEMA = {
    "type": "object",
    "required": ["decisions"],
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["number", "upheld", "reason"],
                "properties": {"number": {"type": "integer"}, "upheld": {"type": "boolean"}, "reason": {"type": "string"}},
            },
        }
    },
}
ARBITRATION_SCHEMA = {
    "type": "object",
    "required": ["decisions"],
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "accepted", "reason"],
                "properties": {
                    "id": {"type": "string"}, "accepted": {"type": "boolean"}, "reason": {"type": "string"},
                    "criticality": {"type": "string", "enum": ["bloquante", "haute", "normale", "faible"]},
                },
            },
        }
    },
}


# ------------------------------------------------------------------ what was produced


def _latest(store: Any, ticket_id: str) -> dict[str, Artifact]:
    out: dict[str, Artifact] = {}
    for a in store.find(Artifact, ticket_id=ticket_id):
        if a.metadata.get("deleted") or a.name.startswith("inputs/") or a.name == "delivery.zip":
            continue
        if a.name not in out or a.version > out[a.name].version:
            out[a.name] = a
    return dict(sorted(out.items()))


def _current(store: Any, ticket_id: str) -> dict[str, Artifact]:
    """What the judge must look at. 18/12 (the owner, vague 4): the experts were given every file of the ticket (the old models
    delivered with the request, those of the workflows tried before, the first three pictures by name), so they judged the wrong
    artifact. When a 3D workflow made the production, it is that workflow's files (by id, names repeat between steps) and the
    picture it was made from, the nearest one upstream. Anything else keeps the whole delivery."""
    files = _latest(store, ticket_id)
    tasks = store.find(Task, ticket_id=ticket_id)
    made = [t for t in tasks if t.capability in MODEL_MAKERS and (t.outputs or {}).get("files")]
    if not made or any(t.capability in PROGRAM for t in tasks):
        return files
    last = made[-1]
    mine = {a.name: a for i in last.outputs["files"] if (a := store.get(Artifact, i))}
    if not mine:
        return files
    by_id = {t.id: t for t in tasks}
    seen, queue, source = set(), list(last.depends_on), None
    while queue and source is None:
        t = by_id.get(queue.pop(0))
        if t is None or t.id in seen:
            continue
        seen.add(t.id)
        source = next((a for i in (t.outputs or {}).get("images") or [] if (a := store.get(Artifact, i))), None)
        queue.extend(t.depends_on)
    if source is None:  # the picture given to the step (a request attachment) when no step made one
        given = (last.inputs or {}).get("image") or next((v for v in (last.params.get("values") or {}).values() if isinstance(v, str) and v.startswith("art_")), None)
        source = store.get(Artifact, given) if isinstance(given, str) else None
    if source is not None and source.name.lower().endswith(IMAGE_EXT):
        mine = {f"source/{source.name}": source, **mine}
    return mine


def _video_inspection(store: Any, ticket_id: str) -> list[str]:
    """What the inspectors of the video maker refused and could not repair, for the experts and the judge to check."""
    videos = [t for t in store.find(Task, ticket_id=ticket_id) if t.capability == "media.video" and t.status == TaskStatus.SUCCEEDED]
    out = videos[-1].outputs or {} if videos else {}
    said = [f"- plan {r.get('shot')} refusé ({r.get('score')}/10) : {'; '.join(r.get('issues') or []) or 'sans détail'}" for r in out.get("refused") or []]
    final = out.get("continuity") or {}
    if final.get("checked") and not final.get("ok", True):
        said.append(f"- continuité de la vidéo assemblée refusée : {'; '.join(final.get('issues') or []) or 'sans détail'}")
    return ["CONTRÔLE VISUEL PENDANT LA FABRICATION DE LA VIDÉO (à vérifier sur les images jointes) :", *said] if said else []


ORIGINAL_PHOTO_NOTE = (
    "PHOTO D'ORIGINE du propriétaire (première image jointe) : le sujet, la tenue, les couleurs et les accessoires du modèle doivent "
    "lui correspondre ; l'image redessinée result/image_* est un intermédiaire à juger contre cette photo, pas une référence."
)


def _request_photos(store: Any, ticket_id: str) -> list[Artifact]:
    """The pictures attached to the owner's request (at most 2): the real reference of a production made from a photo."""
    ticket = store.get(Ticket, ticket_id)
    req = store.get(Request, ticket.request_id) if ticket and ticket.request_id else None
    out: list[Artifact] = []
    for i in (req.attachments if req else []) or []:
        a = store.get(Artifact, i)
        if a is not None and str(a.mime or "").startswith("image/"):
            out.append(a)
    return out[:2]


def _inspection(ctx: RunContext) -> tuple[str, list[str], dict[str, Any]]:
    """Build the expert's evidence: real inventory + structural outline + bounded excerpts.

    The inventory is measured on the WHOLE file before any excerpt budget is applied. A partial excerpt is
    explicitly labelled and the expert is forbidden to diagnose source truncation from it.
    """
    # 24/12: the control run before packaging (params.wide) looks at EVERY file of the delivery, not only the last maker's files:
    # a file nobody examined can never be validated, so it must be examined, or the package would refuse it for ever.
    files = _latest(ctx.artifacts.store, ctx.task.ticket_id) if (getattr(ctx.task, "params", None) or {}).get("wide") else _current(ctx.artifacts.store, ctx.task.ticket_id)
    left, parts, pictures, inventory = ALL_CHARS, [], [], []
    picture_notes: list[str] = []

    def note_picture(what: str) -> None:
        picture_notes.append(f"IMAGE {len(pictures)} = {what}")

    photos = _request_photos(ctx.artifacts.store, ctx.task.ticket_id)
    for a in photos:
        pictures.append(base64.b64encode(ctx.artifacts.path(a).read_bytes()).decode())
        note_picture(f"PHOTO D'ORIGINE jointe par le propriétaire ({a.name}) : référence d'identité, pas un livrable")
    cap = MAX_PICTURES + len(pictures)  # the owner's photo comes first and never uses up the room of the production's pictures
    # Skip obsolete copies: discovered/project/* duplicates app/* after packaging; evidence files are not source.
    for n in list(files):
        if n.startswith("discovered/project/") and "app/" + n[len("discovered/project/"):] in files:
            files.pop(n, None)
        elif n.startswith("preuves/") and "app/" + n in files:
            files.pop(n, None)
        elif n.startswith(("preuves/", "attempts/")):
            files.pop(n, None)
    # code first so a README can never consume the code's reading budget
    code_ext = (".js", ".mjs", ".cjs", ".ts", ".py", ".html", ".css")

    def _priority(item: tuple[str, Artifact]) -> tuple[int, str]:
        n = item[0].lower()
        if n.startswith("app/") and n.endswith(code_ext) and "/vendor/" not in n and "test" not in n:
            return (0, n)
        if n.endswith(code_ext) and "/vendor/" not in n and "test" not in n:
            return (1, n)
        if n.startswith("app/") and "/preuves/" not in n:
            return (2, n)
        return (3, n)

    _t = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    figure = bool(modeler.HUMANOID.search(((_t.goal or _t.spec or _t.title) if _t else "") or ""))
    closeup_sheets = 0  # close-up sheets (texture, clay) that really reached the experts
    examined: list[str] = []  # the files whose content really reached the experts (text, picture, 3D facts, media)
    for name, a in sorted(files.items(), key=_priority):
        if name.lower().endswith(IMAGE_EXT):
            if len(pictures) < cap:
                examined.append(name)
                pictures.append(base64.b64encode(ctx.artifacts.path(a).read_bytes()).decode())
                note_picture(f"fichier image {name} : livrable ou artefact du ticket")
            continue
        if name.lower().endswith((".glb", ".gltf")):
            examined.append(name)
            parts.append(modeler.facts_text(name, modeler.glb_facts(ctx.artifacts.path(a))))
            shot = _render(ctx, a)
            if shot and len(pictures) < cap:
                pictures.append(base64.b64encode(shot.read_bytes()).decode())
                note_picture(f"PREUVE D'INSPECTION : planche de rendus multi-angles de {name}, générée par le contrôle, PAS un livrable")
            if figure:
                near = _closeups(ctx, a)
                if near:
                    cap += 1  # the close-up sheet never uses up the room of the other pictures
                    pictures.append(base64.b64encode(near.read_bytes()).decode())
                    note_picture(f"PREUVE D'INSPECTION : gros plans de contrôle de {name} AVEC la texture (peinture), PAS un livrable")
                    parts.append(f"=== {name}: {LIMB_COUNT} ===")
                    closeup_sheets += 1
                clay = _closeups(ctx, a, clay=True)
                if clay:  # 26/12: la forme seule, en argile : les défauts de géométrie ne se cachent plus derrière la peinture
                    cap += 1
                    pictures.append(base64.b64encode(clay.read_bytes()).decode())
                    note_picture(f"PREUVE D'INSPECTION : gros plans de contrôle de {name} en ARGILE (gris uni, sans texture) : la FORME seule, PAS un livrable")
                    closeup_sheets += 1
            continue
        if "verify_browser" in name.lower():
            continue
        if "/vendor/" in name.lower() or name.lower().startswith("vendor/"):
            # embedded third-party library: listed by measure, never diagnosed as our source
            inventory.append({"name": name, "chars": a.size_bytes, "lines": 0, "symbols": [], "read": 0,
                              "complete": True, "third_party": True})
            continue
        if a.mime.startswith(("video/", "audio/")):
            frames = _video_frames(ctx, a) if a.mime.startswith("video/") else []
            for f in frames:
                if len(pictures) < cap:
                    pictures.append(base64.b64encode(f.read_bytes()).decode())
                    note_picture(f"image extraite pour le contrôle de la vidéo {name}, PAS un livrable distinct")
            examined.append(name)
            inventory.append({"name": name, "chars": a.size_bytes, "lines": 0, "symbols": [], "read": 0, "complete": True, "media": a.mime,
                              "frames": len(frames)})
            continue
        if "test" in name:
            continue
        try:
            full = ctx.artifacts.path(a).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        examined.append(name)
        info = {"name": name, "chars": len(full), "lines": len(full.splitlines()), "symbols": _file_symbols(full), "read": 0, "complete": False}
        if left > 0:
            body, complete = _file_excerpt(full, min(FILE_CHARS, left))
            info["read"], info["complete"] = len(body), complete
            parts.append(f"=== {name} — {len(full)} caractères, {len(full.splitlines())} lignes — " + ("FICHIER COMPLET" if complete else "INSPECTION PARTIELLE") + f" ===\n{body}")
            left -= len(body)
        inventory.append(info)
    lines_ = [ORIGINAL_PHOTO_NOTE] if photos else []
    lines_.append("INVENTAIRE RÉEL DES FICHIERS (mesuré avant tout extrait) :")
    for i in inventory:
        if i.get("media"):
            seen = f" ; {i['frames']} image(s) extraite(s) de la vidéo sont jointes : regarde-les" if i.get("frames") else ""
            lines_.append(f"- {i['name']}: fichier {i['media']} de {i['chars']} octets, présent (média binaire, non lisible en texte){seen}")
            continue
        state = "complet" if i["complete"] else (f"PARTIEL {i['read']}/{i['chars']}" if i["read"] else "non lu (budget)")
        syms = "; ".join(i["symbols"][:15]) or "aucun symbole nommé détecté"
        lines_.append(f"- {i['name']}: {i['chars']} chars, {i['lines']} lignes, lu={state} ; symboles: {syms}")
    partials = [i["name"] for i in inventory if not i["complete"]]
    limits = (
        f"LIMITES D'INSPECTION : extrait max {FILE_CHARS} chars/fichier, {ALL_CHARS} chars au total. "
        + (f"Fichiers partiellement lus : {', '.join(partials)}. " if partials else "Tous les fichiers texte sont lus COMPLETS. ")
        + "Un extrait partiel n'est PAS une troncature du source : ne déclare jamais « code tronqué » sur cette seule base. "
        "Si tu penses qu'une partie non lue est nécessaire, demande une « inspection complémentaire ciblée » (fichier + symboles). "
        "Quand ce n'est pas marqué FICHIER COMPLET, le verdict ne peut pas retenir une accusation de troncature sans vérification."
    )
    lines_ += _video_inspection(ctx.artifacts.store, ctx.task.ticket_id)
    ticket = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
    asked = (ticket.goal or ticket.spec or ticket.title) if ticket else ""
    legend = "\n".join(picture_notes) if picture_notes else "(aucune image jointe)"
    text = (f"WHAT WAS ASKED:\n{asked[:2500]}\n\n{limits}\n\n{legend}\n\n" + JUDGE_SCOPE_RULE + "\n\n"
            + "\n".join(lines_) + "\n\n=== EXTRAITS ===\n\n" + "\n\n".join(parts))
    return text, pictures, {"partial_files": partials, "inventory": inventory, "examined": examined, "candidates": sorted(files),
                            "limits": {"file_chars": FILE_CHARS, "all_chars": ALL_CHARS},
                            "figure": figure, "closeup_sheets": closeup_sheets}


def production(ctx: RunContext) -> tuple[str, list[str]]:
    """What an expert reads (inventory, excerpts) and the pictures it can look at (base64)."""
    text, pictures, _ = _inspection(ctx)
    return text, pictures


_TRUNCATION_CLAIM = re.compile(r"tronqu|tronc[ée]?|coup[ée]s?(?:\s+(?:le\s+)?(?:code|fichier|fonction|source))?|(?:code|source|fichier)[^.\n]{0,35}(?:incomplet|coup[ée]|partial)", re.I)


def _truncation_claim(item: dict[str, Any]) -> bool:
    return bool(_TRUNCATION_CLAIM.search(f"{item.get('text', '')} {item.get('argument', '')}"))


VIDEO_FRAMES = 2


def _video_frames(ctx: RunContext, a: Artifact, count: int = VIDEO_FRAMES) -> list[Any]:
    """Still pictures taken inside a video artifact (once per artifact), so the reviewers LOOK at the result instead of reading
    "binary media, not readable as text". 23/12 (B02A01): a video of a jellyfish with human legs was approved by four reviewers
    who had only the file names. Never fatal: no ffmpeg or no frame means no picture, as before."""
    import subprocess
    import tempfile
    from pathlib import Path

    from .builtins import video as _video

    ff = _video.ffmpeg_path()
    if not ff:
        return []
    src = ctx.artifacts.path(a)
    seconds = _video._probe_seconds(ff, src) or 0.0
    out: list[Any] = []
    for i in range(count):
        at = seconds * (i + 1) / (count + 1) if seconds else 0.0
        png = Path(tempfile.gettempdir()) / f"usine_image_{a.id}_{i}.png"
        if not png.is_file():
            try:
                subprocess.run([ff, "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=768:-2", str(png)],
                               capture_output=True, timeout=120)
            except Exception:  # noqa: BLE001
                continue
        if png.is_file() and png.stat().st_size > 0:
            out.append(png)
    return out


def _render(ctx: RunContext, a: Artifact) -> Any:
    """The 3D model seen from four angles (rendered once per artifact, with the studio's Blender script)."""
    import tempfile
    from pathlib import Path

    out = Path(tempfile.gettempdir()) / f"usine_apercu_{a.id}.png"
    if out.is_file():
        return out
    return modeler.preview(ctx.artifacts.path(a), out)


def _closeups(ctx: RunContext, a: Artifact, clay: bool = False) -> Any:
    """Close-ups of the figure (legs and feet, torso and arms, head), rendered once per artifact. clay: the same in plain grey."""
    import tempfile
    from pathlib import Path

    out = Path(tempfile.gettempdir()) / f"usine_gros_plans_{'argile_' if clay else ''}{a.id}.png"
    if out.is_file():
        return out
    return modeler.closeups(ctx.artifacts.path(a), out, clay=clay)


LIMB_COUNT = (
    "LIMB COUNT (a figure, character or creature): a close-up sheet is attached (rows: lower body from 5 angles, torso and arms from "
    "4, head from 3, then the head seen from BELOW (row chin, 3 pictures); the label of each picture is written on it). Before any other remark, write for EACH picture how many legs, "
    "feet or shoes, arms, hands and heads you count. The count must be the same from every angle and match the anatomy of the "
    "subject (a biped has two legs, two feet, two arms, two hands, one head). A third leg or shoe, a missing foot or hand, two "
    "heads, a limb that appears only from the side: all are blocks, whatever the front view shows. Never say 'feet present' "
    "without the number counted on the side and back close-ups. A figure CUT IN HALF or in quarters (one side or the legs missing, a flat wall where the body stops, a slab or a column instead of a person, on the side and back close-ups) is a block (cut model), whatever the front view shows. FACE TEXTURE on the head close-ups: a face whose texture is smeared, striped or blocky (eyes, mouth or nose melted, tiles or stretched pixels visible) is a block (smeared texture), even if the shape is right. ON THE CHIN ROW look under the chin and the neck: skin there must be skin-coloured. A dark patch of hair colour (or any dark smear) "
    "under the chin or on the throat, where the texture was never seen and was filled with the hair, is a block (dark chin). THEN judge the size of the feet on the side close-ups: shoes or boots "
    "that end as stubs, pegs or straight columns with no toe, clearly shorter than about one eighth of the figure's height or much "
    "smaller than the feet of the reference picture, are a block (feet too small): a figurine on such feet looks unfinished and "
    "tips over (GLB 114, 26/12: feet about a third too short, nobody had said it)."
)


def _with_anatomy(ctx: RunContext, experts: list[dict[str, str]]) -> list[dict[str, str]]:
    """A figure (person, character, creature) in 3D always gets an anatomy expert whose only job is counting limbs on close-ups
    (24/12, FIG01 v2: three shoes went out because nobody counted). The judge's own panel may forget it, so it is added here."""
    store = ctx.artifacts.store
    ticket = store.get(Ticket, ctx.task.ticket_id)
    asked = ((ticket.goal or ticket.spec or ticket.title) if ticket else "") or ""
    has_model = any(n.lower().endswith((".glb", ".gltf")) for n in _latest(store, ctx.task.ticket_id))
    if not (has_model and modeler.HUMANOID.search(asked)) or any("anatom" in e["name"].lower() for e in experts):
        return experts
    expert_ = {"name": "Expert anatomie", "focus": "count legs, feet, arms, hands and heads on every close-up (side and back too) and "
               "compare with the anatomy of the subject asked: any extra or missing limb is a block; feet that are stubs or columns, much "
               "smaller than the reference picture's, are a block too"}
    return [*experts[: MAX_EXPERTS - 1], expert_]


def usual_experts(files: list[str], asked: str) -> list[dict[str, str]]:
    """The panel when the judge's model cannot name one."""
    names = " ".join(files).lower()
    experts = []
    if ".html" in names or ".css" in names:
        experts += [
            {"name": "Expert UI", "focus": "usability: can a person understand and use the screen"},
            {"name": "Expert graphiste", "focus": "look: pictures, colours, layout"},
        ]
    elif any(n.lower().endswith(IMAGE_EXT) for n in files):
        experts.append({"name": "Expert graphiste", "focus": "look: does the picture show what was asked, without defects"})
    if any(n.lower().endswith((".glb", ".gltf")) for n in files):
        experts.append({"name": "Expert modeleur 3D", "focus": "is the 3D model coloured, UV-mapped and textured, clean and usable for what was asked"})
    if re.search(r"\b(jeu|game)", asked.lower()):
        experts.append({"name": "Game designer", "focus": "rules, balance, is it fun to play"})
    if any(n.endswith((".js", ".py")) for n in files):
        experts.append({"name": "Testeur", "focus": "does it do what was asked, including unusual cases"})
    return experts[:MAX_EXPERTS] or [{"name": "Relecteur", "focus": "does the result answer the request"}]


# ------------------------------------------------------------------ the three steps


def _task(ticket_id: str, title: str, capability: str, depends_on: list[str], **params: Any) -> dict[str, Any]:
    return {"id": new_id("tsk"), "title": title[:90], "capability": capability, "depends_on": depends_on, "params": params, "max_attempts": 2}


def _opinion_steps(
    ticket_id: str, after: list[str], experts: list[dict[str, str]], round_: int,
    home: Any = None, **extra: Any,
) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for expert in experts:
        params: dict[str, Any] = {"expert": expert, "round": round_, **extra}
        if home:
            try:
                from . import agent_roster

                profile = agent_roster.ensure_expert(home, expert.get("name", ""), expert.get("focus", ""))
                agent_id = str((profile or {}).get("agent_id") or "").strip()
                if agent_id:
                    params["agent_id"] = agent_id
            except Exception:
                logging.getLogger("usine.agent_roster").warning(
                    "fiche d'expert indisponible pour %r ; la production continue", expert.get("name", ""), exc_info=True)
        steps.append(_task(ticket_id, expert["name"], EXPERT, list(after), **params))
    ids = [s["id"] for s in steps]
    return [*steps, _task(ticket_id, "Verdict du juge", VERDICT, ids, opinions=ids, round=round_, **extra)]


def panel(ctx: RunContext) -> Result:
    """review.panel: the judge names the experts this production needs."""
    round_ = int(ctx.params.get("round", 1) or 1)
    experts = ctx.params.get("experts")
    try:  # a README named in the request and written by no step is stated from facts, before anyone judges (readme.py)
        from . import readme as _readme

        if getattr(ctx, "artifacts", None) is not None:
            _readme.ensure(ctx.artifacts, ctx.task.ticket_id)
    except Exception as e:  # never blocks the review: the missing file stays a defect
        ctx.log(f"readme not written: {e}")
    if not experts:
        text, _ = production(ctx)
        try:
            ans = ask_json(
                ctx,
                "planner",
                f"{text[:6000]}\n\nYou are the judge of a review. Name the 2 to {MAX_EXPERTS} experts whose opinion matters for THIS "
                "production (their name in French, e.g. « Expert graphiste », « Game designer », and what each one looks at).",
                PANEL_SCHEMA,
                retries=1,
            )
            experts = [e for e in ans["experts"] if e["name"].strip()][:MAX_EXPERTS]
        except TransientError:
            raise
        except AdapterError as e:
            ctx.log(f"panel chosen by rules: {e}")
        if not experts:
            files = list(_latest(ctx.artifacts.store, ctx.task.ticket_id))
            experts = usual_experts(files, text)
    experts = _with_anatomy(ctx, list(experts))
    home = getattr(getattr(ctx, "settings", None), "home", None)
    return Result(
        outputs={"experts": [e["name"] for e in experts]},
        new_tasks=_opinion_steps(ctx.task.ticket_id, [ctx.task.id], experts, round_, home=home,
                                 **({"wide": True} if ctx.params.get("preinspection") or ctx.params.get("wide") else {})),
    )


# Whatever the kind of production: what the request describes must be what the pictures show, and what it lists must be delivered.
VISUAL_CHECK = (
    "First write down, from the pictures alone, what you really see (the subject, its parts, how many of them, the style). Then "
    "compare it with the request, point by point: the described subject must be recognisable and anatomically what was "
    "described (a part that does not belong, such as human legs, arms or a face on an animal, a creature or an object, an extra or "
    "missing part, or a wrong count such as six arms asked and another number drawn, is a block), the style, colours and "
    "composition asked must be there, and no artefact, text, watermark or duplicated copy of the subject may be present."
)
DELIVERABLE_CHECK = (
    "Also check every deliverable the request lists (a page, a GIF, a PNG, a README, a file format, a duration) against the "
    "INVENTAIRE: a listed deliverable that is absent, or a different kind of file than the one asked, is a block."
)



JUDGE_SCOPE_RULE = (
    "CONTRAT DE JUGEMENT : tu juges uniquement les livrables et les critères explicitement exprimés dans WHAT WAS ASKED "
    "(et les critères du blueprint qui en découlent). N'ajoute aucune exigence absente : ne reproche pas l'absence de "
    "rigging, d'animation, d'UV, de texture, de couleur ou d'un autre style si la demande ne les exige pas. "
    "Un livrable nommé dans la demande doit exister sous ce nom et ce type ; son absence ou son mauvais nom est un bloc. "
    "Les images légendées PREUVE D'INSPECTION (rendus multi-angles, gros plans, images extraites) servent à VOIR le "
    "livrable : ce ne sont pas des livrables. Ne reproche jamais qu'un livrable est 'présenté sous plusieurs angles' "
    "parce que la planche de contrôle montre plusieurs angles, et ne compte pas les vues de cette planche comme "
    "plusieurs sujets. Quand la demande change le sujet (style, pose debout), les différences demandées par rapport à la "
    "photo d'origine sont attendues : vérifie l'identité, pas la reproduction de la mise en scène d'origine."
)

def expert(ctx: RunContext) -> Result:
    """review.expert: one opinion, made of argued remarks."""
    who = ctx.params.get("expert") or {"name": "Relecteur", "focus": "does the result answer the request"}
    text, pictures = production(ctx)
    # what really reached this expert (the legend of the pictures is in the text): close-up sheets (texture, clay) of a figure
    inspected = {"figure": "LIMB COUNT" in text, "closeup_sheets": text.count("PREUVE D'INSPECTION : gros plans")}
    prompt = (
        f"You are « {who['name']} » reviewing a production. You look at: {who['focus']}.\n\n{text}\n\n"
        "Give your remarks in French, at most 5, only about what you can see above. kind « block » only for something that makes "
        "the result wrong or unusable, and then `argument` MUST say what you saw and why it breaks the request. « improve » for "
        "what a next version should do better, « suggest » for the rest. An empty list means you approve. " + SCORE_RULES + " "
        "When pictures are attached, inspect THEM, not only the text. " + VISUAL_CHECK + " " + DELIVERABLE_CHECK + " For a 3D asset in particular, report as a block: (a) the "
        "concept/reference image contains several views or copies of the subject (a turnaround/character sheet) while ONE asset "
        "was requested; (b) that image shows wireframe, polygon/mesh edges, construction lines, a grid or sketch guides instead "
        "of a clean finished picture; (c) a render shows more than one copy of the model in the same shot (count the figures); "
        "(d) the reference and the render do not show the same single object, or, when a PHOTO D'ORIGINE is attached, the render or the "
        "redrawn image differs from that photo in identity (other outfit, hairstyle, colours, accessories or subject): any such "
        "difference is a block, while the changes the request asks for (style, standing posture) are accepted. Count and name what you really see in the pictures. "
        "Respecte « LIMITES D'INSPECTION » : si un fichier est marqué INSPECTION PARTIELLE, tu ne peux pas conclure que le code "
        "source est tronqué ou coupé. Cite la taille réelle et le nombre de lignes de l'inventaire, et demande une inspection "
        "complémentaire ciblée (fichier + symboles) pour ce qui n'a pas été lu. N'affirme « code tronqué » que si le fichier "
        "est marqué FICHIER COMPLET et que sa fin manque vraiment."
    )
    if ctx.params.get("remark"):
        prompt += (
            f"\n\nYour previous opinion: {json.dumps(ctx.params.get('previous') or {}, ensure_ascii=False)}\n"
            f"The owner disagrees: « {ctx.params['remark']} ». Look again and answer honestly: keep, change or add remarks."
        )
    kwargs: dict[str, Any] = {"retries": 1}
    if pictures:
        prompt += "\n\nThe pictures of the production are attached."
        kwargs["images"] = pictures
    home = getattr(getattr(ctx, "settings", None), "home", None)
    task = getattr(ctx, "task", None)
    task_params = getattr(task, "params", None) if task is not None else None
    task_params = task_params if isinstance(task_params, dict) else {}
    agent_id = str((getattr(ctx, "params", None) or {}).get("agent_id") or task_params.get("agent_id") or "").strip()
    if home and task is not None and (
        not agent_id or str(getattr(task, "capability", "") or "") == "review.visual_compare"
    ):
        try:
            from . import agent_roster

            label, _key = agent_roster.task_expert_request(task)
            if label:
                expert = task_params.get("expert") if isinstance(task_params.get("expert"), dict) else {}
                profile = agent_roster.ensure_expert(home, label, expert.get("focus", ""))
            elif not agent_id:
                profile = agent_roster.agent_for_task(home, task)
            else:
                profile = None
            resolved = str((profile or {}).get("agent_id") or "").strip()
            if resolved:
                agent_id = resolved
        except Exception:
            logging.getLogger("usine.agent_roster").warning(
                "attribution d'agent impossible ; la production continue", exc_info=True)
    if agent_id:
        kwargs["agent_id"] = agent_id
    try:
        ans = ask_json(ctx, "planner", prompt, OPINION_SCHEMA, **kwargs)
    except TransientError:
        raise
    except Exception as e:  # one expert that cannot answer, whatever the reason, never stops a delivery
        ctx.log(f"no opinion from {who['name']}: {e!r}")
        return Result(outputs={"expert": who["name"], "items": [], "approved": None, "summary": f"Pas d'avis : {str(e)[:200]}"})
    items = [
        {"kind": i["kind"], "text": i["text"].strip(), "argument": (i.get("argument") or "").strip()}
        for i in ans["items"]
        if i["text"].strip()
    ][:5]
    items = _file_defects(ctx) + _model_defects(ctx) + items
    approved = not any(i["kind"] == "block" for i in items)
    pct, estimated = grading.expert_score(
        ans.get("score"), items, parts=[ans.get("geometry_score"), ans.get("paint_score")], seen=ans.get("seen") or [],
        needs_closeups=bool(inspected.get("figure")), closeups=int(inspected.get("closeup_sheets") or 0))
    return Result(outputs={"expert": who["name"], "items": items, "approved": approved, "summary": ans["summary"],
                           "score": pct, "score_estimated": estimated, "geometry_score": grading.clamp(ans.get("geometry_score")),
                           "paint_score": grading.clamp(ans.get("paint_score")), "closeups_seen": int(inspected.get("closeup_sheets") or 0),
                           "calibrated": True})


def visual_compare(ctx: RunContext) -> Result:
    """Independent visual comparison of a reference image and produced 3D views.

    The ordinary review context already supplies the reference image, GLB facts
    and multi-angle render. This capability gives that evidence an explicit
    graph node and a reusable contract for future visual artifact types.
    """
    ctx.task.params = {**ctx.task.params, "expert": {
        "name": "Inspecteur visuel indépendant",
        "focus": (
            "compare the reference concept art with the rendered 3D model: silhouette, proportions, main elements, placement, "
            "materials, colours and textures. Count explicitly, in the reference image, the number of separate views of the "
            "subject (1 = one clean single view; a 2x2 turnaround sheet = 4 views) and whether that image contains wireframe, "
            "triangulation, construction lines, grids or text. Count explicitly, in each render, the number of copies of the "
            "subject (1 = one model; four figures side by side or in a 2x2 grid = 4 copies). Report any count above 1, any "
            "wireframe/construction line and any reference/render that contradict each other as a BLOCK with the count in the "
            "argument. When a PHOTO D'ORIGINE is attached, any identity difference between it and the render (other outfit, hairstyle, "
            "colours, accessories or subject) is a BLOCK, whereas the requested style or posture change is accepted. Cite only visible evidence"
        ),
    }}
    if str(ctx.params.get("focus_override") or "").strip():  # judge test (judge_check): try another wording of the focus
        ctx.task.params = {**ctx.task.params, "expert": {**ctx.task.params["expert"], "focus": str(ctx.params["focus_override"])}}
    result = expert(ctx)
    result.outputs = {**result.outputs, "inspection_kind": "visual_reference_comparison", "evidence_scope": ["reference_image", "multi_angle_render", "glb_facts"]}
    return result


MODEL_MAKERS = ("media.workflow", "3d.refine")  # the steps whose files are THE model under review (a repair replaces the model)
MAX_REFINES = 3  # per ticket: repairs in place, each kept only if it improved the model


def _refine_steps(store: Any, ticket_id: str, after: list[str], asked: str, home: Any = None) -> list[dict[str, Any]]:
    """23/12 (the owner): improve the model by iterations, do not make it again when it can be repaired. A refused model whose FILE has
    a repairable defect (stray copies, fragments, flipped normals, holes) is repaired in place (3d.refine) and sent back to the
    judge. A repair that did not improve the model, or a third one, ends this path: the loop then goes on with a retouched
    reference, another workflow, and only then the source remade."""
    from . import modeler as _m
    from .builtins import refine3d

    tasks = sorted(store.find(Task, ticket_id=ticket_id), key=lambda t: t.created_at)
    refines = [t for t in tasks if t.capability == "3d.refine"]
    if len(refines) >= MAX_REFINES or any(t.status == TaskStatus.SUCCEEDED and not (t.outputs or {}).get("improved") for t in refines):
        return []
    made = [t for t in tasks if t.capability in MODEL_MAKERS and t.status == TaskStatus.SUCCEEDED and (t.outputs or {}).get("files")]
    if not made:
        return []
    glbs = [a for i in made[-1].outputs["files"] if (a := store.get(Artifact, i)) and a.name.lower().endswith(".glb")]
    if not glbs:
        return []
    path = Path(home) / "artifacts" / glbs[0].path if home else None  # settings.artifacts_dir default; unreadable -> old ladder
    if path is None or not path.is_file():
        return []
    facts, groups = _m.glb_facts(path), _m.glb_object_groups(path)
    ops = refine3d.ops_for(facts, groups, asked)
    if not ops:
        return []
    step = _task(ticket_id, f"Réparer le modèle 3D ({', '.join(ops)})", "3d.refine", list(after), ops=ops, feedback=asked)
    step["inputs"] = {"glb": glbs[0].id}
    return [step]


def _restore_best_model(ctx: RunContext) -> dict[str, Any]:
    """23/12 (the owner): the best model obtained is kept. When the loop gives up, the file handed over is the best-scoring model the
    ticket ever produced (same scale as refine3d.model_score: colour, texture, UV, normals, stray objects), not merely the last
    one: a later attempt that came out worse must not replace a better one. Only models saved under the same name compete (the
    latest version of that name is what is delivered); the best one is saved again as a new version."""
    from .builtins import refine3d

    store = ctx.artifacts.store
    tid = ctx.task.ticket_id
    made = [t for t in store.find(Task, ticket_id=tid) if t.capability in MODEL_MAKERS and (t.outputs or {}).get("files")]
    seen: dict[str, Artifact] = {}
    rows: list[tuple[float, int, Artifact]] = []
    for order, t in enumerate(sorted(made, key=lambda x: x.created_at)):
        for i in t.outputs["files"]:
            a = store.get(Artifact, i)
            if a is None or not a.name.lower().endswith(".glb") or a.id in seen:
                continue
            seen[a.id] = a
            path = ctx.artifacts.path(a)
            if path.is_file():
                rows.append((refine3d.model_score(modeler.glb_facts(path), modeler.glb_object_groups(path)), order, a))
    latest = _latest(store, tid)
    best: dict[str, tuple[float, int, Artifact]] = {}
    for sc, order, a in rows:
        if a.name not in best or (sc, order) > best[a.name][:2]:
            best[a.name] = (sc, order, a)
    kept = []
    for name, (sc, _, a) in best.items():
        cur = latest.get(name)
        if cur is None or cur.id == a.id or cur.sha256 == a.sha256:
            continue
        cur_score = next((r[0] for r in rows if r[2].id == cur.id), None)
        if cur_score is not None and sc > cur_score + 1e-9:
            new = ctx.artifacts.put_bytes(name, ctx.artifacts.path(a).read_bytes(), filename=Path(a.path).name, ticket_id=tid,
                                          kind=a.kind, mime=a.mime)
            ctx.log(f"best model kept: {name} score {sc:.1f} (the latest attempt scored {cur_score:.1f})")
            kept.append({"name": name, "restored": a.id, "new": new.id, "score": sc, "replaced_score": cur_score})
    return {"kept_best_model": kept} if kept else {}


REGENERATION_WHY = (
    "Ce défaut ne se retouche pas sur le modèle existant avec les outils installés : la texture ou la forme d'après la photo ne peut "
    "pas être refaite en gardant le maillage (aucun nœud ComfyUI local ne projette une image sur un maillage déjà fait : PaintMesh et "
    "Trellis2TextureStage ne travaillent que sur la génération en cours ; Tencent3DTextureEdit, Meshy et Tripo sont des API payantes, "
    "exclues). Réparations disponibles en place : copies/fragments, normales, trous, lissage, tête/largeur/hauteur. Le modèle est donc "
    "refait à partir de la référence retouchée, et le meilleur des essais reste celui livré."
)


def _regeneration_note(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """23/12 (the owner): never regenerate without saying why. A round that goes back to a 3D generation says which defect could not
    be repaired in place."""
    caps = [s.get("capability") for s in steps]
    if "3d.refine" in caps or "media.workflow" not in caps:
        return {}
    return {"why_regenerated": REGENERATION_WHY}


def _reserve(ctx: RunContext, outputs: dict[str, Any]) -> Result:
    """The loop stops with reservations: the best model of the ticket is the one delivered."""
    try:
        outputs = outputs | _restore_best_model(ctx)
    except Exception as e:  # never let the safety net break the verdict
        ctx.log(f"best-model check skipped: {e}")
    return Result(outputs=outputs)


_NAMED_FILE = re.compile(
    r"(?<![\w/.-])([A-Za-z0-9][A-Za-z0-9_-]*\.(?:png|jpe?g|webp|gif|glb|gltf|stl|3mf|blend|md|pdf|zip|mp4|mov|wav|mp3|txt|json|csv|svg))\b",
    re.IGNORECASE,
)


def _named_deliverables_defects(ctx: RunContext) -> list[dict[str, Any]]:
    """Un livrable nommé dans la demande (esquisses.png, concept_art.png, figurine.glb, README.md...) et absent des fichiers
    livrés est un blocage : les experts peuvent l'oublier (24/12). Un nom suivi d'une alternative « (ou ... » de même format
    est satisfait par n'importe quel fichier de ce format."""
    from .outcome import is_deliverable

    store = ctx.artifacts.store
    ticket = store.get(Ticket, ctx.task.ticket_id)
    asked = ((ticket.goal or ticket.spec or ticket.title) if ticket else "") or ""
    latest = [n for n in _latest(store, ctx.task.ticket_id) if is_deliverable(n)]
    low = [n.lower() for n in latest]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in _NAMED_FILE.finditer(asked):
        want = m.group(1).lower()
        if want in seen:
            continue
        seen.add(want)
        if any(n == want or n.endswith("/" + want) for n in low):
            continue
        ext = "." + want.rsplit(".", 1)[1]
        tail = asked[m.end(): m.end() + 45].lstrip()
        if tail.startswith("(") and "ou " in tail[:40].lower() and any(n.endswith(ext) for n in low):
            continue
        out.append({
            "kind": "block",
            "text": f"livrable demandé absent : {m.group(1)}",
            "argument": f"La demande nomme {m.group(1)} dans ses livrables et aucun fichier de ce nom n'a été livré. "
                        f"Fichiers présents : {', '.join(sorted(latest)[:12]) or 'aucun'}. Un livrable nommé manquant est un échec : "
                        "le produire (ou un fichier du même nom) avant de livrer.",
            "fact": True,
        })
    return out


def _file_defects(ctx: RunContext) -> list[dict[str, Any]]:
    """Facts read from the files themselves: a file whose content is not the format its extension announces (a placeholder text in
    a .gif) is a blocker no expert or judge can wave through (B02A01: the inventory showed boucle.gif at 83 characters and the
    judge accepted)."""
    from .filetype import invalid_artifact_reason
    from .outcome import is_deliverable

    out = []
    if getattr(ctx, "artifacts", None) is None:
        return out
    for name, a in sorted(_latest(ctx.artifacts.store, ctx.task.ticket_id).items()):
        if not is_deliverable(name):
            continue
        why = invalid_artifact_reason(ctx.artifacts, a)
        if why:
            out.append({"kind": "block", "text": f"{name}: fichier invalide, son contenu n'est pas celui de son extension",
                        "argument": why, "fact": True})
    out += _named_deliverables_defects(ctx)
    return out


def _model_defects(ctx: RunContext) -> list[dict[str, str]]:
    """What the file itself shows about a produced 3D model, whatever the experts' model says: a model with no colour and no
    texture, or no UV map, cannot be painted or shown as asked (17/12, owner: the grey Hunyuan mesh must be refused)."""
    out = []
    store = ctx.artifacts.store
    made = [t for t in store.find(Task, ticket_id=ctx.task.ticket_id) if t.capability in MODEL_MAKERS and (t.outputs or {}).get("files")]
    # 18/12: only the files of the workflow under review. The delivery also holds the models of the workflows tried before: their
    # defects were counted against the new one (and so written in the journal against the wrong workflow).
    last = {a.name for i in (made[-1].outputs["files"] if made else []) if (a := store.get(Artifact, i))}
    ticket = store.get(Ticket, ctx.task.ticket_id)
    figure = bool(modeler.HUMANOID.search(((ticket.goal or ticket.spec or ticket.title) if ticket else "") or ""))
    for name, a in _latest(store, ctx.task.ticket_id).items():
        if not name.lower().endswith(".glb") or (last and name not in last):
            continue
        f = modeler.glb_facts(ctx.artifacts.path(a))
        if f and not (f["base_colour_texture"] or f["vertex_colours"]):
            out.append({"kind": "block", "text": f"{name}: the 3D model has no colour and no texture (plain grey mesh)", "argument": modeler.facts_text(name, f), "fact": True})
        elif f and not f["uv"] and not f["vertex_colours"]:
            out.append({"kind": "block", "text": f"{name}: the 3D model has no UV map", "argument": modeler.facts_text(name, f), "fact": True})
        # 22/12 (golem ticket): one node and one mesh are not proof of one object. The image-to-3D model built ALL the views of a
        # 2x2 multi-view sheet (four golems) in a single file. Counting the large solid groups in the geometry catches it.
        groups = modeler.glb_object_groups(ctx.artifacts.path(a))
        if len(groups) > 1:
            sizes = [g["diagonal"] for g in groups if g["diagonal"] > 0]
            similar = bool(sizes) and max(sizes) / min(sizes) <= 1.6
            shapes = "; ".join(
                f"{i + 1}) {g['vertices']} vertices, bounding box {g['size'][0]:.2f} x {g['size'][1]:.2f} x {g['size'][2]:.2f}"
                for i, g in enumerate(groups[:8])
            )
            out.append({
                "kind": "block",
                "text": f"{name}: the 3D file contains {len(groups)} separate large objects instead of one"
                + (" — several similar copies of the same subject" if similar else ""),
                "argument": "The single mesh actually contains several separate solid groups: " + shapes
                + ". The source image was a multi-view sheet: the image-to-3D step modelled each view as a separate model in the "
                "same file. The deliverable must contain ONE object only (one single-view reference image in, one model out).",
                "fact": True,
            })
        if figure:
            out += _limb_defects(ctx, a, name)
            out += _completeness_defects(ctx, a, name)
    return out


WHOLE_VIEWS = 4  # modeler.preview lays the four angles side by side (0, 90, 180, 270), one picture per angle
_COMPLETENESS_CACHE: dict[tuple[str, int], list[dict[str, Any]]] = {}


def _whole_view_counts(ctx: RunContext, sheet: Path) -> list[dict[str, Any]]:
    """Per whole view (the four angles sheet), asked one picture at a time: is the head visible, how many feet/shoes are visible.

    24/12 (FIG01 v3b): the model had lost its head and its feet, nobody counted them because the limb check only looks for
    EXCESS. One picture, one question: a vision model looking at a whole sheet misses details; a figure cut at the neck or the
    ankles must be a block, whatever the front view shows."""
    import io

    from PIL import Image

    key = (str(sheet), int(sheet.stat().st_mtime_ns))
    if key in _COMPLETENESS_CACHE:
        return _COMPLETENESS_CACHE[key]
    im = Image.open(sheet).convert("RGB")
    w = im.size[0] // WHOLE_VIEWS
    counts: list[dict[str, Any]] = []
    schema = {"type": "object", "required": ["head", "feet"],
              "properties": {"head": {"type": "integer"}, "feet": {"type": "integer"}}}
    for i in range(WHOLE_VIEWS):
        crop = im.crop((i * w, 0, (i + 1) * w, im.size[1])).resize((w * 2, im.size[1] * 2))
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=90)
        prompt = (
            "This is ONE whole view (one angle out of four) of a 3D figure (a person, character or creature) on a plain background. "
            "Look at the top and the bottom of the figure and count only what you actually see, never what could be hidden. "
            "Answer with numbers: head = 1 when a head is visible, 0 when the figure has no head (cut at the neck or the shoulders); "
            "feet = how many feet or shoes are visible in this view (0, 1 or 2). A figure cut at the ankles shows feet = 0. "
            "A figure whose legs end without shoes has no feet. Give the two numbers only."
        )
        try:
            ans = ask_json(ctx, "planner", prompt, schema, images=[base64.b64encode(buf.getvalue()).decode()], retries=1)
        except TransientError:
            raise
        except Exception as e:  # noqa: BLE001  one picture that cannot be counted never stops a delivery
            ctx.log(f"completeness count view {i + 1}: {e!r}")
            continue
        counts.append({"view": f"view {i + 1}", "head": int(ans.get("head", 1) or 0), "feet": int(ans.get("feet", 2) or 0)})
    _COMPLETENESS_CACHE[key] = counts
    return counts


def _completeness_defects(ctx: RunContext, a: Artifact, name: str) -> list[dict[str, str]]:
    """A figure whose head is missing, or whose two feet are not visible, on at least two whole views: a block read from the
    pictures themselves. Never raises, no verdict when nothing can be counted (a picture unreadable is left out)."""
    sheet = _render(ctx, a)
    if not sheet:
        return []
    try:
        counts = _whole_view_counts(ctx, Path(sheet))
    except TransientError:
        raise
    except Exception as e:  # noqa: BLE001
        ctx.log(f"completeness counts: {e!r}")
        return []
    out = []
    heads = [c["view"] for c in counts if c.get("head", 1) < 1]
    if len(heads) >= 2:
        every = "; ".join(f"{c['view']}: head={c.get('head', 1)}" for c in counts)
        out.append({
            "kind": "block",
            "text": f"{name}: the head is not visible on {len(heads)} whole views",
            "argument": f"Asked picture by picture on the whole views, the head is missing on {len(heads)} of them ({', '.join(heads)}). "
                        f"All counts: {every}. A figure whose head was cut off by the image-to-3D step is incomplete and must not be "
                        "delivered: make a new attempt that changes the cause (a whole base image with the head clearly present, a "
                        "crop that keeps the whole body, a workflow that does not cut the top of the figure).",
            "fact": True,
        })
    # 24/12: a foot hidden behind the other one is NORMAL in a profile (1 foot on each side view of every correct figure measured), and
    # a long dress hides the feet on some views. Only "no foot at all" on at least three of the four views means a figure cut at the
    # ankles (FIG01 v3b: 0, 0, 0, 0). An EXTRA foot is the limb check's job (close-ups).
    feet = [c["view"] for c in counts if c.get("feet", 2) < 1]
    if len(feet) >= 3:
        every = "; ".join(f"{c['view']}: feet={c.get('feet', 2)}" for c in counts)
        out.append({
            "kind": "block",
            "text": f"{name}: no foot is visible on {len(feet)} whole views",
            "argument": f"Asked picture by picture on the whole views, no foot or shoe is visible on {len(feet)} of them "
                        f"({', '.join(feet)}). All counts: {every}. A figure cut at the ankles, or with a foot missing, is incomplete and "
                        "must not be delivered: make a new attempt that changes the cause (a whole base image with both feet on the "
                        "ground, a crop that keeps the feet).",
            "fact": True,
        })
    return out


# One picture, one question: a small vision model asked to count everything on a whole sheet answered "all fine" on a figurine with
# three shoes (24/12), but counted them when given each close-up alone. Rows of the sheet made by modeler.closeups():
# (row, number of pictures, what to count, the most a normal biped shows)
LIMB_ROWS = (
    ("low", 5, "the feet and lower legs", {"shoes": 2, "legs": 2}),
    ("mid", 4, "the torso and arms", {"arms": 2, "hands": 2}),
    ("head", 3, "the head", {"heads": 1}),
)
_LIMB_CACHE: dict[tuple[str, int], list[dict[str, Any]]] = {}


def _limb_counts(ctx: RunContext, sheet: Path) -> list[dict[str, Any]]:
    """Per close-up: what a vision model counts, asked one picture at a time. A picture that cannot be read is left out."""
    import io

    from PIL import Image

    key = (str(sheet), int(sheet.stat().st_mtime_ns))
    if key in _LIMB_CACHE:
        return _LIMB_CACHE[key]
    im = Image.open(sheet).convert("RGB")
    size = im.size[0] // 5
    counts: list[dict[str, Any]] = []
    for r, (row, n, what, limit) in enumerate(LIMB_ROWS):
        schema = {"type": "object", "required": list(limit), "properties": {k: {"type": "integer"} for k in limit}}
        for i in range(n):
            crop = im.crop((i * size, r * size, (i + 1) * size, (r + 1) * size)).resize((size * 2, size * 2))
            buf = io.BytesIO()
            crop.save(buf, "JPEG", quality=90)
            prompt = (
                f"This is a close-up of {what} of a 3D figure (a person, character or creature), seen from one angle. Count carefully "
                f"what is visible: {', '.join(limit)}. Count each separate one, also the ones seen from the side or from behind, and "
                "do not guess what is hidden. Answer with the numbers only."
            )
            try:
                ans = ask_json(ctx, "planner", prompt, schema, images=[base64.b64encode(buf.getvalue()).decode()], retries=1)
            except TransientError:
                raise
            except Exception as e:  # noqa: BLE001  one picture that cannot be counted never stops a delivery
                ctx.log(f"limb count {row} {i + 1}: {e!r}")
                continue
            counts.append({"view": f"{row} {i + 1}", "row": row, **{k: int(ans.get(k, 0) or 0) for k in limit}})
    _LIMB_CACHE[key] = counts
    return counts


def _limb_defects(ctx: RunContext, a: Artifact, name: str) -> list[dict[str, str]]:
    """A figure shows more legs, shoes, arms, hands or heads than a biped has, on at least two close-ups: a block, counted on the
    file itself (24/12, FIG01 v2: three shoes, only visible from the side). Never raises, no verdict when nothing can be counted."""
    sheet = _closeups(ctx, a)
    if not sheet:
        return []
    try:
        counts = _limb_counts(ctx, Path(sheet))
    except TransientError:
        raise
    except Exception as e:  # noqa: BLE001
        ctx.log(f"limb counts: {e!r}")
        return []
    out = []
    for row, _n, _what, limit in LIMB_ROWS:
        for kind, most in limit.items():
            seen = [(c["view"], c[kind]) for c in counts if c["row"] == row and c.get(kind, 0) > most]
            if len(seen) >= 2:
                detail = "; ".join(f"{v}: {n}" for v, n in seen)
                every = "; ".join(f"{c['view']}: {c.get(kind, 0)}" for c in counts if c["row"] == row)
                out.append({
                    "kind": "block",
                    "text": f"{name}: the figure has more than {most} {kind} ({max(n for _, n in seen)} counted)",
                    "argument": f"Counted one close-up at a time, {kind} above {most} on {len(seen)} pictures ({detail}). All counts: {every}. "
                    "An extra limb or foot invented by the image-to-3D step is a defect of the model itself, whatever the front view shows: "
                    "make a new attempt that changes the cause (a base image with the limbs clearly separated, coherent side and back "
                    "views), never deliver it.",
                    "fact": True,
                })
    return out


def _models_tried(store: Any, ticket_id: str) -> set[str]:
    return {t.params.get("workflow") for t in store.find(Task, ticket_id=ticket_id) if t.capability == "media.workflow"} - {None}


def _source_image(store: Any, t: Task, values: dict[str, Any]) -> str | None:
    """The image a 3D step was made from, to give to the next workflow: a file given in its own values, else an image made by a
    step it depended on. A number or a text setting of the old workflow (seed, steps) is not an image."""

    def is_file(v: Any) -> bool:
        return isinstance(v, str) and (v.startswith("art_") or os.path.isabs(v))

    mine = next((v for v in values.values() if is_file(v)), None)
    if mine:
        return mine
    for dep in t.depends_on:
        up = store.get(Task, dep)
        found = next((v for v in ((up.outputs or {}).get("images") or []) if is_file(v)), None) if up else None
        if found:
            return found
    return None


def _original_concept_image(store: Any, ticket_id: str) -> str | None:
    """Return the immutable first concept image for this ticket.

    Remake tasks must never promote their own output to the reference: doing
    so makes every later review compare the model with a drifting replacement
    instead of with the user's original concept.
    """
    tasks = sorted(store.find(Task, ticket_id=ticket_id), key=lambda x: x.created_at)
    for task in tasks:
        if task.capability != "media.image" or task.params.get("remake") or task.params.get("sketch_sheet"):
            continue  # a sketch sheet is not the retained concept art: the final concept art comes after it
        for artifact_id in ((task.outputs or {}).get("images") or []):
            if isinstance(artifact_id, str):
                return artifact_id
    photos = _request_photos(store, ticket_id)  # no concept task: the photo attached to the request is the original
    return photos[0].id if photos else None


def _other_model(store: Any, t: Task, asked: str, home: Any) -> dict[str, Any] | None:
    """The 3D modeler agent: the next best workflow that was not tried for this ticket, with the same inputs."""
    from .builtins.studio_media import list_workflows
    from .lines import first_load_image

    ticket = store.get(Ticket, t.ticket_id)
    text = (ticket.goal or ticket.title) if ticket else ""
    values = dict(t.params.get("values") or {})
    has_image = bool(values) or bool(t.inputs)
    rows = modeler.history(skills.journal(home)) if home else []
    pick = modeler.best(list_workflows(), text, has_image, rows, exclude=_models_tried(store, t.ticket_id))
    if not pick:
        return None
    w = pick["workflow"]
    old = _source_image(store, t, values)  # 17/12: never the first value of the old step (a seed, 42, went into the image field)
    key = first_load_image(w)
    step = _task(t.ticket_id, f"Refaire avec {w['title']}", t.capability, [], workflow=w["name"], values={key: old} if old is not None and key else {}, feedback=asked)
    step["inputs"] = t.inputs
    return step


MAX_REMAKES = 2  # per ticket: the source picture restyled again at most this many times, once every workflow has been tried
REMAKE_SUFFIX = "one single character, full body fully visible, front view, simple relaxed pose, plain white background, no shadow, no text"


def _missing_images(store: Any, ticket_id: str) -> int:
    """18/12 (the owner, ticket): the number of pictures the request asks for BEFORE the 3D model (« génère 3 images …
    puis un modèle 3D d'une de ces images ») when the ticket never made any: a prerequisite step is missing, whatever the model
    looks like. 0 when nothing is missing."""
    ticket = store.get(Ticket, ticket_id)
    if ticket is None:
        return 0
    req = store.get(Request, ticket.request_id) if ticket.request_id else None
    n = lines.images_first(lines.norm((req.text if req else "") or ticket.goal or ticket.title or ""))
    tasks = store.find(Task, ticket_id=ticket_id)
    if not n or any(t.capability == "media.image" for t in tasks):
        return 0
    return n if any(t.capability == "media.workflow" for t in tasks) else 0


def _remake_source(store: Any, t: Task, asked: str, home: Any, count: int = 1, prerequisite: bool = False) -> list[dict[str, Any]]:
    """What is left when every workflow has been tried and the judge still refuses: the picture the 3D model is made from is made
    again, from the owner's ORIGINAL photo and with what the judge said (pose, style), and the best workflow (the journal decides,
    one already tried included) runs on it. Two steps: [new picture, workflow]. With prerequisite=True the pictures were asked for
    first and never made: `count` of them are made now (this is not a remake, so it does not use up MAX_REMAKES)."""
    from .builtins.studio_media import list_workflows
    from .lines import first_load_image

    if not prerequisite and sum(1 for x in store.find(Task, ticket_id=t.ticket_id) if x.capability == "media.image" and x.params.get("remake")) >= MAX_REMAKES:
        return []
    ticket = store.get(Ticket, t.ticket_id)
    req = store.get(Request, ticket.request_id) if ticket and ticket.request_id else None
    photo = next((i for i in (req.attachments if req else []) if (a := store.get(Artifact, i)) and str(a.mime or "").startswith("image/")), None)
    # A generated replacement is never allowed to become the new source of
    # truth. Prefer the request attachment, otherwise the first concept image.
    # Only fall back to the current step for legacy tickets with no concept
    # task at all.
    photo = photo or _original_concept_image(store, t.ticket_id) or _source_image(store, t, dict(t.params.get("values") or {}))
    text = (ticket.goal or ticket.title) if ticket else ""
    rows = modeler.history(skills.journal(home)) if home else []
    pick = modeler.best([w for w in list_workflows() if first_load_image(w)], text, True, rows)
    if not pick or not photo:
        return []
    w = pick["workflow"]
    title = f"Images demandées d'abord ({count}) : base du modèle 3D" if prerequisite else "Refaire l'image de départ (style demandé, posture simple)"
    flags = {"prerequisite": True} if prerequisite else {"remake": True}
    image = _task(t.ticket_id, title, "media.image", [], **flags, count=count,
                  quality="qualite", format="carre", feedback=asked, suffix=REMAKE_SUFFIX,
                  original_reference=photo)
    image["inputs"] = {"image": photo}
    model = _task(t.ticket_id, f"Refaire avec {w['title']} sur la nouvelle image", "media.workflow", [image["id"]], workflow=w["name"],
                  values={}, image_field=first_load_image(w), feedback=asked)
    model["inputs"] = {"image": {"from_task": image["id"]}}
    return [image, model]


# 24/12: a reference retouch can refine accessories/colours/style, but it cannot add a missing limb, fix a cut mesh or
# paint a grey workflow. Those failures go to 3d.refine / another workflow / a remake, in that order.
_NOT_A_DETAIL_REFUSAL = re.compile(
    r"no colou?rs?\b|no textur|sans couleurs?|sans textur|no uv\b|sans uv\b|plain grey|grey mesh|maillage gris|"
    r"anatom|\bjambe|\bbras\b|\bmain\b|\bpied|\bt[êe]te|\bmembre|\babsent|\bmanqu|\bmissing\b|"
    r"suppl[ée]mentaire|coup[ée]|tronqu|topolog|\bnormales?\b|\brigg|\bglb\b|invalide|corrupt",
    re.I,
)


def _detail_refusal(asked: str) -> bool:
    """True when the refusal is about visible details of an otherwise usable model (not a structural or file defect)."""
    return not bool(_NOT_A_DETAIL_REFUSAL.search(asked or ""))


def _reference_retouch_steps(store: Any, ticket_id: str, after: list[str], asked: str) -> list[dict[str, Any]]:
    """After a detail complaint on a 3D model: retouch the reference the factory itself proposed, then re-run the SAME workflow.

    23/12 (owner: the reworked model is much more faithful, but the judge will say the details are wrong; the factory must be
    able to make partial corrections of its own proposal). Before this, a refused 3D model only tried ANOTHER workflow (less
    faithful after the rework) or restarted the source image from the original photo (and gave up after MAX_REMAKES). Now the
    current reference is edited with the judge's precise remarks and the workflow that produced the best result runs again on
    that edited reference. The original photo is kept intact as the immutable identity source.
    """
    from .builtins.studio_media import list_workflows
    from .lines import first_load_image

    tasks = sorted(store.find(Task, ticket_id=ticket_id), key=lambda t: t.created_at)
    models = [t for t in tasks if t.capability == "media.workflow" and t.status == TaskStatus.SUCCEEDED and (t.outputs or {}).get("files")]
    if not models:
        return []
    model = models[-1]
    image_id = _source_image(store, model, dict(model.params.get("values") or {}))
    if not image_id:
        return []
    source = next((t for t in tasks if t.capability == "media.image" and t.status == TaskStatus.SUCCEEDED
                   and image_id in ((t.outputs or {}).get("images") or [])), None)
    if source is None:
        return []  # a raw attached photo is not a proposal of the factory; _remake_source keeps that path
    prompt = str((source.outputs or {}).get("prompt") or source.params.get("prompt") or "").strip()
    wname = str((model.outputs or {}).get("workflow") or model.params.get("workflow") or "")
    w = next((x for x in list_workflows() if x["name"] == wname), None)
    field_ = (first_load_image(w) if w else None) or model.params.get("image_field")
    if not prompt or not w or not field_:
        return []
    retouch = _task(
        ticket_id, f"Retoucher la référence 3D : {asked[:52]}", "media.image", list(after),
        **{"partial_edit": True, "count": 1, "quality": "qualite", "format": source.params.get("format") or "portrait",
           "prompt": prompt, "feedback": asked, "redo_of": source.params.get("redo_of") or source.id},
    )
    retouch["inputs"] = {"image": image_id}
    again = _task(ticket_id, f"Modèle 3D depuis la référence retouchée ({w.get('title') or wname})", "media.workflow",
                  [retouch["id"]], workflow=wname, image_field=field_, values={}, feedback=asked)
    again["inputs"] = {"image": {"from_task": retouch["id"]}}
    return [retouch, again]


def _visual_feedback(asked: str) -> bool:
    """A blocker about the LOOK of the production (an image out of style, out of sync with the code or the art
    direction) rather than its logic -- 20/12 (interactive, repeated 7+ times): the judge's panel kept naming
    the same image/code mismatch and "Refaire" kept rewriting the code, never the picture."""
    return bool(_VISUAL_WORDS.search(asked))


def _embedded_image_tasks(tasks: list[Task]) -> list[Task]:
    """SUCCEEDED media.image tasks that saved their picture inside the program (params.save_as under app/, the
    pattern followup.py already tells the planner to use for a program's pictures). Regenerating one of them (same
    prompt, the feedback added, same save_as) replaces exactly the asset at fault, in place -- no code to touch."""
    return [t for t in tasks if t.capability == "media.image" and str(t.params.get("save_as") or "").startswith("app/")]


def _inherited_image_tasks(store: Any, ticket_id: str, files: dict[str, Any], exclude: set[str]) -> list[Task]:
    """Embedded media.image tasks (see _embedded_image_tasks) of an EARLIER version of the same work (followup.versions):
    a review asked on an already-delivered ticket (review.start) always runs inside a brand new version ticket
    (followup.start), which carries the picture FILES forward as plain artifact copies but never the media.image task
    that made them. Without this, _embedded_image_tasks never finds anything on that new ticket and a visual blocker
    always fell back to rewriting the code -- exactly the "relecture sur un sujet déjà livré" case this whole mechanism
    exists for. An inherited task only counts while the picture it made is still among the CURRENT ticket's files (its
    name on disk is save_as + an optional suffix + ".png": a later version may have dropped or replaced it)."""
    out = []
    for v in followup.versions(store, ticket_id):
        if v["ticket_id"] == ticket_id:
            continue
        for t in _embedded_image_tasks(store.find(Task, ticket_id=v["ticket_id"], status=TaskStatus.SUCCEEDED)):
            save = str(t.params.get("save_as") or "")
            if save not in exclude and any(n.startswith(save) for n in files):
                out.append(t)
                exclude.add(save)
    return out


def _named_tasks(tasks: list[Task], asked: str) -> list[Task]:
    """The steps the feedback names, by their save_as file name or their title."""
    asked_l = asked.lower()
    return [t for t in tasks if ((name := str(t.params.get("save_as") or "").rsplit("/", 1)[-1].lower()) and name in asked_l) or t.title.lower() in asked_l]


def _matching_image_tasks(embedded: list[Task], asked: str) -> list[Task]:
    """The embedded image(s) the feedback actually names (by their save_as file name or their title), or every
    embedded image when none is named: a vague "the pictures don't match the art direction" redoes them all."""
    return _named_tasks(embedded, asked) or embedded


_REDO_TITLE = "Refaire : "
_VIDEO_WORDS = re.compile(r"\b(vid[ée]os?|films?|clips?|animations?|mp4)\b", re.IGNORECASE)
VIDEO_EXT = (".mp4", ".webm", ".mov")


def _is_redo(t: Task) -> bool:
    return bool(t.params.get("redo_of")) or t.title.startswith(_REDO_TITLE)


def _redo_task(ticket_id: str, t: Task, after: list[str], **params: Any) -> dict[str, Any]:
    """The step t made again: its own parameters plus what is asked, and which step it comes from."""
    title = t.title
    while title.startswith(_REDO_TITLE):
        title = title[len(_REDO_TITLE):]
    step = _task(ticket_id, _REDO_TITLE + title, t.capability, after, **{**t.params, "redo_of": t.params.get("redo_of") or t.id, **params})
    step["inputs"] = t.inputs
    return step


def _originals(tasks: list[Task]) -> list[Task]:
    """Each production step once, as it was first asked. 23/12 (ticket « combat »): every round made again the steps of the
    rounds before it too, so 8 pictures became 16, then 32. A step made again stands for its original (redo_of, or the title
    for the tickets made before it existed); it counts by itself only when the original is not in the list."""
    roots = [t for t in tasks if not _is_redo(t)]
    ids = {t.id for t in roots}
    alone: dict[tuple[str, str, str], Task] = {}
    for t in tasks:
        if not _is_redo(t) or t.params.get("redo_of") in ids:
            continue
        base = t.title
        while base.startswith(_REDO_TITLE):
            base = base[len(_REDO_TITLE):]
        if not any(r.capability == t.capability and r.title.startswith(base) for r in roots):  # titles are cut at 90 characters
            alone[(t.capability, str(t.params.get("save_as") or ""), base)] = t
    return roots + list(alone.values())


def _refused_video(tasks: list[Task], asked: str) -> Task | None:
    """The video step to make again, when the video is what is refused: it is named, or nothing else is."""
    videos = [t for t in _originals(tasks) if t.capability == "media.video"]
    if not videos:
        return None
    others = [t for t in _originals(tasks) if t.capability in ("media.image", "content.structured")]
    if not _VIDEO_WORDS.search(asked) and _named_tasks(others, asked):
        return None
    return videos[-1]


def cycle_floor(store: Any, ticket_id: str) -> Any:
    """When a person last reopened this ticket from its defects (engine.reopen_for_defects): corrections, repeats and the unchanged-file
    guard count from then on, so the new cycle is not stopped at once by the budget the previous cycle spent."""
    from datetime import datetime

    raw = store.meta_get(f"reopen.since.{ticket_id}")
    try:
        return datetime.fromisoformat(raw) if raw else None
    except (TypeError, ValueError):
        return None


def correction_usage(store: Any, ticket_id: str) -> dict[str, float]:
    """What the corrections asked by the judge already cost: rounds, and seconds of the card (the first production is not
    counted: a video alone takes most of an hour)."""
    tasks = {t.id: t for t in store.find(Task, ticket_id=ticket_id)}
    floor = cycle_floor(store, ticket_id)
    seconds = sum(float((r.metrics or {}).get("duration_s") or 0) for r in store.find(Run, ticket_id=ticket_id)
                  if (t := tasks.get(r.task_id)) and _is_redo(t) and t.capability.startswith(("media.", "render."))
                  and (floor is None or t.created_at >= floor))
    # attempts made again inside a first video (builtins/video.py); a video made again already counts whole, by its run
    seconds += max((float((t.outputs or {}).get("repair_seconds") or 0) for t in tasks.values() if not _is_redo(t)), default=0.0)
    rounds = sum(1 for t in tasks.values() if t.capability == VERDICT and (t.outputs or {}).get("decision") == "redo"
                 and (floor is None or t.created_at >= floor))
    return {"rounds": rounds, "gpu_seconds": round(seconds, 1)}


def _budget_stop(ctx: RunContext) -> str:
    """Why no further correction may start on this ticket, "" while there is budget left (section [meta])."""
    cfg = getattr(ctx.settings, "meta", None)
    if cfg is None:
        return ""
    used = correction_usage(ctx.artifacts.store, ctx.task.ticket_id)
    if used["rounds"] >= cfg.max_corrections:
        return f"budget de corrections épuisé : {used['rounds']} tour(s) sur {cfg.max_corrections}"
    if used["gpu_seconds"] >= cfg.max_gpu_seconds:
        return f"budget de carte graphique des corrections épuisé : {used['gpu_seconds']:.0f} s sur {cfg.max_gpu_seconds:.0f} s"
    return ""


def _unchanged_since_redo(store: Any, ticket_id: str, task_id: str, asked: str) -> bool:
    """True when the last correction left the refused file exactly as it was: asking again would refuse the same bytes for
    ever, however the experts word it."""
    floor = cycle_floor(store, ticket_id)
    asked_again = [t for t in store.find(Task, ticket_id=ticket_id)
                   if t.capability == VERDICT and t.id != task_id and (t.outputs or {}).get("decision") == "redo"
                   and (floor is None or t.created_at >= floor)]
    if not asked_again:
        return False
    since = max(t.created_at for t in asked_again)  # what that verdict judged was made before it was created
    files = _current(store, ticket_id)
    if _refused_video([t for t in store.find(Task, ticket_id=ticket_id) if t.status == TaskStatus.SUCCEEDED], asked):
        files = {n: a for n, a in files.items() if n.lower().endswith(VIDEO_EXT)} or files
    if not files:
        return False
    before: dict[str, set[str]] = {}
    for a in store.find(Artifact, ticket_id=ticket_id):
        if a.created_at <= since and a.sha256:
            before.setdefault(a.name, set()).add(a.sha256)
    return all(a.sha256 and a.sha256 in before.get(a.name, set()) for a in files.values())


def redo_steps(store: Any, ticket_id: str, after: list[str], asked: str, home: Any = None) -> list[dict[str, Any]]:
    """The steps that make the production again with what is asked. Empty when nothing here can be made again.

    18/12 (interactive, repeated 7+ times): a production with BOTH code and pictures saved inside it (params.save_as
    under app/, see followup.py's own guidance for the same pattern) always took the code branch below, however the
    panel's remark read: every round rewrote app/, never the mismatched picture the experts kept pointing at. A blocker
    about the LOOK of the production (_visual_feedback) now regenerates the image(s) it names (or, when it names
    none, every embedded one) in place -- same save_as, same prompt, the feedback added -- instead of asking the coder
    to fix a picture it cannot draw."""
    tasks = [t for t in store.find(Task, ticket_id=ticket_id) if t.status == TaskStatus.SUCCEEDED]
    files = _latest(store, ticket_id)
    steps: list[dict[str, Any]] = []
    embedded = _embedded_image_tasks(_originals(tasks))
    seen = {str(t.params.get("save_as") or "") for t in embedded}
    embedded = embedded + _inherited_image_tasks(store, ticket_id, files, seen)
    if embedded and _visual_feedback(asked):
        for t in _matching_image_tasks(embedded, asked):
            steps.append(_redo_task(ticket_id, t, after, feedback=asked))
        steps.append(_task(ticket_id, "Relancer les tests", "software.test", [s["id"] for s in steps], project="app", max_rounds=3))
    elif any(t.capability in PROGRAM for t in tasks) or any(n.startswith("app/") for n in files):
        change = _task(ticket_id, "Refaire : corriger ce qui bloque", "software.change", after, project="app", instruction=asked)
        test = _task(ticket_id, "Relancer les tests", "software.test", [change["id"]], project="app", max_rounds=3)
        steps = [change, test]
    else:
        video = _refused_video(tasks, asked)
        made = [video] if video else _matching_image_tasks([t for t in _originals(tasks) if t.capability in ("media.image", "content.structured")], asked)
        models = [t for t in tasks if t.capability == "media.workflow" and (t.outputs or {}).get("workflow")]
        gap = _missing_images(store, ticket_id) if models else 0
        if gap:  # 18/12: the pictures that must come first were never made: back to that step, not another workflow on the old source
            steps = _remake_source(store, models[-1], asked, home, count=gap, prerequisite=True)
            if steps:
                steps[0]["depends_on"] = list(after)
                made = []
        if models and not steps:  # a 3D model refused
            # 23/12: a detail complaint must be able to improve the factory's own reference in place, without abandoning the
            # workflow that just gave the most faithful result or restarting from the original photo. Try that first.
            steps = _refine_steps(store, ticket_id, after, asked, home)  # 23/12: repair the file first, regenerate only if it cannot be
            if not steps and _detail_refusal(asked):
                steps = _reference_retouch_steps(store, ticket_id, after, asked)
            if not steps:  # no reference of ours to retouch: another workflow, then the original photo as a last resort
                other = _other_model(store, models[-1], asked, home)
                if other is not None:
                    other["depends_on"] = list(after)
                    steps.append(other)
                else:  # 18/12 (the owner: « pas normal que l'usine ne cherche pas à réussir »): every workflow was tried, so the SOURCE is
                    # made again (the photo restyled with what the judge said), then the best workflow runs on it
                    steps = _remake_source(store, models[-1], asked, home)
                    if not steps:
                        return []  # a real exhaustion: every workflow tried and the source remade MAX_REMAKES times
                    steps[0]["depends_on"] = list(after)
            made = []
        for t in made:
            extra = {}
            if t.capability == "content.structured":
                extra["instructions"] = f"{t.params.get('instructions', '')}\nCorrige ceci : {asked}".strip()
            steps.append(_redo_task(ticket_id, t, after, feedback=asked, **extra))
        if not steps:
            return []
    deliver = next((t for t in tasks if t.capability == "deliver.package"), None)
    if deliver:
        last = [steps[-1]["id"]] if steps[-1]["capability"] == "software.test" else [s["id"] for s in steps]
        steps.append(_task(ticket_id, "Rassembler le résultat", "deliver.package", last, **deliver.params))
    return steps


def _arbitrate_proposals(ctx: RunContext, pending: list[dict[str, Any]], *, candidate_ok: bool) -> list[dict[str, Any]]:
    """Decision B is asked and stored separately from Decision A (the candidate review)."""
    store = ctx.artifacts.store
    listed = "\n".join(
        f"- id={p['id']} | {p['title']} | criticité proposée={p['criticality']} | requis={p['required']} | "
        f"justification={p['justification']} | attendu={p.get('expected_value') or ''} | tâche proposée="
        f"{p.get('task', {}).get('capability', '')} — {p.get('task', {}).get('title', '')}"
        for p in pending
    )
    candidate = ("le livrable candidat n'a pas de blocage retenu" if candidate_ok
                 else "le livrable candidat doit être corrigé avant livraison")
    prompt = (
        "You are the judge. The candidate deliverable has already been evaluated separately: " + candidate + ".\n"
        "Now arbitrate EACH improvement proposal independently: accepted=true if it is relevant for the owner's goal, "
        "rejected=false otherwise. An accepted proposal is NOT implemented yet. A rejected improvement does not reject "
        "the candidate. Keep the proposed criticality unless evidence justifies another (bloquante=required before final "
        "delivery, haute=priority next cycle, normale=later cycle, faible=optional/deferred). Give a short reason.\n"
        + listed
    )
    try:
        ans = ask_json(ctx, "planner", prompt, ARBITRATION_SCHEMA, retries=1)
        said = {str(d.get("id")): d for d in ans.get("decisions", [])}
    except TransientError:
        raise
    except AdapterError as e:
        ctx.log(f"the judge could not arbitrate improvement proposals: {e}")
        said = {}
    decisions = []
    for p in pending:
        d = said.get(p["id"]) or {}
        decisions.append({
            "id": p["id"], "accepted": bool(d.get("accepted")), "criticality": d.get("criticality"),
            "reason": str(d.get("reason") or "le juge n'a pas pu trancher cette proposition")[:2000],
        })
    return improvements.arbitrate(store, ctx.task.ticket_id, decisions)


def _recovery_package_task(store: Any, ticket_id: str, after_task_id: str) -> dict[str, Any] | None:
    """After a quality-control review accepts existing artifacts, schedule the package that was refused earlier."""
    key = f"packaging.recovery.spec.{ticket_id}"
    info = store.meta_get(key)
    if not isinstance(info, dict):
        return None
    store.meta_set(key, None)  # consume once: a later review must not package again
    params = dict(info.get("params") or {})
    params.setdefault("include", list(info.get("include") or ["app", "result"]))
    title = str(info.get("title") or "Rassembler le résultat")
    return _task(ticket_id, f"{title} (après contrôle)", "deliver.package", [after_task_id], **params)


_DEFECT_STOPWORDS = frozenset(
    "le la les un une des de du au aux et est sont ne pas que qui ce cette ces dans pour sur avec par en a il elle ils elles "
    "son sa ses leur leurs plus tres trop tout toute tous toutes modele 3d rendu resultat result glb photo origine original "
    "proprietaire demarre demande remarques remarque utilisateur".split()
)


def _defect_terms(message: dict[str, Any]) -> frozenset[str]:
    """Meaningful words of a judge complaint, insulated from case, accents and filler."""
    import unicodedata

    text = unicodedata.normalize("NFKD", f"{message.get('text') or message.get('kind') or ''} {message.get('argument') or ''}".lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return frozenset(w for w in re.findall(r"[a-z0-9]+", text) if len(w) > 2 and w not in _DEFECT_STOPWORDS)


def _defect_signature(upheld: list[dict[str, Any]]) -> list[frozenset[str]]:
    """The content of what the judge upheld, not its exact wording.

    24/12 (the owner): the same 3D fidelity/style defect was reworded every round ('ne correspond pas au design', 'artefacts
    visuels et détails', 'ne correspond pas à la photo ... en détails visuels'), so exact-string signatures never saw the
    loop and the budget allowed the same error six times. Word sets let paraphrases of one defect match.
    """
    return [_defect_terms(b) for b in upheld if _defect_terms(b)]


def _defects_resemble(current: list[frozenset[str]], previous: list[frozenset[str]]) -> bool:
    """True when at least one upheld defect reappears (word-set Jaccard, tolerant to rewrites and extra sentences)."""
    return any(len(a & b) / max(1, len(a | b)) >= 0.18 for a in current for b in previous)


def loop_repeats(store: Any, ticket_id: str, task_id: str, upheld: list[dict[str, Any]]) -> int:
    """How many earlier verdicts upheld at least one of the same defects (even reworded, even non-consecutive).

    0 = no prior verdict repeats this defect. The previous count was consecutive exact strings; a judge rewording the same
    complaint escaped it and burned the six-round correction budget. A new, unrelated complaint still does not match.
    """
    current = _defect_signature(upheld)
    if not current:
        return 0
    current_task = store.get(Task, task_id) if task_id else None
    cutoff = current_task.created_at if current_task is not None else None
    floor = cycle_floor(store, ticket_id)
    rounds = [t for t in store.find(Task, ticket_id=ticket_id) if t.capability == VERDICT and t.id != task_id and (t.outputs or {}).get("upheld")
              and (cutoff is None or t.created_at < cutoff) and (floor is None or t.created_at >= floor)]
    return sum(1 for t in rounds if _defects_resemble(current, _defect_signature(t.outputs["upheld"])))

def verdict(ctx: RunContext) -> Result:
    """review.verdict: the judge checks every blocker's argument, then has the step made again or accepts the result."""
    store, round_ = ctx.artifacts.store, int(ctx.params.get("round", 1) or 1)
    user = store.meta_get(USER_KEY, {}) or {}
    remarks: dict[str, list[dict[str, str]]] = {k: [] for k in KINDS}
    for tid in ctx.params.get("opinions") or []:
        t = store.get(Task, tid)
        if t is None or user.get(tid, {}).get("ignored"):
            continue
        for item in (t.outputs or {}).get("items", []):
            remarks[item["kind"]].append({**item, "expert": t.outputs.get("expert", t.title)})
    blockers = [b for b in remarks["block"] if b.get("argument")]
    # a blocker nobody argued is only an opinion
    suggest = remarks["suggest"] + [b for b in remarks["block"] if not b.get("argument")]
    text, pictures, inspection = _inspection(ctx)
    partial_files = inspection["partial_files"]
    upheld, rejected = [b for b in blockers if b.get("fact")], []  # read from the file itself: nothing to argue
    for d in _file_defects(ctx):  # whatever the experts said (or failed to say), a wrong file signature is upheld
        if not any(u.get("text") == d["text"] for u in upheld):
            d["expert"] = "Contrôle des fichiers"
            upheld.append(d)
    blockers = [b for b in blockers if not b.get("fact")]
    if partial_files:
        kept = []
        for b in blockers:
            if _truncation_claim(b):
                rejected.append({**b, "inspection_required": True,
                                 "judge": f"non retenu automatiquement : l'inspecteur n'a lu que partiellement {', '.join(partial_files)}. "
                                          "Inspection complémentaire requise — un extrait tronqué par l'inspecteur ne prouve pas une troncature du source."})
            else:
                kept.append(b)
        blockers = kept
    if blockers:
        listed = "\n".join(f"{n}. [{b['expert']}] {b['text']} — {b['argument']}" for n, b in enumerate(blockers, 1))
        judge_prompt = (
            f"{text}\n\nYou are the judge. For each blocker below, check the argument against the production. Uphold it only if "
            f"it is true AND it makes the result wrong or unusable for what was asked.\n{listed}"
        )
        extra: dict[str, Any] = {}
        if pictures:
            judge_prompt += (
                "\n\nThe pictures of the production are attached. Use them to verify the visual claims: count the subjects, "
                "views and copies, look for wireframe/construction lines, and compare the reference with the render. Do not reject "
                "a visual blocker only because it is about a picture. " + VISUAL_CHECK
            )
            extra["images"] = pictures
        try:
            ans = ask_json(ctx, "planner", judge_prompt, VERDICT_SCHEMA, retries=1, **extra)
            said = {d["number"]: d for d in ans["decisions"]}
        except TransientError:
            raise
        except AdapterError as e:
            said = {}
            ctx.log(f"the judge could not decide: {e}")
        for n, b in enumerate(blockers, 1):
            d = said.get(n)
            b = {**b, "judge": d["reason"] if d else "le juge n'a pas pu trancher"}
            (upheld if d and d["upheld"] else rejected).append(b)
    gap = _missing_images(store, ctx.task.ticket_id)
    if gap:  # 18/12: the judge itself notices a prerequisite that was skipped, without any remark from the owner
        upheld.insert(0, {
            "kind": "block", "expert": "Juge", "fact": True, "prerequisite": True,
            "text": f"Les {gap} image(s) demandées en premier n'ont pas été générées : la 3D a été lancée sans elles.",
            "argument": "The request asks for pictures first, then a 3D model made from one of them. No picture step exists in this ticket.",
            "judge": "Étape prérequise manquante : on revient à la génération des images, puis la 3D repart de l'une d'elles.",
        })
    if inspection.get("candidates") and not inspection.get("examined") and not upheld:
        # 24/12: files exist but none reached the experts: an "accepted" would validate what nobody looked at. The review is made again
        # on every file once; if it still examines nothing, the verdict is "insufficient_evidence" (no validation, explicit reason).
        outputs = {"round": round_, "upheld": upheld, "rejected": rejected, "improve": remarks["improve"], "suggest": suggest,
                   "inspection": {"partial_files": partial_files, "limits": inspection["limits"], "examined": [], "files": []},
                   "decision": "insufficient_evidence", "reason": "aucun fichier n'a été examiné par la revue : verdict non valide"}
        again = None if (getattr(ctx.task, "params", None) or {}).get("wide") else _task(
            ctx.task.ticket_id, f"Juge : revue de tous les fichiers ({round_ + 1})", PANEL, [ctx.task.id], round=round_ + 1, wide=True)
        return Result(outputs=outputs, new_tasks=[again] if again else [])
    real = [b for b in upheld if not b.get("prerequisite")]
    if real or not upheld:  # a plan fault is not the workflow's fault: nothing is learned against it
        _learn_model(ctx, real)
    pcts = [(t.outputs or {}).get("score") for i in ctx.params.get("opinions") or []
            if (t := store.get(Task, i)) and not user.get(i, {}).get("ignored")]
    pcts = [p for p in pcts if isinstance(p, int)]
    grade = grading.global_score(pcts, len([b for b in upheld if not b.get("prerequisite")]))
    outputs = {"round": round_, "upheld": upheld, "rejected": rejected, "improve": remarks["improve"], "suggest": suggest,
               "score": grade["score"], "tier": grade["tier"], "score_estimated": grade["estimated"], "calibrated": True,
               "inspection": {"partial_files": partial_files, "limits": inspection["limits"], "examined": inspection.get("examined", []),
                              "files": [{k: i[k] for k in ("name", "chars", "lines", "read", "complete")} for i in inspection["inventory"]]}}
    tid = ctx.task.ticket_id
    pending_proposals = improvements.pending(store, tid)
    if pending_proposals:
        improvements.ensure_current(store, tid, review_task_id=ctx.task.id)
        _arbitrate_proposals(ctx, pending_proposals, candidate_ok=not upheld)
        outputs["improvements"] = [{"id": p["id"], "status": p["status"], "criticality": p["criticality"]}
                                   for p in improvements.load(store, tid)]
    if not upheld:
        if not pending_proposals and not improvements.versions(store, tid):
            recovery = _recovery_package_task(store, tid, ctx.task.id)
            return Result(outputs=outputs | {"decision": "accepted"},
                          new_tasks=[recovery] if recovery else [])
        improvements.ensure_current(store, tid, review_task_id=ctx.task.id)
        versions = improvements.versions(store, tid)
        current_version = int(versions[-1]["version"]) if versions else 1
        accepted_improvements = [p for p in improvements.load(store, tid) if p.get("status") == "accepted"]
        urgent = [p for p in accepted_improvements if p.get("criticality") in ("bloquante", "haute")]
        if urgent and improvements.rounds_exhausted(store, tid):
            # 24/12: no endless rounds. Nothing is "scheduled" without a task: the improvements are marked impossible and the
            # ticket ends with the explicit reason (engine: "améliorations non exécutées").
            improvements.mark(store, tid, [p["id"] for p in urgent], "impossible",
                              impossible_reason=f"plafond de {improvements.MAX_IMPROVEMENT_ROUNDS} manches d'amélioration atteint")
            improvements.set_version_status(store, tid, current_version, "revision_required", review_task_id=ctx.task.id)
            outputs["improvements"] = [{"id": p["id"], "status": p["status"], "criticality": p["criticality"]}
                                       for p in improvements.load(store, tid)]
            return _reserve(ctx, outputs | {"decision": "reservations", "stop": "improvement_rounds",
                                            "loop_reason": improvements.unexecuted_note(store, tid)})
        if urgent:
            tasks, row = improvements.schedule_accepted(store, tid, after_task_id=ctx.task.id, round_=round_)
            deferred_ids = [p["id"] for p in accepted_improvements if p not in urgent]
            if deferred_ids:
                improvements.defer(store, tid, deferred_ids, "acceptée sans urgence : elle ne retarde pas le livrable actuel")
            blocking = any(p.get("criticality") == "bloquante" for p in urgent)
            if blocking:
                improvements.set_version_status(store, tid, current_version, "revision_required",
                                                review_task_id=ctx.task.id)
            else:
                improvements.set_version_status(store, tid, current_version, "accepted",
                                                review_task_id=ctx.task.id)
            outputs["improvements"] = [{"id": p["id"], "status": p["status"], "criticality": p["criticality"]}
                                       for p in improvements.load(store, tid)]
            recovery = None if blocking else _recovery_package_task(store, tid, ctx.task.id)
            return Result(outputs=outputs | {"decision": "evolution" if blocking else "accepted",
                                             "version": row["version"] if row else None},
                          new_tasks=[*tasks, *([recovery] if recovery else [])])
        if accepted_improvements:
            improvements.defer(store, tid, [p["id"] for p in accepted_improvements],
                               "acceptée sans urgence : elle ne retarde pas le livrable actuel")
        if current_version > 1:
            improvements.verify_scheduled(store, tid, review_task_id=ctx.task.id, version=current_version)
        improvements.set_version_status(store, tid, current_version, "accepted", review_task_id=ctx.task.id)
        outputs["improvements"] = [{"id": p["id"], "status": p["status"], "criticality": p["criticality"]}
                                   for p in improvements.load(store, tid)]
        recovery = _recovery_package_task(store, tid, ctx.task.id)
        return Result(outputs=outputs | {"decision": "accepted", "version": current_version},
                      new_tasks=[recovery] if recovery else [])
    if store.meta_get(FINAL_REVIEW_KEY) == ctx.task.ticket_id:
        # Recovery/manual final review: report the blockers, but never reopen an automatic correction cycle.
        return Result(outputs=outputs | {"decision": "reservations", "final_review": True})
    asked = "\n".join(f"- {b['text']} ({b['argument']})" for b in upheld)
    _remember(ctx, asked)
    spent = _budget_stop(ctx)
    if spent:
        ctx.log(f"no further correction: {spent}")
        return _reserve(ctx, outputs | {"decision": "reservations", "stop": "budget", "loop_reason": spent})
    cfg = getattr(ctx.settings, "review", None)
    if cfg is None or cfg.loop_detect:
        if _unchanged_since_redo(store, tid, ctx.task.id, asked):
            why = "la correction précédente n'a pas modifié le fichier refusé"
            ctx.log(f"loop detected: {why}")
            return _reserve(ctx, outputs | {"decision": "reservations", "loop_detected": True, "stop": "unchanged", "loop_reason": why})
        repeats = loop_repeats(store, tid, ctx.task.id, upheld)
        limit = cfg.loop_abandon_repeats if cfg is not None else 2
        if repeats >= limit:  # same defect refused again and again: stop redoing the same thing, hand it over with its reservations
            ctx.log(f"loop detected: the same {len(upheld)} defect(s) were upheld in {repeats + 1} rounds in a row; abandoning the redo")
            return _reserve(ctx, outputs | {"decision": "reservations", "loop_detected": True, "loop_repeats": repeats + 1,
                                            "loop_reason": "no_progress: the same defects remained after several corrections"})
        if repeats >= 1:  # first repetition: change the strategy instead of repeating the previous attempt
            outputs["strategy_change"] = True
            asked += "\n- (these same defects were already refused in the previous round: change the approach, do not redo it identically)"
    if (floor := cycle_floor(store, tid)) is not None and not any(
            t.capability == VERDICT and (t.outputs or {}).get("decision") == "redo" and t.created_at >= floor
            for t in store.find(Task, ticket_id=tid)):
        outputs["strategy_change"] = True  # first verdict of a cycle a person reopened: the previous approach did not pass
        asked += "\n- (a person reopened this ticket: these defects were refused in the previous cycle; change the approach, do not redo it identically)"
    dynamic = _dynamic_corrections(ctx, upheld)
    if dynamic:
        again = _task(ctx.task.ticket_id, f"Juge : réinspection ({round_ + 1})", PANEL, [x["id"] for x in dynamic], round=round_ + 1)
        return Result(outputs=outputs | {"decision": "redo", "strategy": "dynamic_correction"}, new_tasks=[*dynamic, again])
    steps = redo_steps(store, ctx.task.ticket_id, [ctx.task.id], asked, getattr(ctx.settings, "home", None)) if round_ <= MAX_REDOS else []
    if not steps:
        return _reserve(ctx, outputs | {"decision": "reservations"})
    experts = [t.params["expert"] for i in ctx.params.get("opinions") or [] if (t := store.get(Task, i)) and t.params.get("expert")]
    again = _task(ctx.task.ticket_id, f"Juge : nouvelle relecture ({round_ + 1})", PANEL, [steps[-1]["id"]], round=round_ + 1, experts=experts)
    note = _regeneration_note(steps)
    if note:
        ctx.log(note["why_regenerated"])
    return Result(outputs=outputs | {"decision": "redo"} | note, new_tasks=[*steps, again])


def _dynamic_corrections(ctx: RunContext, upheld: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Select correction capabilities from the registry metadata, independently of the producer."""
    mapping = ctx.params.get("correction_capabilities") or {}
    if not mapping:
        return []
    out = []
    history = ctx.params.get("correction_history") or []
    defect_keys = {str(d.get("text") or d.get("kind") or "defect") for d in upheld}
    excluded = {str(x.get("capability")) for x in history if isinstance(x, dict) and x.get("defect") in defect_keys}
    used = set(excluded)
    for defect in upheld:
        text = f"{defect.get('text', '')} {defect.get('argument', '')}".lower()
        kind = str(defect.get("kind") or "defect").lower()
        cap = next((name for name, handles in mapping.items() if name not in used and any(str(h).lower() in text or str(h).lower() == kind for h in handles)), None)
        if not cap:
            continue
        used.add(cap)
        out.append(_task(ctx.task.ticket_id, f"Correction locale : {defect.get('text', kind)[:65]}", cap, [ctx.task.id],
                         defects=[defect], strategy="local", source={"from_task": ctx.task.id},
                         correction_history=[*history, {"defect": str(defect.get("text") or kind), "capability": cap, "parameters": {}}],
                         excluded_correction_capabilities=sorted(used)))
    return out


def _learn_model(ctx: RunContext, upheld: list[dict[str, Any]]) -> None:
    """The modeler agent learns: the verdict on the last 3D model goes into the journal, per workflow and kind of request."""
    home = getattr(ctx.settings, "home", None)
    store = ctx.artifacts.store
    made = [t for t in store.find(Task, ticket_id=ctx.task.ticket_id) if t.capability == "media.workflow" and (t.outputs or {}).get("workflow")]
    if not home or not made or not any(modeler_is_3d(t) for t in made[-1:]):
        return
    # 26/12: a sheet/several-views workflow never becomes the reference for a single image in the journal.
    ticket = store.get(Ticket, ctx.task.ticket_id)
    text = (ticket.goal or ticket.title) if ticket else ""
    has_image = bool(made[-1].params.get("values")) or bool(made[-1].inputs)
    detail = "; ".join(b["text"] for b in upheld)[:280] if upheld else "accepted by the review"
    # 18/12: what the produced file really contains goes into the journal with the verdict, so the choice rests on measures
    # (only the files this workflow made: the delivery also holds the models of the workflows tried before)
    mine = [store.get(Artifact, i) for i in (made[-1].outputs or {}).get("files") or []]
    facts = next((f for a in mine if a and a.name.lower().endswith(".glb") and (f := modeler.glb_facts(ctx.artifacts.path(a)))), None)
    modeler.learn(home, made[-1].outputs["workflow"], not upheld, modeler.request_tags(text, has_image), (ticket.title if ticket else ""), detail, facts)


def modeler_is_3d(t: Task) -> bool:
    from .builtins.studio_media import list_workflows

    w = next((w for w in list_workflows() if w["name"] == t.outputs.get("workflow")), None)
    return bool(w and w["profile"]["gives"] == "3d")


def _remember(ctx: RunContext, asked: str) -> None:
    home = getattr(ctx.settings, "home", None)
    if not home:
        return
    made = [t for t in ctx.artifacts.store.find(Task, ticket_id=ctx.task.ticket_id) if t.capability in PROGRAM + ("media.image",)]
    if made:
        ticket = ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)
        skills.remember(home, made[-1].capability, "review", False, f"refused in review: {asked}", (ticket.title if ticket else ""))


# ------------------------------------------------------------------ after the verdict and what the owner says


def after_verdict(engine: Any, artifacts: Any, task_id: str) -> None:
    """A first version that was accepted with improvements gets its next version by itself; later ones wait for a click."""
    task = engine.store.require(Task, task_id)
    out = task.outputs or {}
    if out.get("decision") != "accepted" or not out.get("improve"):
        return
    ticket = engine.store.require(Ticket, task.ticket_id)
    if ticket.status != TicketStatus.DONE or followup.versions(engine.store, ticket.id):
        return
    asked = "\n".join(f"- {i['text']}" for i in out["improve"])
    followup.start(engine, artifacts, ticket.id, f"Améliorations proposées par la relecture :\n{asked}", author="juge")


def start(engine: Any, artifacts: Any, ticket_id: str) -> Ticket:
    """A delivered ticket is reviewed: a next version whose only step is the judge."""
    return followup.start(
        engine,
        artifacts,
        ticket_id,
        "Relecture par le juge et ses experts",
        author="web",
        steps=lambda new: [Task(ticket_id=new, title="Juge", capability=PANEL)],
    )


def contest(engine: Any, artifacts: Any, ticket_id: str, task_id: str, remark: str) -> Ticket:
    """The owner disagrees with an expert: that expert looks again and the judge decides again."""
    store = engine.store
    opinion = store.require(Task, task_id)
    if opinion.ticket_id != ticket_id or opinion.capability != EXPERT or opinion.status != TaskStatus.SUCCEEDED:
        raise ValueError("this is not an expert's opinion")
    if not remark.strip():
        raise ValueError("say what you disagree with")
    done = int(opinion.params.get("contests", 0))
    if done >= MAX_CONTESTS:
        raise ValueError("this opinion was already sent back twice: ignore it or ask for the change directly")
    again = {
        **opinion.params,
        "remark": remark.strip(),
        "previous": {k: (opinion.outputs or {}).get(k) for k in ("summary", "items")},
        "contests": done + 1,
    }
    others = [
        t.id
        for t in store.find(Task, ticket_id=ticket_id)
        if t.capability == EXPERT and t.id != task_id and t.status == TaskStatus.SUCCEEDED and t.params.get("round") == opinion.params.get("round")
    ]

    def steps(new: str) -> list[Task]:
        first = Task(ticket_id=new, title=f"{opinion.title} (ton avis)", capability=EXPERT, params=again, max_attempts=2)
        last = Task(
            ticket_id=new,
            title="Verdict du juge",
            capability=VERDICT,
            depends_on=[first.id],
            params={"opinions": [first.id, *others], "round": opinion.params.get("round", 1)},
            max_attempts=2,
        )
        return [first, last]

    ticket = store.require(Ticket, ticket_id)
    user = store.meta_get(USER_KEY, {}) or {}
    user[task_id] = user.get(task_id, {}) | {"replaced": True}
    store.meta_set(USER_KEY, user)
    if ticket.status == TicketStatus.DONE:
        return followup.start(engine, artifacts, ticket_id, f"Ton avis à « {opinion.title} » : {remark.strip()}", steps=steps)
    engine.add_tasks(ticket_id, steps(ticket_id), created_by="review", reason="the owner contests an opinion")
    return store.require(Ticket, ticket_id)


def ignore(engine: Any, ticket_id: str, task_id: str, ignored: bool = True) -> None:
    """Passes over an expert's opinion; a redo that only this opinion asked for is dropped if it has not started."""
    store = engine.store
    opinion = store.require(Task, task_id)
    if opinion.ticket_id != ticket_id or opinion.capability != EXPERT:
        raise ValueError("this is not an expert's opinion")
    user = store.meta_get(USER_KEY, {}) or {}
    user[task_id] = user.get(task_id, {}) | {"ignored": ignored}
    store.meta_set(USER_KEY, user)
    if not ignored:
        return
    left_out = {store.require(Task, k).outputs.get("expert") for k, v in user.items() if v.get("ignored") and store.get(Task, k)}
    for judge in (t for t in store.find(Task, ticket_id=ticket_id) if t.capability == VERDICT):
        upheld = (judge.outputs or {}).get("upheld") or []
        if task_id not in judge.params.get("opinions", []) or not upheld or any(b["expert"] not in left_out for b in upheld):
            continue
        redo = [t for t in store.find(Task, ticket_id=ticket_id) if judge.id in t.depends_on and t.capability != EXPERT]
        for t in redo:
            if t.status not in TASK_FINAL and t.status != TaskStatus.RUNNING:
                engine.cancel_task(t.id, by="owner")


def redo(engine: Any, artifacts: Any, ticket_id: str, asked: str) -> Ticket:
    """The owner's word wins: made again with what they say, whatever the experts said."""
    store = engine.store
    if not asked.strip():
        raise ValueError("say what is wrong")
    ticket = store.require(Ticket, ticket_id)
    if ticket.status == TicketStatus.DONE:
        return followup.start(engine, artifacts, ticket_id, asked, author="web")
    after = [t.id for t in store.find(Task, ticket_id=ticket_id) if t.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED)]
    steps = redo_steps(store, ticket_id, after, asked.strip())
    if not steps:
        raise ValueError("nothing made yet that could be made again")
    engine.add_tasks(ticket_id, [Task.model_validate({**s, "ticket_id": ticket_id}) for s in steps], created_by="review", reason="owner")
    return store.require(Ticket, ticket_id)


def judge_comment(engine: Any, artifacts: Any, ticket_id: str, text: str) -> Ticket:
    """18/12 (the owner): a comment written to the judge. It is kept with the ticket, and the judge acts on it as the owner's word:
    the work goes back to the step that fits (the pictures that must come first, another workflow, the code), not to the start,
    and the result is judged again."""
    store = engine.store
    text = text.strip()
    if not text:
        raise ValueError("write something")
    followup.note(store, ticket_id, f"Au juge : {text}")
    asked = f"Commentaire du propriétaire au juge : {text}"
    ticket = store.require(Ticket, ticket_id)
    if ticket.status == TicketStatus.DONE:
        return followup.start(engine, artifacts, ticket_id, asked, author="web")
    live = [t for t in store.find(Task, ticket_id=ticket_id) if t.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED)]
    after = [t.id for t in live]
    steps = redo_steps(store, ticket_id, after, asked)
    if not steps:
        raise ValueError("nothing made yet that could be made again")
    rounds = [int(t.params.get("round", 1) or 1) for t in live if t.capability == VERDICT]
    experts = next((t.params["experts"] for t in reversed(live) if t.capability == PANEL and t.params.get("experts")), None)
    again = _task(ticket_id, f"Juge : relecture après ton commentaire ({max(rounds, default=0) + 1})", PANEL, [steps[-1]["id"]], round=max(rounds, default=0) + 1, **({"experts": experts} if experts else {}))
    engine.add_tasks(ticket_id, [Task.model_validate({**s, "ticket_id": ticket_id}) for s in [*steps, again]], created_by="review", reason="the owner comments to the judge")
    return store.require(Ticket, ticket_id)


def view(store: Any, ticket_id: str) -> dict[str, Any] | None:
    """The opinions and verdicts of a ticket, for the screen."""
    tasks = store.find(Task, ticket_id=ticket_id)
    opinions = [t for t in tasks if t.capability == EXPERT]
    judges = [t for t in tasks if t.capability == VERDICT]
    if not opinions and not judges:
        return None
    user = store.meta_get(USER_KEY, {}) or {}
    return {
        "opinions": [
            {
                "task": t.id,
                "expert": t.title,
                "round": t.params.get("round", 1),
                "status": str(t.status),
                "items": (t.outputs or {}).get("items", []),
                "summary": (t.outputs or {}).get("summary", ""),
                "remark": t.params.get("remark", ""),
                "ignored": bool(user.get(t.id, {}).get("ignored")),
                "replaced": bool(user.get(t.id, {}).get("replaced")),
                "can_contest": t.status == TaskStatus.SUCCEEDED and int(t.params.get("contests", 0)) < MAX_CONTESTS,
            }
            for t in opinions
        ],
        "verdicts": [{"round": t.params.get("round", 1), "status": str(t.status), **(t.outputs or {})} for t in judges],
    }


def verdict_windows(store: Any, at: Any = None) -> dict[str, Any]:
    """Judge verdicts counted by decision over the last 24 h and 7 days, read from finished review.verdict tasks.
    This is the « jugé bon » side of the figures: a valid answer says nothing about quality, a verdict does."""
    from datetime import datetime, timedelta

    at = at or datetime.now(UTC)
    spans = {"24h": timedelta(hours=24), "7j": timedelta(days=7)}
    out: dict[str, dict[str, int]] = {k: {"accepted": 0, "reservations": 0, "redo": 0, "other": 0, "total": 0} for k in spans}
    # only verdicts written inside the longest window (+ 1 day margin) count: no need to reread the whole history
    horizon = (at - max(spans.values()) - timedelta(days=1)).astimezone(UTC).isoformat()
    for t in store.find(Task, status=TaskStatus.SUCCEEDED, since=horizon):
        if t.capability != VERDICT:
            continue
        decision = str((t.outputs or {}).get("decision") or "")
        if not decision:
            continue
        key = decision if decision in ("accepted", "reservations", "redo") else "other"
        when = t.updated_at if t.updated_at.tzinfo else t.updated_at.replace(tzinfo=UTC)
        for name, span in spans.items():
            if at - when <= span:
                out[name][key] += 1
                out[name]["total"] += 1
    return out
