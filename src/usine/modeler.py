"""The 3D modeler agent (17/12, owner): the factory knows what each ComfyUI workflow does, which models are installed, picks the
best workflow for the request, and learns from what the review says about the result.

the owner: « il faudrait que l'usine sache ce que fait chaque workflow et puisse choisir elle-même, qu'elle comprenne ce qui est
attendu et sélectionne le meilleur modèle, qu'elle sache combien de modèles et lesquels sont dispos ». The first version had the
order of the workflows written in the code (Hunyuan first): it gave a grey mesh without UVs or texture where the studio's own
figurine, made by another workflow, is coloured and textured. Nothing here names a workflow.

  profile_of   reads a workflow graph: what it takes (image, text), what it gives (a 3D model, a picture, a video), what the 3D
               model has (colour, UV, texture, normal map), the models it loads and whether they are installed
  rank         the usable workflows for a request, best first, with the reason; the journal of past verdicts weighs on the order
  learn        writes a verdict into the skill journal (skill media.3d, one row per workflow, tagged with the kind of request)
  next_one     after a refusal: the best workflow that was not tried yet for this production
  glb_facts    what a produced .glb really contains (read from the file): vertices, normals, UVs, textures, colours
"""

from __future__ import annotations

import array
import json
import os
import re
import struct
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SKILL = "media.3d"
OUT_3D = {"SaveGLB", "Save3DAdvanced", "SaveGLTF", "Save3D", "SaveMesh", "SaveOBJ"}
OUT_IMAGE = {"SaveImage", "PreviewImage"}
OUT_VIDEO = {"SaveVideo", "VHS_VideoCombine", "SaveAnimatedWEBP", "SaveWEBM"}
TEXTURE_NODES = {"ApplyTextureToMesh", "BakeTextureFromVoxel"}
UV_NODES = {"UnwrapMesh", "RenderUVAtlas", "UVUnwrap"}
COLOUR_NODES = {"PaintMesh"}
NORMAL_NODES = {"BakeNormalMapFromMesh"}
# loader class -> the sub-folders of ComfyUI/models where its files live
MODEL_FOLDERS = {
    "UNETLoader": ("diffusion_models", "unet"),
    "UnetLoaderGGUF": ("unet", "diffusion_models"),
    "CheckpointLoaderSimple": ("checkpoints",),
    "ImageOnlyCheckpointLoader": ("checkpoints",),
    "VAELoader": ("vae",),
    "CLIPLoader": ("text_encoders", "clip"),
    "DualCLIPLoader": ("text_encoders", "clip"),
    "CLIPVisionLoader": ("clip_vision",),
    "LoraLoader": ("loras",),
    "LoraLoaderModelOnly": ("loras",),
    "LoadMoGeModel": ("geometry_estimation",),
    "LoadBackgroundRemovalModel": ("background_removal",),
}
HUMANOID = re.compile(
    r"personnage|perso\b|aventuri|h[eé]ro[iï]ne|heroine|adventurer|visage|character|h[eé]ros|hero\b|guerrier|warrior|chevalier|knight|humain|human\b|elfe|elf\b|mage\b|sorci|"
    r"princess|prince\b|robot|avatar|samoura|pirate|soldat|soldier|ninja|"
    # 23/12: « modélisation 3D complète de cette personne » was tagged « object ». People in French and English, tolerant to the usual
    # typing slips (a doubled letter, a stray sign in the word: « perrsonne », « pers+onne »), accents optional.
    r"p[\W_]?[eé][\W_]?r+[\W_]?s+[\W_]?[o0][\W_]?n+[\W_]?e|\bpersons?\b|\bfemmes?\b|\bhommes?\b|\bfilles?\b|\bgar[cç]ons?\b|"
    r"\b(?:woman|women|man|men|girl|boy)s?\b|\bportrait|corps (?:complet|entier|humain)|(?:full|whole|human)[ -]body",
    re.I,
)


def _comfy_models() -> Path:
    return Path(os.environ.get("USINE_COMFY_DIR", r"<COMFYUI_DIR>")) / "models"


def installed(loader: str, filename: str, root: Path | None = None) -> bool:
    """Is this model file in one of the folders its loader reads? A loader we do not know counts as installed."""
    folders = MODEL_FOLDERS.get(loader)
    if not folders:
        return True
    base = root or _comfy_models()
    return any((base / f / filename).is_file() for f in folders)


def profile_of(name: str, graph: dict[str, Any], models_root: Path | None = None) -> dict[str, Any]:
    """What a workflow does, read from its graph (never from its name, except the word « multiview » that says it needs several views)."""
    nodes = [n for n in graph.values() if isinstance(n, dict) and isinstance(n.get("inputs"), dict)]
    classes = {str(n.get("class_type", "")) for n in nodes}
    loads = [n for n in nodes if n.get("class_type") == "LoadImage"]
    takes = ["image"] if loads else []
    if any("TextEncode" in c or c in ("CLIPTextEncode", "PrimitiveStringMultiline") for c in classes) and not loads:
        takes.append("text")
    if classes & OUT_3D:
        gives = "3d"
    elif classes & OUT_VIDEO:
        gives = "video"
    elif classes & OUT_IMAGE:
        gives = "image"
    else:
        gives = "unknown"
    traits: list[str] = []
    if gives == "3d":
        if classes & TEXTURE_NODES:
            traits += ["textured", "uv", "coloured"]
        else:
            if classes & UV_NODES:
                traits.append("uv")
            if classes & COLOUR_NODES:
                traits.append("coloured")
        if classes & NORMAL_NODES:
            traits.append("normal_map")
        if not ({"coloured", "textured"} & set(traits)):
            traits.append("grey")
    # 26/12 (FIG01, GLB 121 coupe en deux): 3d_pixal3d_multi_views decoupe SON image en 4 quarts (ImageCropV2) : une vue de face seule
    # donne un modele coupe. On le lit dans le graphe (une image chargee, coupee en 2 morceaux ou plus), pas dans le nom seul.
    load_ids = {k for k, n in graph.items() if isinstance(n, dict) and n.get("class_type") == "LoadImage"}
    cuts = sum(1 for n in nodes if str(n.get("class_type", "")).startswith("ImageCrop") and isinstance(n["inputs"].get("image"), list)
               and n["inputs"]["image"] and n["inputs"]["image"][0] in load_ids and str(n.get("class_type")) == "ImageCropV2")
    needs_views = len(loads) > 1 or bool(re.search(r"multi[_ -]?views?", name.lower())) or cuts >= 2
    models, missing = [], []
    for n in nodes:
        ct = str(n.get("class_type", ""))
        if ct not in MODEL_FOLDERS:
            continue
        for k, v in n["inputs"].items():
            if k.endswith("_name") and isinstance(v, str) and v:
                models.append(v)
                if not installed(ct, v, models_root):
                    missing.append(v)
    models, missing = sorted(set(models)), sorted(set(missing))
    p = {
        "gives": gives,
        "takes": takes,
        "traits": traits,
        "needs_several_views": needs_views,
        "models": models,
        "missing_models": missing,
        "available": not missing,
    }
    p["summary"] = (
        f"{'+'.join(takes) or '?'} -> {gives}" + (f" ({', '.join(traits)})" if traits else "")
        + (", needs several views of the object" if needs_views else "")
        + (f"; MISSING models: {', '.join(missing)}" if missing else f"; {len(models)} model file(s) installed")
    )
    return p


# ------------------------------------------------------------------ the journal: what was learnt per kind of request


def request_tags(text: str, has_image: bool) -> list[str]:
    return ["photo" if has_image else "text", "character" if HUMANOID.search(text or "") else "object"]


def history(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows of the skill journal about 3D models: {workflow, ok, tags, detail}."""
    out = []
    for r in rows:
        if r.get("skill") != SKILL:
            continue
        head, _, _ = str(r.get("goal") or "").partition("|")
        detail = str(r.get("detail", ""))
        out.append({"workflow": r.get("component"), "ok": bool(r.get("ok")), "tags": [t for t in head.split(",") if t],
                    "detail": detail, "at": r.get("at", ""), "facts": _parse_facts(detail),
                    "constraint_only": (not r.get("ok")) and (bool(_BUDGET.search(detail)) or _only_paperwork(detail))})
    return out


# 24/12: a refusal for a budget written in THAT request ("the model exceeds the limit of 5000 triangles", asked for a game asset) says nothing
# about the engine on other requests: it is kept in the journal but does not count against the workflow (a dense mesh is normal for print).
_BUDGET = re.compile(r"limite de [\d\s.,]+ triangles|d[e\u00e9]passe[^.;]{0,50}triangles|exceeds[^.;]{0,40}triangles|trop lourd|too heavy|too many (?:triangles|polygons)", re.I)
# 26/12: a refusal that only says a NAMED FILE is missing (esquisses.png, README...) is about the delivery, not about the 3D model: it must not count
# against the workflow (FIG05/FIG10: 18 of 20 Trellis2 refusals were of that kind, so the journal could not tell good from bad models).
_PAPERWORK = re.compile(r"livrable demand|named deliverable|deliverable .{0,30}(?:absent|missing)|README|manquant", re.I)


def _only_paperwork(detail: str) -> bool:
    parts = [p.strip() for p in re.split(r"[;\n]", detail or "") if p.strip()]
    return bool(parts) and all(_PAPERWORK.search(p) for p in parts)


def sheet_preferred(rows: list[dict[str, Any]], sheet: str, single: str) -> tuple[bool, str]:
    """Learnt choice between the 4-view-sheet route and the single-image route for a 3D model, from the journal.
    Starting knowledge (the owner, 26/12: Pixal3D multi-views beat Trellis2 on the same subjects) counts as one accepted model for the sheet
    route; every real verdict about the MODEL counts after it (refusals about missing named files do not). A route with fewer than two real
    verdicts is tried again before it is judged."""
    def stats(name: str) -> tuple[int, int]:
        mine = [r for r in rows if r.get("workflow") == name and not r.get("constraint_only")]
        return sum(1 for r in mine if r.get("ok")), len(mine)
    ok_s, n_s = stats(sheet)
    ok_1, n_1 = stats(single)
    if n_s < 2:
        return True, f"the sheet route has {n_s} real verdict(s): tried again before being judged"
    score_s, score_1 = (ok_s + 1) / (n_s + 2), (ok_1 + 0.5) / (n_1 + 2)
    return score_s >= score_1, f"sheet {ok_s}/{n_s} vs single image {ok_1}/{n_1}"


# 24/12: for a model made to be printed (resin figurine), colour and texture are not defects: the file is judged on what a print needs
PRINT_USE = re.compile(r"imprim|printable|\bprint|r[e\u00e9]sine|resin|\bstl\b|\b3mf\b|garage kit", re.I)


FACTS_KEYS = ("tex", "uv", "col", "nor")


def _facts_code(f: dict[str, Any] | None) -> str:
    """What the file really contained, in the first characters of the journal's detail (« F:tex=1;uv=1;col=1;nor=0;tri=12000| »)."""
    if not f:
        return ""
    flags = {"tex": f.get("base_colour_texture"), "uv": f.get("uv"), "col": f.get("vertex_colours"), "nor": f.get("normals")}
    return "F:" + ";".join(f"{k}={int(bool(v))}" for k, v in flags.items()) + f";tri={int(f.get('triangles') or 0)}|"


def _parse_facts(detail: str) -> dict[str, Any]:
    if not detail.startswith("F:"):
        return {}
    code, _, _ = detail[2:].partition("|")
    out: dict[str, Any] = {}
    for part in code.split(";"):
        k, _, v = part.partition("=")
        if k in FACTS_KEYS or k == "tri":
            try:
                out[k] = int(v)
            except ValueError:
                pass
    return out


def measured_score(f: dict[str, Any], colour_matters: bool = True) -> float:
    """The same scale as the traits read from the graph, but from what the produced file really contains."""
    colour = f.get("tex", 0) or f.get("col", 0)
    if not colour_matters:
        return 1.0 * bool(f.get("uv")) + 0.5 * bool(f.get("nor"))
    return 3.0 * bool(f.get("tex")) + 2.0 * bool(colour) + 1.0 * bool(f.get("uv")) + 0.5 * bool(f.get("nor")) - 2.0 * (not colour)


def learn(home: str | Path, workflow: str, ok: bool, tags: list[str], title: str, detail: str = "", facts: dict[str, Any] | None = None) -> None:
    from . import skills

    skills.remember(home, SKILL, workflow, ok, _facts_code(facts) + detail[:260], f"{','.join(tags)}|{title}")


# 23/12 (the owner): « Hunyuan n'est vraiment efficace que pour l'organique simple, pas pour les personnes complètes sur photo (pour le
# moment). L'usine peut essayer, mais elle doit finir par se rendre compte que ça ne va pas. » No ban: a starting piece of knowledge,
# worth `weight` verdicts, written as the OLDEST lines of the journal for the workflows whose name starts with `workflow`. It only
# speaks about requests of that kind (tags included in `tags`), so simple organic subjects are not touched; real verdicts weigh more
# and more through RECENCY, and a real success on that kind of request lifts the workflow back. Revise or empty this list freely.
PRIORS: list[dict[str, Any]] = [
    {"workflow": "3d_hunyuan", "tags": ["photo", "character"], "ok": False, "weight": 2, "source": "the owner, 23/12",
     "note": "savoir de départ (the owner, 23/12) : efficace pour l'organique simple, faible sur une personne complète photographiée"},
]


# 24/12 (the owner): the factory never excludes an engine on licence grounds: that is the job of the tool that makes it available.
# A verdict dated BEFORE the last change of the workflow's own file judges an older version of the graph (Hunyuan 3D 2.1 ran with
# guidance 20 instead of 5 and put a slab over the head of its figures; corrected 24/12): it keeps a small share of its weight.
# What the produced files really contained (the measures) stays valid: it describes the file, not the graph that made it.
STALE_VERDICT_WEIGHT = 0.25


def _changed_at(w: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromtimestamp(Path(str(w["file"])).stat().st_mtime, UTC)
    except (KeyError, OSError, ValueError, TypeError):
        return None


def _stale(r: dict[str, Any], changed_at: datetime | None) -> bool:
    if changed_at is None or not r.get("at"):
        return False
    try:
        at = datetime.fromisoformat(str(r["at"]).replace("Z", "+00:00"))
    except ValueError:
        return False
    return (at if at.tzinfo else at.replace(tzinfo=UTC)) < changed_at


def priors_for(workflow: str, tags: list[str]) -> list[dict[str, Any]]:
    """The starting knowledge that speaks about this workflow on this kind of request."""
    return [p for p in PRIORS if str(workflow).lower().startswith(p["workflow"].lower()) and set(tags) <= set(p["tags"])]


EVIDENCE_CAP = 6  # verdicts that count in full
RECENCY = 0.85  # each older verdict weighs this much less than the next one: a new model in 3 months overtakes the old habits


def _experience(rows: list[dict[str, Any]], workflow: str, tags: list[str], changed_at: datetime | None = None) -> tuple[float, list[str]]:
    """+2 / -3 for a verdict on the same kind of request, +0.5 / -1 for another kind; the newest verdicts weigh the most."""
    mine = [r for r in rows if r["workflow"] == workflow and not r.get("constraint_only")]
    priors = priors_for(workflow, tags)
    first = [{"workflow": workflow, "ok": p["ok"], "tags": p["tags"], "prior": True} for p in priors for _ in range(int(p.get("weight", 1)))]
    mine = first + mine  # the oldest lines of the journal
    score, mass, notes, weight = 0.0, 0.0, [], 0.0
    for age, r in enumerate(reversed(mine)):
        same = set(tags) <= set(r["tags"])
        share = STALE_VERDICT_WEIGHT if _stale(r, changed_at) else 1.0
        score += share * (RECENCY**age) * ((2.0 if r["ok"] else -3.0) if same else (0.5 if r["ok"] else -1.0))
        mass += share * RECENCY**age
        weight += share
        if not r.get("prior"):
            notes.append(("accepted" if r["ok"] else "refused") + (" on a similar request" if same else ""))
    # the total weight of the evidence stays the number of verdicts; only its split between old and new changes
    # 24/12: the weight of the evidence saturates. A workflow tried 25 times (mostly refused by the judge on fidelity) was ranked far
    # below one tried twice, whatever the files it made really contained; the average verdict counts, up to EVIDENCE_CAP of them.
    return (score * min(weight, EVIDENCE_CAP) / mass if mass else 0.0), [*(p["note"] for p in priors), *reversed(notes[:4])]


def _measured(rows: list[dict[str, Any]], workflow: str, colour_matters: bool = True) -> tuple[float | None, int]:
    """Average of what the last 3 produced files really contained, and how many files were measured."""
    seen = [measured_score(r["facts"], colour_matters) for r in rows if r["workflow"] == workflow and r.get("facts")]
    last = seen[-3:]
    return (sum(last) / len(last) if last else None), len(seen)


def rank(
    workflows: list[dict[str, Any]],
    request: str = "",
    has_image: bool = False,
    rows: list[dict[str, Any]] | None = None,
    exclude: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The usable single-image 3D workflows for this request, best first: [{"workflow": dict, "score": float, "why": str}].
    A workflow whose models are missing is never offered. A workflow needing several views (a 2x2 sheet, a front+back pair)
    is not offered here at all: it is never a reference for one image; lines._multiview_workflow prepares its sheet first."""
    rows = history(rows or []) if rows and "workflow" not in rows[0] else (rows or [])
    tags = request_tags(request, has_image)
    out = []
    for w in workflows:
        p = w.get("profile") or {"gives": "3d" if str(w.get("name", "")).lower().startswith("3d") else "unknown", "traits": [], "available": True}
        if p["gives"] != "3d" or not p.get("available", True) or w["name"] in (exclude or set()):
            continue
        if p.get("needs_several_views"):
            continue  # 26/12: never a single-image workflow; _multiview_workflow adds the 4-view sheet before it
        if not any(f.get("node") == "LoadImage" and str(f.get("key", "")).endswith(".image") for f in w.get("fields") or []):
            continue
        t = set(p.get("traits") or [])
        # what the graph's node names suggest is only a first guess (a texturing node the code does not know looks grey); every
        # produced file that was measured replaces it little by little
        colour_matters = not PRINT_USE.search(request or "")
        guess = (3.0 * ("textured" in t) + 2.0 * ("coloured" in t) - 2.0 * ("grey" in t) if colour_matters else 0.0) + 1.0 * ("uv" in t) + 0.5 * ("normal_map" in t)
        real, n_real = _measured(rows, w["name"], colour_matters)
        score = guess if real is None else (guess / (1 + n_real) + real * n_real / (1 + n_real))
        exp, notes = _experience(rows, w["name"], tags, _changed_at(w))
        why = ", ".join([*sorted(t), *notes]) or "no information"
        if real is not None:
            why += f", measured on {n_real} file(s)"
        out.append({"workflow": w, "score": score + exp, "why": why})
    return sorted(out, key=lambda x: (-x["score"], x["workflow"]["name"]))


def best(workflows: list[dict[str, Any]], request: str = "", has_image: bool = False, rows: list[dict[str, Any]] | None = None,
         exclude: set[str] | None = None) -> dict[str, Any] | None:
    r = rank(workflows, request, has_image, rows, exclude)
    return r[0] if r else None


def _age_days(at: str, now: datetime | None = None) -> float:
    try:
        then = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return 9999.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return ((now or datetime.now(UTC)) - then).total_seconds() / 86400


def trials_needed(
    workflows: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    tags: list[str],
    min_trials: int = 3,
    stale_days: float = 30.0,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """18/12 (the owner: « qu'elle bosse toute une nuit sur des modèles pour dire : c'est celui-ci le meilleur »): the workflows the
    factory has not seen enough of to conclude, most urgent first. Nothing here prefers a workflow: a NEW one (never judged), one
    with fewer than `min_trials` verdicts on this kind of request, and one whose last verdict is old (the model may have been
    updated, or a rival may have appeared) are all tried again, whoever is the current favourite."""
    rows = history(rows) if rows and "workflow" not in rows[0] else rows
    out = []
    for w in workflows:
        p = w.get("profile") or {}
        if p.get("gives") != "3d" or not p.get("available", True) or p.get("needs_several_views"):
            continue
        if not any(f.get("node") == "LoadImage" and str(f.get("key", "")).endswith(".image") for f in w.get("fields") or []):
            continue
        mine = [r for r in rows if r["workflow"] == w["name"]]
        same = [r for r in mine if set(tags) <= set(r["tags"])]
        newest = min((_age_days(r.get("at", ""), now) for r in mine), default=None)
        if not mine:
            out.append({"workflow": w, "reason": "nouveau : jamais jugé", "rank": 0, "trials": 0})
        elif len(same) < min_trials:
            out.append({"workflow": w, "reason": f"{len(same)} verdict(s) sur ce genre de demande, {min_trials} voulus", "rank": 1, "trials": len(same)})
        elif newest is not None and newest > stale_days:
            out.append({"workflow": w, "reason": f"dernier verdict il y a {int(newest)} jours : à revérifier", "rank": 2, "trials": len(same)})
    return sorted(out, key=lambda x: (x["rank"], x["trials"], x["workflow"]["name"]))


def standings(workflows: list[dict[str, Any]], rows: list[dict[str, Any]], tags: list[str]) -> list[dict[str, Any]]:
    """What the factory has concluded so far for this kind of request, best first (the page shows it)."""
    rows = history(rows) if rows and "workflow" not in rows[0] else rows
    ranked = rank(workflows, " ".join(tags) if "character" in tags else "", "photo" in tags, rows)
    out = []
    for r in ranked:
        name = r["workflow"]["name"]
        mine = [x for x in rows if x["workflow"] == name]
        same = [x for x in mine if set(tags) <= set(x["tags"])]
        real, n_real = _measured(rows, name)
        out.append({"workflow": name, "title": r["workflow"].get("title", name), "score": round(r["score"], 2), "why": r["why"],
                    "verdicts": len(mine), "similar": len(same), "accepted": sum(1 for x in same if x["ok"]), "measured_files": n_real,
                    "measured_score": None if real is None else round(real, 2)})
    return out


def catalogue(workflows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the factory knows about its workflows (for the skills page): who gives what, and what is installed."""
    out = []
    for w in workflows:
        p = w.get("profile") or {}
        out.append({"name": w["name"], "title": w.get("title", ""), "gives": p.get("gives", "?"), "traits": p.get("traits", []),
                    "available": p.get("available", True), "missing_models": p.get("missing_models", []), "summary": p.get("summary", "")})
    return out


# ------------------------------------------------------------------ what a produced .glb contains


def glb_facts(path: str | Path) -> dict[str, Any]:
    """Counts read from the file itself (the JSON chunk of the glb), so a grey mesh without UVs is seen as such by the experts."""
    try:
        d = Path(path).read_bytes()
        n = struct.unpack("<I", d[12:16])[0]
        j = json.loads(d[20 : 20 + n])
    except (OSError, ValueError, struct.error):
        return {}
    prims = [p for m in j.get("meshes", []) for p in m.get("primitives", [])]
    acc = j.get("accessors", [])
    verts = sum(acc[p["attributes"]["POSITION"]]["count"] for p in prims if "POSITION" in p.get("attributes", {}))
    tris = sum(acc[p["indices"]]["count"] // 3 for p in prims if "indices" in p)
    attrs = {k for p in prims for k in p.get("attributes", {})}
    textured = any("baseColorTexture" in m.get("pbrMetallicRoughness", {}) for m in j.get("materials", []))
    return {
        "size_kb": len(d) // 1024,
        "vertices": verts,
        "triangles": tris,
        "normals": "NORMAL" in attrs,
        "uv": "TEXCOORD_0" in attrs,
        "vertex_colours": "COLOR_0" in attrs,
        "textures": len(j.get("images", [])),
        "base_colour_texture": textured,
        "rigged": bool(j.get("skins")),
    }


_GLB_GROUPS_CACHE: dict[tuple[str, int, int], list[dict[str, Any]]] = {}


def _uf_find(parent: list[int], x: int) -> int:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def _glb_chunks(data: bytes) -> tuple[dict[str, Any], bytes]:
    """The JSON description and the BIN chunk of a GLB (indices and vertex buffers)."""
    if len(data) < 20 or data[:4] != b"glTF":
        return {}, b""
    n = struct.unpack("<I", data[12:16])[0]
    j = json.loads(data[20 : 20 + n])
    off = 20 + ((n + 3) // 4) * 4
    if off + 8 > len(data):
        return j, b""
    length, kind = struct.unpack("<II", data[off : off + 8])
    if kind != 0x004E4942:  # 'BIN\0'
        return j, b""
    return j, data[off + 8 : off + 8 + length]


def _glb_accessor(j: dict[str, Any], binary: bytes, index: int) -> tuple[array.array, int, int]:
    """Read one numeric accessor (positions or indices) from the BIN chunk."""
    a = j["accessors"][index]
    bv = j["bufferViews"][a["bufferView"]]
    code = {5121: "B", 5123: "H", 5125: "I", 5126: "f"}[a["componentType"]]
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
    item_size = array.array(code).itemsize
    start = int(bv.get("byteOffset", 0)) + int(a.get("byteOffset", 0))
    stride = int(bv.get("byteStride") or item_size * width)
    out = array.array(code)
    if stride == item_size * width:
        out.frombytes(binary[start : start + int(a["count"]) * stride])
    else:
        for k in range(int(a["count"])):
            p = start + k * stride
            out.frombytes(binary[p : p + item_size * width])
    return out, int(a["count"]), width


def glb_object_groups(path: str | Path) -> list[dict[str, Any]]:
    """Large separate solid groups found in a GLB, independent of its node/mesh count.

    22/12 (ticket): the image-to-3D workflow received a 2x2 sheet of four golem views and produced one GLB
    whose single mesh contained four golems. `meshes == 1` and `nodes == 1` hid it: the file has 1250 tiny mesh islands
    (marching-cubes style) grouped as four large solids. Boxes of touching islands are merged, then only groups carrying a
    significant share of the vertices are reported. Never raises: a model file that cannot be read simply has no groups.
    """
    try:
        stat = os.stat(path)
        key = (str(Path(path).resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return []
    if key in _GLB_GROUPS_CACHE:
        return _GLB_GROUPS_CACHE[key]
    try:
        j, binary = _glb_chunks(Path(path).read_bytes())
        if not binary:
            return []
        prims = [p for m in j.get("meshes", []) for p in m.get("primitives", [])]
        if not prims:
            return []
        boxes: list[list[float]] = []  # [minx,miny,minz,maxx,maxy,maxz,vertices]
        for prim in prims:
            attrs = prim.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            pos, count, width = _glb_accessor(j, binary, attrs["POSITION"])
            if width != 3 or not count:
                continue
            if prim.get("indices") is not None:
                indices, nidx, _ = _glb_accessor(j, binary, prim["indices"])
            else:
                indices, nidx = array.array("I", range(count)), count
            parent = list(range(count))

            for k in range(0, nidx - 2, 3):
                a, b, c = _uf_find(parent, indices[k]), _uf_find(parent, indices[k + 1]), _uf_find(parent, indices[k + 2])
                if a != b:
                    parent[b] = a
                a = _uf_find(parent, a)
                c = _uf_find(parent, c)
                if a != c:
                    parent[c] = a
            for i in range(count):
                parent[i] = _uf_find(parent, i)
            local: dict[int, list[float]] = {}
            for i in range(count):
                r = parent[i]
                x, y, z = pos[3 * i], pos[3 * i + 1], pos[3 * i + 2]
                box = local.get(r)
                if box is None:
                    local[r] = [x, x, y, y, z, z, 1.0]
                else:
                    if x < box[0]:
                        box[0] = x
                    if x > box[1]:
                        box[1] = x
                    if y < box[2]:
                        box[2] = y
                    if y > box[3]:
                        box[3] = y
                    if z < box[4]:
                        box[4] = z
                    if z > box[5]:
                        box[5] = z
                    box[6] += 1
            boxes.extend([b[0], b[2], b[4], b[1], b[3], b[5], b[6]] for b in local.values())
        if not boxes:
            return []
        # Merge the islands whose bounding boxes nearly touch: marching-cubes meshes are split into hundreds of tiny pieces.
        all_x = [b[0] for b in boxes] + [b[3] for b in boxes]
        all_y = [b[1] for b in boxes] + [b[4] for b in boxes]
        all_z = [b[2] for b in boxes] + [b[5] for b in boxes]
        extent = max(max(all_x) - min(all_x), max(all_y) - min(all_y), max(all_z) - min(all_z), 1e-9)
        pad = extent * 0.01
        boxes.sort(key=lambda b: b[0])
        parent2 = list(range(len(boxes)))

        for i, a in enumerate(boxes):
            for jj in range(i + 1, len(boxes)):
                b = boxes[jj]
                if b[0] > a[3] + pad:
                    break
                if b[1] > a[4] + pad or b[4] < a[1] - pad or b[2] > a[5] + pad or b[5] < a[2] - pad:
                    continue
                ra, rb = _uf_find(parent2, i), _uf_find(parent2, jj)
                if ra != rb:
                    parent2[rb] = ra
        merged: dict[int, list[float]] = {}
        for i, b in enumerate(boxes):
            r = _uf_find(parent2, i)
            cur = merged.get(r)
            if cur is None:
                merged[r] = list(b)
            else:
                cur[0], cur[1], cur[2] = min(cur[0], b[0]), min(cur[1], b[1]), min(cur[2], b[2])
                cur[3], cur[4], cur[5] = max(cur[3], b[3]), max(cur[4], b[4]), max(cur[5], b[5])
                cur[6] += b[6]
        total = sum(float(b[6]) for b in merged.values()) or 1.0
        groups = []
        for b in merged.values():
            if b[6] < total * 0.03:  # dust, stray vertices: not a solid object
                continue
            size = [b[3] - b[0], b[4] - b[1], b[5] - b[2]]
            groups.append({"vertices": int(b[6]), "bbox": b[:6], "size": size, "diagonal": sum(x * x for x in size) ** 0.5})
        groups.sort(key=lambda g: -g["vertices"])
        _GLB_GROUPS_CACHE[key] = groups
        return groups
    except Exception:
        return []


def blender_exe() -> str | None:
    """Blender as the studio finds it (BLENDER env var, else the newest install under Program Files)."""
    import glob

    found = os.environ.get("BLENDER") or next(iter(sorted(glob.glob(r"C:\\Program Files\\Blender Foundation\\Blender *\\blender.exe"), reverse=True)), None)
    return found if found and os.path.isfile(found) else None


def preview(glb: str | Path, out_png: str | Path, angles: str = "0,90,180,270", timeout: int = 240) -> Path | None:
    """The studio's own renderer (projets/3d/apercu_glb.py, run by Blender): four angles side by side. None when it cannot run."""
    import subprocess

    from .builtins import video as V

    script = Path(V.STUDIO_ROOT) / "projets" / "3d" / "apercu_glb.py"
    exe = blender_exe()
    if not exe or not script.is_file():
        return None
    try:
        subprocess.run([exe, "-b", "--factory-startup", "-P", str(script), "--", str(glb), str(out_png), angles],
                       env={**os.environ, "RES": "384"}, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out_png) if Path(out_png).is_file() else None


def closeups(glb: str | Path, out_png: str | Path, timeout: int = 300, clay: bool = False) -> Path | None:
    """Close-ups of a figure on ONE sheet (rows: lower body from 5 angles, torso and arms from 4, head from 3), made with Blender.

    24/12 (FIG01 v2): three shoes were invisible on the reduced four-angle sheet. Counting legs, feet, arms, hands and heads needs
    big pictures of each part seen from the side and from behind. None when it cannot run.
    clay=True (26/12): same sheet in plain grey, to judge the SHAPE (holes, torn hair, fused parts) apart from the paint."""
    import subprocess
    import tempfile

    exe = blender_exe()
    job = Path(__file__).with_name("closeups_job.py")
    if not exe or not job.is_file():
        return None
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        prefix = str(Path(tmp) / "c")
        try:
            subprocess.run([exe, "-b", "--factory-startup", "-P", str(job), "--", str(glb), prefix, *(["clay"] if clay else [])],
                           capture_output=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return None
        rows = []
        for name in ("low", "mid", "head", "chin"):
            row = [Path(f"{prefix}_{name}_{i}.png") for i in range(5)]
            row = [Image.open(p).convert("RGB") for p in row if p.is_file()]
            if row:
                rows.append((name, row))
        if not rows:
            return None
        size = rows[0][1][0].size[0]
        sheet = Image.new("RGB", (size * 5, size * len(rows)), (240, 240, 241))
        for r, (name, row) in enumerate(rows):
            for c, im in enumerate(row):
                sheet.paste(im, (c * size, r * size))
                ImageDraw.Draw(sheet).text((c * size + 6, r * size + 4), f"{name} {c + 1}", fill=(200, 0, 0))
        sheet.save(out_png)
    return Path(out_png) if Path(out_png).is_file() else None


def facts_text(name: str, f: dict[str, Any]) -> str:
    if not f:
        return ""
    colour = "base colour texture" if f["base_colour_texture"] else ("vertex colours" if f["vertex_colours"] else "NO colour (plain grey material)")
    return (
        f"3D MODEL {name}: {f['triangles']} triangles, {f['vertices']} vertices, {colour}, "
        f"{'UV map' if f['uv'] else 'NO UV map'}, {f['textures']} texture image(s), {'normals' if f['normals'] else 'NO normals'}, "
        f"{'rigged' if f['rigged'] else 'not rigged'}, {f['size_kb']} KB."
    )
