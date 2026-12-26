"""Production lines: which line of the factory makes what a request asks (15/12, the owner: « je veux être sûr que si j'envoie une
demande à l'usine, elle choisira le bon flux ComfyUI… que le moteur soit assez malin pour choisir la bonne ligne de production »).

The choice is made BEFORE any model call, from the words of the request and the attached files, so it is the same every time,
it can be checked without producing anything (`usine route "<demande>"`), and it still works while the GPU is busy:
  video          a video, a clip, a film, an animation of N seconds/minutes                    -> recipe short-video (Wan 2.2)
  animate-image  an attached image to set in motion (« anime cette image »)                   -> media.video from that image
  model-3d       a 3D model / a figurine / something to print, from an attached image or not  -> the owner's 3D workflow
                 (none attached: first an image of the object on a plain background, then the 3D workflow on it)
  image-edit     an attached image to change (retouche, enlève, ajoute, change le fond…)      -> media.image with that image
  image          an image, an illustration, a drawing, a poster, a logo…                      -> recipe image (Qwen Image)
  workflow       one of the owner's workflows named in the request (by its name or display name) -> that workflow
  cards          new cards / an expansion for a card game                                     -> recipe card-game-expansion
  data-app       a CSV attached and a program / report / dashboard asked                      -> recipe python-data-app
  code           anything about the software itself (bouton, onglet, bug, corrige, page…)     -> the planner model composes it
Media lines are sure: planned here, the model is not asked. Cards, data-app and code need a written specification: the planner
model writes it, told which line the rules chose.
A request that matches nothing, or two media lines equally, goes to the planner model with the candidates named (sure=False).
Workflows that call a paid online service (MiniMax…) are only used when the request names them.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")



def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[’`]", "'", t)


def _any(patterns: tuple[str, ...], t: str) -> list[str]:
    """The words of the request that matched (as written, without accents)."""
    out = []
    for p in patterns:
        m = re.search(p, t)
        if m:
            out.append(m.group(0).strip())
    return out


# words are matched on the lowercased text without accents
CODE = (
    r"\bbouton",
    r"\bonglet",
    r"\bbug",
    r"\bcorrige",
    r"\bfonction(nalite)?\b",
    r"\bscript\b",
    r"\bcode\b",
    r"\bapi\b",
    r"\bpage\b",
    r"\becran\b",
    r"\binterface\b",
    r"\bdans (le|l') ?(studio|appli|application|site|usine|tableau de bord)",
    r"\btests?\b",
    r"\brefactor",
    r"\bcomposant\b",
    r"\bbackend|frontend\b",
)
VIDEO = (
    r"\bvideos?\b",
    r"\bclips?\b",
    # 23/12 (banc d'essai): « éclairage de film » / « film lighting » is a lighting style, not a request for a video.
    r"(?<!eclairage de )(?<!lumiere de )(?<!style )\bfilms?\b(?!\s+lighting)",
    r"\bcourt[- ]?metrage",
    r"\bmp4\b",
    r"\bgif anime",
)
# 23/12 (banc d'essai): a duration (« 12 secondes ») is a modifier, never a content word — an audio or animation
# request that only names a duration must not be forced onto the video line. The real video words above decide.
VIDEO_WEAK = (r"\bdessin anime\b", r"\banimations?\b")  # also a style of still image: yields to « une image »
# 23/12 (B02A01): « animation 2D ... Livrer : une page HTML, un GIF animé, un PNG, un README » is a web page made of SVG/CSS/JS, not
# a video of the AI video line (which delivered one MP4 and none of the listed files). Files a browser opens are code.
WEB_DELIVERABLE = (r"\bsvg\b", r"\bpages? html\b", r"\bfichiers? html\b", r"\bhtml autonome\b", r"\bcanvas\b", r"\bcss\b", r"\bjavascript\b")
STRONG_VIDEO = tuple(p for p in VIDEO if "gif" not in p)  # a « gif animé » next to a page is one more file of the page
ANIMATE_VERB = (
    # 22/12: « style animé » / « dessin animé » is an adjective, not the imperative « anime cette image »: matching it sent
    # a request for an anime-style fight to the direct photo animation line (one 5 s shot of the untouched photo).
    r"(?<!style )(?<!dessin )\banim(e|er|ez)\b(?!\s+style)",
    r"\bfai[st] (le |la |les )?bouger",
    r"\bmets? en mouvement",
    r"\bdonne vie",
)
MODEL_3D = (
    r"\b3d\b",
    r"\bfigurines?\b",
    r"\bmodeles? 3d",
    r"\bobjet 3d",
    r"\bimpression 3d",
    r"\ba imprimer\b",
    r"\bimprimable",
    r"\bglb\b",
    r"\bstl\b",
    r"\bsculpture",
    r"\bmaquette\b",
    r"\bmesh\b",
)
ANIME_STYLE = (
    r"\banime\b",
    r"\bmanga\b",
    r"\bchibi\b",
    r"\btoon\b",
    r"\bdessin anime",
    r"\bstyle anime",
    r"\bmode anime",
    r"\bcartoon\b",
)

EDIT = (
    r"\bretouch",
    r"\bmodifi",
    r"\bchange",
    r"\benleve",
    r"\bretire",
    r"\befface",
    r"\bajoute",
    r"\bremplace",
    r"\btransforme",
    r"\bmets?\b",
    r"\bcolori",
    r"\bfond\b",
    r"\brecadre",
    r"\bameliore",
    r"\bdans (le|un) style",
    r"\bversion\b",
    # 22/12: « celui avec le manteau marron » describes a person in the photo, it does not ask to edit the photo.
    # A bare « avec … » is not an edit verb; the real edit/generation verbs above (or a word like image/photo) decide.
)
IMAGE = (
    r"\bimages?\b",
    r"\billustrations?\b",
    r"\bdessins?\b",
    r"\bphotos?\b",
    r"\baffiches?\b",
    r"\bposters?\b",
    r"\bportraits?\b",
    r"\blogos?\b",
    r"\bvisuels?\b",
    r"\bfond d'ecran",
    r"\bwallpaper",
    r"\bconcept art",
    r"\bicones?\b",
    r"\bpeinture",
    r"\bcroquis",
    r"\bjaquette",
    r"\bcouverture",
    r"\bbanniere",
    r"\bsprites?\b",
    r"\bpicture",
    r"\bdraw",
    r"\bcarte de (visite|membre|fidelite|identite)\b",
)
# several kinds of content about one subject, gathered together: its own recipe
KIT = (r"\bkit de (presentation|lancement|communication)\b",)
# 24/12 (the owner: « a partir d'une photo, une scene complete dans plusieurs styles »): the whole scene of a photo, not one model of it.
SCENE_PHOTO = (r"\bscenes? (complete|entiere)s?\b", r"\bscenes? (a partir|depuis) (de |d'|des? )?(la |une |cette |ma )?photo", r"\bphoto\b.{0,60}\bplusieurs styles\b")
# 23/12 (banc d'essai): « carte de visite » is a print item, not a card-game card.
CARDS = (r"\bcartes?\b(?!\s+de\s+(visite|membre|fidelite|identite))", r"\bextension\b", r"\bserie de cartes", r"\bdeck\b")
DATA = (r"\brapport\b", r"\btableau de bord\b", r"\bprogramme\b", r"\banalyse\b", r"\bstatistiques?\b", r"\bgraphiques?\b")


GEN_IMAGES = r"\b(genere|generer|generez|cree|creer|produis|produire|fais|dessine|realise|generate|create|make)\b[^.\n]{0,60}\bimages?\b"
IMAGES_THEN = r"\b(puis|ensuite|apres|then|une de ces|l'une de ces|ces images|ces illustrations|a partir de ces|servi\w* de base|de base)\b"
FULL_BODY = r"plein pied|en entier|full body|corps entier|en pied|tout le corps|debout|standing"
NUMBER_WORDS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6}


def images_first(t: str) -> int:
    """18/12 (the owner, ticket): « génère 3 images … puis une modélisation 3D d'une de ces images » asks for the pictures
    FIRST, they are the base of what follows. How many pictures the request asks for (0 when it does not ask for any first).
    The text is already lowercased without accents."""
    if not (re.search(GEN_IMAGES, t) and re.search(IMAGES_THEN, t)):
        return 0
    m = re.search(r"\b(\d+|un|une|deux|trois|quatre|cinq|six)\s+(?:[\w'-]+\s+){0,2}images?\b", t)
    if not m:
        return 1
    return max(1, min(6, int(m.group(1)) if m.group(1).isdigit() else NUMBER_WORDS[m.group(1)]))


SEVERAL_RESULTS = (
    r"\b([2-9]|[1-9]\d+|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|douze)\s+(?:[\w'-]+\s+){0,3}"
    r"(?:images?|png|portraits?|icones?|variantes?|visuels?|decors?|illustrations?)\b|\b(?:chaque|toutes les|nommees exactement)\b"
)


def asks_several(t: str, imgs: list) -> bool:
    """24/12 (ticket, game portraits): the one-picture retouch line took the FIRST of seven attached references and
    produced a single image, named after the tool (« Retoucher l'image jointe (Qwen Image Edit) »), which was drawn as text.
    A request with several pictures attached, or asking for several results, is not a single retouch: the planner decides.
    The text is already lowercased without accents."""
    return len(imgs) > 1 or bool(re.search(SEVERAL_RESULTS, t))


CAD_PART = (
    r"\bequerres?\b",
    r"\bboit(?:e|es|ier|iers)\b",
    r"\bcuve\b",
    r"\bcouvercle",
    r"\bbrides?\b",
    r"\bentretoises?\b",
    r"\bsupports? (?:d|de|pour|en)\b",
    r"\bpieces? mecaniques?",
    r"\btrous? de vis",
    r"\bopenscad\b",
    r"\bscad\b",
    r"\bparametri",
    r"\brepar\w* (?:ce|ces|le|la|ma|mon) (?:fichier|maillage|mesh|modele)",
)
MESH_FILES = (".stl", ".scad", ".3mf", ".obj", ".ply")


def _is_cad(t: str, attachments: list[dict[str, Any]]) -> bool:
    """Exact dimensions on a mechanical object, or a CAD/mesh file attached (a .glb only when asked to check or repair it)."""
    names = [str(a.get("name", "")).lower() for a in attachments]
    if any(n.endswith(MESH_FILES) for n in names):
        return True
    if any(n.endswith((".glb", ".gltf")) for n in names) and re.search(r"\betanche|\brepar|\bverifi|\bcontrol", t):
        return True
    return bool(_any(CAD_PART, t)) and bool(re.search(r"\d\s*(?:mm|millimetre)", t))


@dataclass
class Route:
    line: str  # video, animate-image, model-3d, image-edit, image, workflow, cards, data-app, code, scene, unknown
    label: str  # what the owner reads
    sure: bool  # True: the factory plans it without asking the model which line
    recipe: str = ""  # recipe id, or "" for tasks given here / composed by the model
    tasks: list[dict[str, Any]] = field(default_factory=list)  # symbolic tasks when there is no recipe
    workflow: str = ""
    why: str = ""
    candidates: list[str] = field(default_factory=list)

    def summary(self) -> str:
        s = self.label + (f" (workflow {self.workflow})" if self.workflow else "")
        return s + (f" ; raison : {self.why}" if self.why else "")


def _images(attachments: list[dict[str, Any]]) -> list[int]:
    out = []
    for i, a in enumerate(attachments):
        name = str(a.get("name") or a.get("path") or "").lower()
        if name.endswith(IMAGE_EXT) or str(a.get("mime") or "").startswith("image/"):
            out.append(i)
    return out


def _csv(attachments: list[dict[str, Any]]) -> bool:
    return any(str(a.get("name") or a.get("path") or "").lower().endswith((".csv", ".xlsx", ".tsv")) for a in attachments)


def named_workflow(t: str, workflows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A workflow named in the request, by its file name (underscores or spaces) or its display name."""
    best = None
    for w in workflows:
        keys = {norm(w["name"]), norm(w["name"]).replace("_", " "), norm(w.get("title") or "")}
        for k in keys:
            if len(k) >= 6 and k in t and (best is None or len(k) > best[0]):
                best = (len(k), w)
    return best[1] if best else None


def first_load_image(w: dict[str, Any]) -> str | None:
    return next((f["key"] for f in w.get("fields") or [] if f.get("node") == "LoadImage" and f["key"].endswith(".image")), None)


def _workflow_3d(
    workflows: list[dict[str, Any]], request: str = "", has_image: bool = False, rows: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """17/12 (owner): the 3D modeler agent chooses, from what each workflow does (its profile, read from its graph), what is
    installed and what the journal says about earlier results. No workflow is named here."""
    from . import modeler

    pick = modeler.best([w for w in workflows if first_load_image(w)], request, has_image, rows)
    if pick:
        return pick["workflow"]
    return next((w for w in workflows if norm(w["name"]).startswith("3d") and first_load_image(w)
                 and not (w.get("profile") or {}).get("needs_several_views")), None)


SHEET_4VIEW_PROMPT = (
    "character turnaround reference sheet for a 3D model: exactly four full-body views of the SAME character, "
    "arranged in a 2x2 grid on ONE square image with four equal quadrants (two columns and two rows), one view per "
    "quadrant. TOP-LEFT quadrant: FRONT view, character facing the viewer. TOP-RIGHT quadrant: BACK view, character "
    "seen from behind. BOTTOM-LEFT quadrant: LEFT side profile view. BOTTOM-RIGHT quadrant: RIGHT side profile view. "
    "Each view shows the whole character from head to toe, at the same scale as the other three, centred in its own "
    "quadrant with a clear empty margin on all four sides. Nothing may cross or touch the vertical or horizontal "
    "midline; no view may overlap another; no body part may be cut by an edge. Same outfit, hairstyle, colours and "
    "proportions in all four views. Plain white background, no text, no caption, no label, no border, no extra views. "
    "The image will be cut into its four quadrants, so each quadrant must contain exactly one complete view."
)


def _multiview_workflow(workflows, journal=None):
    """Le workflow 3D MULTI-VUES a privilegier (25/12): 3d_pixal3d_multi_views (Pixal3D/Trellis2, une PLANCHE turnaround 4 vues)
    quand il est installe ; sinon 3d_hunyuan3d_multiview_to_model (deux images separees face + dos). L'autre reste essaye de
    temps en temps (un plan sur quatre). Retourne (workflow, champs image, kind: "sheet" | "views") ou None."""
    cands = []
    for w in workflows:
        p = w.get("profile") or {}
        if not p.get("available", True):
            continue
        keys = [f["key"] for f in w.get("fields") or []
                if f.get("node") == "LoadImage" and str(f.get("key", "")).endswith(".image")]
        nm = str(w.get("name", "")).lower()
        if p.get("needs_several_views"):
            # graph-detected (ImageCropV2 quarters or two LoadImage): one LoadImage = a sheet is needed first.
            if len(keys) == 1:
                cands.append((w, keys, "sheet"))
            elif len(keys) >= 2:
                cands.append((w, keys, "views"))
        elif "multi_view" in nm:  # old name-only fallback when no profile was supplied
            cands.append((w, keys, "sheet" if len(keys) == 1 else "views"))
    if not cands:
        return None
    pref = [c for c in cands if "pixal3d" in str(c[0].get("name", "")).lower() or "trellis" in str(c[0].get("name", "")).lower()]
    rest = [c for c in cands if c not in pref]
    if pref and rest:
        rows = journal or []
        # 25/12 (the owner): le compteur porte sur le PREFERE (Pixal3D) : 0 -> Pixal3D d'abord, et l'autre (Hunyuan MV) revient
        # seulement apres 3 passages Pixal3D (1 sur 4) — l'historique Hunyuan d'avant Pixal3D ne doit pas le remettre devant.
        pref_name = pref[0][0].get("name")
        n = sum(1 for r in rows if isinstance(r, dict) and r.get("workflow") == pref_name)
        if n >= 3 and n % 4 == 3:  # un plan sur quatre pour l'autre (Hunyuan MV), pour continuer a le tester
            return rest[0]
    return (pref or rest)[0]


FORCED = {"image": "image", "image-edit": "edit", "video": "video", "model-3d": "3d", "cards": "cards", "data": "data", "code": "code"}


def choose(
    request: str,
    attachments: list[dict[str, Any]] | None = None,
    recipes: dict[str, Any] | None = None,
    workflows: list[dict[str, Any]] | None = None,
    forced: str = "",
    journal: list[dict[str, Any]] | None = None,
) -> Route:
    """The production line for a request. attachments: [{"name": ..., "kind": ...}] in order; recipes: the ids offered for this
    project; workflows: the owner's workflows (studio_media.list_workflows())."""
    t = norm(request)
    att = attachments or []
    rec = set(recipes or {}) if recipes is not None else {"image", "short-video", "card-game-expansion", "python-data-app", "presentation-kit"}
    wfs = workflows or []
    imgs = _images(att)
    hit = {
        "code": _any(CODE, t),
        "video": _any(VIDEO, t) + _any(VIDEO_WEAK, t),
        "animate": _any(ANIMATE_VERB, t),
        "3d": _any(MODEL_3D, t),
        "edit": _any(EDIT, t),
        "image": _any(IMAGE, t),
        "cards": _any(CARDS, t),
        "data": _any(DATA, t),
    }
    if hit["image"] and not _any(VIDEO, t):  # « une image style dessin animé » is a still image
        hit["video"] = []
    if forced in FORCED:  # 15/12: the type the owner picked in « Nouvelle demande » beats the words of the text
        hit = {k: [] for k in hit}
        hit[FORCED[forced]] = ["type choisi", "dans la demande"]
        if forced == "data" and "python-data-app" in rec:
            return Route("data-app", "Programme ou rapport à partir des données jointes", False, recipe="python-data-app", why="type choisi")
    media = [k for k in ("video", "animate", "3d", "image") if hit[k]]
    web = _any(WEB_DELIVERABLE, t)
    if web and not forced and not _any(STRONG_VIDEO, t) and not hit["3d"] and not imgs:
        return Route("code", "Page web (SVG, HTML, CSS ou JS : le modèle de planification compose les étapes)", False, why="livrables web : " + _words(web))
    scene = _any(SCENE_PHOTO, t)
    if scene and imgs and not forced and "scene-from-photo" in rec:
        return Route("scene", "Scene complete a partir de la photo (lecture, une image par style)", True, recipe="scene-from-photo", why="mots : " + _words(scene))
    kit = _any(KIT, t)
    if kit and not forced and "presentation-kit" in rec:
        return Route("kit", "Kit (textes, affiche, vidéo courte, page)", True, recipe="presentation-kit", why="mots : " + _words(kit))

    w = named_workflow(t, wfs) if forced in ("", "workflow") else None
    if w:
        field_ = first_load_image(w)
        values = {field_: _att(imgs[0])} if field_ and imgs else {}
        return Route(
            "workflow",
            f"Workflow ComfyUI « {w.get('title') or w['name']} »",
            True,
            tasks=[
                _t("make", f"Lancer le workflow {w['name']}", "media.workflow", params={"workflow": w["name"], "values": values}),
                _deliver("make"),
            ],
            workflow=w["name"],
            why=f"le workflow est nommé dans la demande ({w['name']})",
        )

    # the software itself: a button that makes images is code, not an image
    if hit["code"] and (len(hit["code"]) >= 2 or not media):
        return Route("code", "Code (le modèle de planification compose les étapes)", False, why="mots de code : " + _words(hit["code"]))

    if hit["cards"] and "card-game-expansion" in rec and not hit["video"] and not hit["3d"]:
        return Route("cards", "Nouvelles cartes pour le jeu", False, recipe="card-game-expansion", why="mots : " + _words(hit["cards"]))

    if _csv(att) and "python-data-app" in rec and not media:
        return Route(
            "data-app", "Programme ou rapport à partir des données jointes", False, recipe="python-data-app", why="fichier de données joint"
        )

    # 24/12 (the owner): a part with exact dimensions, an OpenSCAD script or a mesh to repair is CAD/mesh work, not a picture
    # turned into a model. The planner composes the steps from the skills (3d.parametric.scad, 3d.print.prepare, 3d.print.check).
    if (hit["3d"] or _any(CAD_PART, t)) and not forced and _is_cad(t, att):
        return Route(
            "print-cad",
            "Pi\u00e8ce \u00e0 dimensions exactes ou maillage \u00e0 contr\u00f4ler (le mod\u00e8le de planification compose les \u00e9tapes)",
            False,
            why="pi\u00e8ce cot\u00e9e, script ou maillage \u00e0 r\u00e9parer : " + _words(_any(CAD_PART, t)),
            candidates=["3d.parametric.scad", "3d.print.prepare", "3d.print.check"],
        )

    if hit["3d"]:
        w3 = _workflow_3d(wfs, request, bool(imgs), journal)
        mv = _multiview_workflow(wfs, journal)
        if mv and w3 and mv[2] == "sheet":  # 26/12: sheet route or single image: the journal decides, no fixed preference
            from . import modeler as _m

            if not _m.sheet_preferred(journal or [], mv[0].get("name", ""), w3.get("name", ""))[0]:
                mv = None
        if not w3 and mv:  # a sheet-first workflow is the only 3D option installed
            w3 = mv[0]
        if not w3:
            return Route("model-3d", "Modèle 3D", False, why="aucun workflow 3D utilisable n'est installé", candidates=["media.workflow"])
        if mv:  # 25/12 : multi-vues quand il existe (planche 4 vues ou face + dos)
            w3, _mv_keys, _mv_kind = mv
        field_ = first_load_image(w3)
        why = "mots 3D : " + _words(hit["3d"])
        n_first = images_first(t)


        def _wire_mv(tasks):
            """Prepare l'entree du workflow multi-vues : une PLANCHE turnaround 4 vues (3d_pixal3d_multi_views) ou une vue de
            dos en plus de la face (3d_hunyuan3d_multiview_to_model)."""
            if not mv:
                return tasks
            _w, keys, kind = mv
            idx = next(i for i, q in enumerate(tasks) if q.get("capability") == "media.workflow")
            m = tasks[idx]
            if kind == "sheet":
                tasks.insert(idx, _t(
                    "sheet", "Planche turnaround 4 vues (reference pour le modele 3D multi-vues)", "media.image",
                    inputs={"request": "{request}", "image": {"from": "image"}},
                    params={"quality": "qualite", "count": 1, "format": "carre",
                            "suffix": SHEET_4VIEW_PROMPT},
                ))
                m["inputs"] = {"image": {"from": "sheet"}}
                m.setdefault("params", {})["image_field"] = keys[0]
                if "sheet" not in (m.get("depends_on") or []):
                    m["depends_on"] = [*(m.get("depends_on") or []), "sheet"]
            else:
                front, back = keys[0], keys[1]
                tasks.insert(idx, _t(
                    "back", "Vue de dos du meme sujet (pour le modele 3D multi-vues)", "media.image",
                    inputs={"request": "{request}", "image": {"from": "image"}},
                    params={"quality": "qualite", "count": 1, "format": "portrait",
                            "suffix": "the same character seen from behind, back view, whole body fully visible from head to feet, "
                                      "same outfit and colours, plain white background, no shadow, no text"},
                ))
                m["inputs"] = {**(m.get("inputs") or {}), "back": {"from": "back"}}
                m.setdefault("params", {})["image_field"] = front
                if "back" not in (m.get("depends_on") or []):
                    m["depends_on"] = [*(m.get("depends_on") or []), "back"]
            return tasks
            _w, front, back = mv
            idx = next(i for i, q in enumerate(tasks) if q.get("capability") == "media.workflow")
            tasks.insert(idx, _t(
                "back", "Vue de dos du meme sujet (pour le modele 3D multi-vues)", "media.image",
                inputs={"request": "{request}", "image": {"from": "image"}},
                params={"quality": "qualite", "count": 1, "format": "portrait",
                        "suffix": "the same character seen from behind, back view, whole body fully visible from head to feet, "
                                  "same outfit and colours, plain white background, no shadow, no text"},
            ))
            m = tasks[idx + 1]
            m.setdefault("inputs", {})["back"] = {"from": "back"}
            m.setdefault("params", {})["image_field"] = front
            if "back" not in (m.get("depends_on") or []):
                m["depends_on"] = [*(m.get("depends_on") or []), "back"]
            return tasks
        if n_first and imgs:  # the pictures are made from the photo first, the 3D workflow then runs on one of them
            tasks = [
                _t(
                    "image",
                    f"Images demandées (base du modèle 3D) : {n_first} à partir de l'image jointe",
                    "media.image",
                    inputs={"request": "{request}", "image": _att(imgs[0])},
                    params={
                        "study_reference": True,
                        "quality": "qualite",
                        "count": n_first,
                        "format": "portrait" if re.search(FULL_BODY, t) else "carre",
                        "suffix": "one single character, full body fully visible, front view, plain white background, no shadow, no text",
                    },
                ),
                _t(
                    "model",
                    "Modèle 3D à partir d'une de ces images",
                    "media.workflow",
                    inputs={"image": {"from": "image"}},
                    params={"workflow": w3["name"], "image_field": field_},
                ),
                _deliver("model"),
            ]
            tasks = _wire_mv(tasks)
            return Route(
                "model-3d",
                "Images demandées, puis modèle 3D à partir de l'une d'elles",
                True,
                tasks=tasks,
                workflow=w3["name"],
                why=why + f", {n_first} image(s) à produire d'abord",
            )
        if imgs:
            # 23/12 (the owner, ticket): feeding a photo directly to image-to-3D makes the modeller copy what
            # it sees (room, furniture, pose) and never understand the character. Study the reference first, then let an
            # image model redraw ONE clean canonical character reference from that study and from the photo.
            tasks = [
                _t(
                    "image",
                    "Comprendre le sujet et préparer la référence 3D",
                    "media.image",
                    inputs={"request": "{request}", "image": _att(imgs[0])},
                    params={"study_reference": True, "quality": "qualite", "count": 1, "format": "portrait"},
                ),
                _t(
                    "model",
                    "Modèle 3D à partir de la référence comprise",
                    "media.workflow",
                    inputs={"image": {"from": "image"}},
                    params={"workflow": w3["name"], "image_field": field_},
                ),
                _deliver("model"),
            ]
            tasks = _wire_mv(tasks)
            return Route(
                "model-3d", "Comprendre le sujet, puis modèle 3D", True, tasks=tasks, workflow=w3["name"],
                why=why + ", image jointe : étude de la référence avant 3D",
            )
        tasks = [
            _t(
                "image",
                "Image de l'objet seul, de face, sur fond uni (base du modèle 3D)",
                "media.image",
                inputs={"request": "{request}"},
                params={
                    "quality": "qualite",
                    "count": max(1, n_first),
                    "format": "carre",
                    "suffix": "single object, full body, front view, centered, plain white background, no shadow, no text",
                },
            ),
            _t(
                "model",
                "Modèle 3D à partir de cette image",
                "media.workflow",
                inputs={"image": {"from": "image"}},
                params={"workflow": w3["name"], "image_field": field_},
            ),
            _deliver("model"),
        ]
        tasks = _wire_mv(tasks)
        return Route("model-3d", "Modèle 3D (image de l'objet, puis workflow 3D)", True, tasks=tasks, workflow=w3["name"], why=why)

    if imgs and (hit["animate"] or _any(VIDEO, t)):
        tasks = [
            _t(
                "video",
                "Animer l'image jointe (Wan 2.2)",
                "media.video",
                inputs={"request": "{request}", "image": _att(imgs[0])},
                params={"quality": "rapide"},
            ),
            _deliver("video"),
        ]
        return Route(
            "animate-image",
            "Vidéo à partir de l'image jointe",
            True,
            tasks=tasks,
            why="image jointe et mots : " + _words(hit["animate"] + hit["video"]),
        )

    if hit["video"] and "short-video" in rec:
        return Route(
            "video",
            "Vidéo courte (storyboard, plans Qwen puis Wan 2.2, montage)",
            True,
            recipe="short-video",
            why="mots vidéo : " + _words(hit["video"]),
        )

    if imgs and asks_several(t, imgs):
        return Route(
            "unknown",
            "Plusieurs images à produire à partir de références : le modèle de planification décide",
            False,
            why=f"{len(imgs)} image(s) jointe(s) ou plusieurs résultats demandés",
            candidates=sorted(rec),
        )

    if imgs and (hit["edit"] or hit["image"]):
        tasks = [
            _t(
                "image",
                "Retoucher l'image jointe (Qwen Image Edit)",
                "media.image",
                inputs={"request": "{request}", "image": _att(imgs[0])},
                params={"quality": "qualite", "count": 1},
            ),
            _deliver("image"),
        ]
        return Route(
            "image-edit",
            "Retouche de l'image jointe",
            True,
            tasks=tasks,
            why="image jointe et mots : " + _words(hit["edit"] + hit["image"]),
        )

    if hit["image"] and "image" in rec:
        return Route("image", "Image (Qwen Image)", True, recipe="image", why="mots image : " + _words(hit["image"]))

    if hit["code"]:
        return Route("code", "Code (le modèle de planification compose les étapes)", False, why="mots de code : " + _words(hit["code"]))
    return Route("unknown", "À décider par le modèle de planification", False, why="aucun mot connu", candidates=sorted(rec))


def _t(
    key: str, title: str, cap: str, inputs: dict | None = None, params: dict | None = None, deps: list[str] | None = None
) -> dict[str, Any]:
    d: dict[str, Any] = {"key": key, "title": title, "capability": cap, "inputs": inputs or {}, "params": params or {}}
    froms = [v["from"] for v in (inputs or {}).values() if isinstance(v, dict) and set(v) == {"from"}]
    if deps or froms:
        d["depends_on"] = list(dict.fromkeys((deps or []) + froms))
    return d


def _att(i: int) -> str:
    return "{attachment:" + str(i) + "}"


def _deliver(after: str) -> dict[str, Any]:
    return _t("deliver", "Rassembler le résultat", "deliver.package", params={"include": ["result"]}, deps=[after])


def _words(ws: list[str]) -> str:
    return ", ".join(f"« {w} »" for w in dict.fromkeys(ws))[:160]
