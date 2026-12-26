"""15/12 (the owner: « je veux être sûr que si j'envoie une demande à l'usine, elle choisira le bon flux ComfyUI »): the production
line chosen for typical requests, by rules, before any model call."""

import pytest

from usine import lines as L

WFS = [
    {"name": "3d_hunyuan3d-v2.1", "title": "Figurine Hunyuan 3D 2.1", "fields": [{"key": "2.image", "node": "LoadImage"}]},
    {
        "name": "3d_hunyuan3d_multiview_to_model",
        "title": "3d_hunyuan3d_multiview_to_model",
        "fields": [{"key": "56.image", "node": "LoadImage"}],
    },
    {
        "name": "image_qwen_image_2_1_image_edit",
        "title": "image_qwen_image_2_1_image_edit",
        "fields": [{"key": "470.image", "node": "LoadImage"}],
    },
    {"name": "minimax_fl2v", "title": "minimax_fl2v", "fields": [{"key": "114.image", "node": "LoadImage"}]},
]
RECIPES = {"image": {}, "short-video": {}, "python-data-app": {}}
IMG = [{"name": "photo.png", "kind": "file"}]

CASES = [
    # (request, attachments, expected line, expected recipe or workflow)
    ("génère une image de dragon", [], "image", "image"),
    ("fais-moi une illustration d'un chevalier dans un style aquarelle", [], "image", "image"),
    ("un logo pour ma boulangerie", [], "image", "image"),
    ("une affiche de concert style années 80", [], "image", "image"),
    ("génère une image style dessin animé d'un renard", [], "image", "image"),
    ("génère une courte vidéo de 2min mettant en scène un woombat qui se bat contre des extraterrestres", [], "video", "short-video"),
    ("un clip de 30 secondes d'un dragon qui vole", [], "video", "short-video"),
    ("une animation d'un chat qui danse", [], "video", "short-video"),
    ("anime cette image", IMG, "animate-image", ""),
    ("fais bouger le personnage, il lève le bras", IMG, "animate-image", ""),
    ("enlève le fond de cette photo", IMG, "image-edit", ""),
    ("mets-lui un chapeau de pirate", IMG, "image-edit", ""),
    ("transforme ce portrait en style manga", IMG, "image-edit", ""),
    ("fais une figurine 3D de ce personnage", IMG, "model-3d", "3d_hunyuan3d-v2.1"),
    ("je veux un modèle 3D d'un dragon à imprimer", [], "model-3d", "3d_hunyuan3d-v2.1"),
    ("une figurine de wombat guerrier", [], "model-3d", "3d_hunyuan3d-v2.1"),
    ("lance minimax_fl2v sur cette image", IMG, "workflow", "minimax_fl2v"),
    ("utilise le workflow Figurine Hunyuan 3D 2.1 avec cette image", IMG, "workflow", "3d_hunyuan3d-v2.1"),
    ("ajoute un bouton dans le Studio qui génère une image", [], "code", ""),
    ("corrige le bug de l'onglet Agents", [], "code", ""),
    ("fais un rapport des ventes", [{"name": "ventes.csv"}], "data-app", "python-data-app"),
]


@pytest.mark.parametrize(("text", "att", "line", "target"), CASES)
def test_line_for_typical_requests(text, att, line, target):
    r = L.choose(text, att, RECIPES, WFS)
    assert r.line == line, (text, r)
    assert target in (r.recipe, r.workflow, ""), (text, r)
    if target:
        assert target in (r.recipe, r.workflow)
    if line not in ("code", "unknown", "cards", "data-app"):
        assert r.sure


def test_3d_without_image_makes_the_image_first():
    r = L.choose("une figurine de wombat guerrier", [], RECIPES, WFS)
    assert [t["capability"] for t in r.tasks] == ["media.image", "media.workflow", "deliver.package"]
    assert r.tasks[1]["inputs"] == {"image": {"from": "image"}} and r.tasks[1]["params"]["image_field"] == "2.image"
    assert "plain white background" in r.tasks[0]["params"]["suffix"]


@pytest.mark.parametrize("text", ["fais une figurine 3D de ce personnage", "fais une figurine 3D de ce personnage, style anime, corps entier debout"])
def test_an_attached_image_is_studied_before_the_3d_workflow(text):
    """23/12 (ticket): a raw photo went straight to image-to-3D; the character was never understood."""
    r = L.choose(text, [{"name": "a.txt"}, *IMG], RECIPES, WFS)
    assert r.line == "model-3d" and r.sure
    assert [t["capability"] for t in r.tasks] == ["media.image", "media.workflow", "deliver.package"]
    study, model = r.tasks[0], r.tasks[1]
    assert study["params"]["study_reference"] is True and study["params"]["count"] == 1
    assert study["inputs"] == {"request": "{request}", "image": "{attachment:1}"}
    assert model["inputs"] == {"image": {"from": "image"}} and model["params"]["image_field"] == "2.image"
    assert "values" not in model["params"]


def test_the_coloured_textured_model_is_preferred_to_hunyuan():
    """17/12: the studio's clean figurine is the Pixal3D workflow; Hunyuan only gives a grey mesh without UVs or texture."""
    from usine import modeler

    graph = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}}, "2": {"class_type": "ApplyTextureToMesh", "inputs": {}}, "3": {"class_type": "SaveGLB", "inputs": {}}}
    pixal = {"name": "3d_pixal3d_trellis2_image_to_model", "title": "p", "fields": [{"key": "122.image", "node": "LoadImage"}], "profile": modeler.profile_of("p", graph)}
    for text, att in (("une figurine de wombat guerrier", []), ("fais une figurine 3D de ce personnage", IMG)):
        assert L.choose(text, att, RECIPES, [*WFS, pixal]).workflow == "3d_pixal3d_trellis2_image_to_model"
        assert L.choose(text, att, RECIPES, WFS).workflow == "3d_hunyuan3d-v2.1"  # nothing else installed: unchanged


def test_the_modeler_learns_from_refusals():
    from usine import modeler

    grey = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}}, "3": {"class_type": "SaveGLB", "inputs": {}}}
    full = {**grey, "2": {"class_type": "ApplyTextureToMesh", "inputs": {}}}
    a = {"name": "a", "title": "a", "fields": [{"key": "1.image", "node": "LoadImage"}], "profile": modeler.profile_of("a", grey)}
    b = {"name": "b", "title": "b", "fields": [{"key": "1.image", "node": "LoadImage"}], "profile": modeler.profile_of("b", full)}
    assert L.choose("une figurine", IMG, RECIPES, [a, b]).workflow == "b"
    tags = modeler.request_tags("une figurine de guerrier", True)
    refused = [{"workflow": "b", "ok": False, "tags": tags, "detail": "x"}] * 3
    assert L.choose("une figurine de guerrier", IMG, RECIPES, [a, b], journal=refused).workflow == "a"
    assert L.choose("une figurine de vase", IMG, RECIPES, [a, b], journal=refused).workflow == "b"  # another kind of request: weaker lesson


def test_paid_workflow_never_chosen_by_default():
    for text, att in (("anime cette image", IMG), ("une vidéo d'un dragon", []), ("une figurine", [])):
        assert "minimax" not in L.choose(text, att, RECIPES, WFS).workflow


def test_unknown_goes_to_the_model():
    r = L.choose("bonjour", [], RECIPES, WFS)
    assert r.line == "unknown" and not r.sure


# ---------------------------------------------------------------- the planner follows a sure line without asking the model
def _plan_ctx(u, ticket_id, request, catalogue):
    from types import SimpleNamespace

    return SimpleNamespace(
        inputs={"request": request, "project_id": None, "attachments": []},
        params={},
        catalogue=catalogue,
        settings=u.settings,
        artifacts=SimpleNamespace(store=u.store),
        task=SimpleNamespace(id="tsk_test", ticket_id=ticket_id),
    )


@pytest.fixture
def u(tmp_path):
    from usine.app import build
    from usine.config import load

    app = build(load(tmp_path / "home"))
    yield app
    app.close()


MEDIA_CAT = {"media.image": {}, "media.video": {}, "media.workflow": {}, "deliver.package": {}, "software.change": {}}


def test_planner_uses_the_line_without_the_model(u, monkeypatch):
    from usine.builtins import planner

    def no_model(*a, **k):
        raise AssertionError("the model must not be asked for a sure line")

    monkeypatch.setattr(planner, "ask_json", no_model)
    monkeypatch.setattr(planner, "choose_line", lambda ctx, r, a, rec: L.choose(r, [], rec, WFS))
    # The route's workflow must also be reported as installed, or the guard rejects it on a machine without ComfyUI.
    monkeypatch.setattr("usine.builtins.studio_media.list_workflows", lambda: WFS)
    t = u.engine.create_ticket("x")
    res = planner.plan(_plan_ctx(u, t.id, "génère une image de dragon", MEDIA_CAT))
    assert [x["capability"] for x in res.new_tasks] == ["media.image", "deliver.package"]
    assert res.outputs["line"] == "image" and "Ligne de production : Image" in res.ticket_update["spec"]
    res = planner.plan(_plan_ctx(u, t.id, "une figurine de wombat guerrier", MEDIA_CAT))
    assert [x["capability"] for x in res.new_tasks] == ["media.image", "media.workflow", "deliver.package"]
    img, wf = res.new_tasks[0], res.new_tasks[1]
    assert (
        wf["inputs"]["image"] == {"from_task": img["id"]}
        and img["id"] in wf["depends_on"]
        and res.outputs["workflow"] == "3d_hunyuan3d-v2.1"
    )


def test_planner_asks_the_model_for_code_with_the_line_named(u, monkeypatch):
    from usine.builtins import planner

    seen = {}

    def ask(ctx, role, prompt, schema, **k):
        seen["prompt"] = prompt
        return {
            "title": "T",
            "spec": "s",
            "acceptance": [],
            "unknowns": [],
            "recipe": "",
            "tasks": [{"key": "a", "title": "a", "capability": "software.change"}],
        }

    monkeypatch.setattr(planner, "ask_json", ask)
    monkeypatch.setattr(planner, "choose_line", lambda ctx, r, a, rec: L.choose(r, [], rec, WFS))
    t = u.engine.create_ticket("x")
    planner.plan(_plan_ctx(u, t.id, "corrige le bug de l'onglet Agents", MEDIA_CAT))
    assert "PRODUCTION LINE suggested by the factory's rules: code" in seen["prompt"]


def test_video_of_an_attached_image():
    assert L.choose("fais une vidéo de 10 secondes avec cette image", IMG, RECIPES, WFS).line == "animate-image"


def test_style_anime_is_a_style_not_the_verb_animer():
    text = (
        "combat\n\nle personnage au premier plan se bat contre celui avec le manteau marron\n"
        "style animé\ncombat épique"
    )
    r = L.choose(text, IMG, RECIPES, WFS)
    assert r.line != "animate-image" and not r.sure  # the planner now decides, with the photo passed as a reference
    assert L.choose("anime cette image", IMG, RECIPES, WFS).line == "animate-image"
    assert L.choose("animer la photo jointe", IMG, RECIPES, WFS).line == "animate-image"
    assert L.choose("fais bouger le personnage", IMG, RECIPES, WFS).line == "animate-image"


def test_banc_essai_false_positives_do_not_force_the_wrong_line():
    # a duration is a modifier, not a content word: audio/animation must not become video
    assert L.choose("musique de 12 secondes", [], RECIPES, WFS).line != "video"
    assert L.choose("une voix off de 30 secondes", [], RECIPES, WFS).line != "video"
    # « carte de visite » is a print item, not a card-game card
    assert L.choose("carte de visite pour un photographe", [], RECIPES, WFS).line == "image"
    # « éclairage de film » / « film lighting » is a lighting style, not a request for a video
    assert L.choose("une image avec un éclairage de film", [], RECIPES, WFS).line == "image"
    assert L.choose("un portrait, film lighting", [], RECIPES, WFS).line == "image"
    assert L.choose("éclairage de film", [], RECIPES, WFS).line != "video"
    # a real video request still works without a duration, and a real film still routes to video
    assert L.choose("une vidéo de 10 secondes", [], RECIPES, WFS).line == "video"
    assert L.choose("fais un film", [], RECIPES, WFS).line == "video"


REQ_IMAGES_FIRST = (
    "Rémi couleur pixar 3D\n\nGénère 3 images cartoon 3D de cette personne mais de plein pied, on doit voir le personnage en entier\n"
    "puis génère une modélisation 3D d'une de ces images"
)


def test_images_asked_first_are_made_before_the_3d_workflow():
    """18/12 (the owner, ticket): « génère 3 images … puis une modélisation 3D d'une de ces images » went straight to the
    3D workflow on the photo: the pictures were never made."""
    r = L.choose(REQ_IMAGES_FIRST, IMG, RECIPES, WFS)
    assert [t["capability"] for t in r.tasks] == ["media.image", "media.workflow", "deliver.package"]
    img, wf = r.tasks[0], r.tasks[1]
    assert img["params"]["count"] == 3 and img["params"]["format"] == "portrait" and img["inputs"]["image"] == "{attachment:0}"
    assert wf["inputs"] == {"image": {"from": "image"}} and wf["depends_on"] == ["image"]


@pytest.mark.parametrize(
    ("text", "n"),
    [
        ("génère 3 images puis un modèle 3D d'une de ces images", 3),
        ("crée deux illustrations puis modélise-en une", 0),
        ("génère des images de ce héros, elles serviront de base à la figurine", 1),
        ("fais une figurine 3D de ce personnage", 0),
        ("modèle 3D à partir de l'image jointe", 0),
    ],
)
def test_images_first_counts_the_pictures_asked(text, n):
    assert L.images_first(L.norm(text)) == n


def test_a_request_listing_web_files_is_code_not_the_ai_video_line():
    """23/12 (B02A01): an SVG animation with a page, a GIF, a PNG and a README went to the AI video line and got one MP4."""
    svg = (
        "B02A01 — Boucle SVG d'une méduse bioluminescente\n\nRéalise une animation 2D en boucle parfaite de 4 secondes. "
        "Livrer : une page HTML autonome (aucune dépendance réseau), un GIF animé de 4 secondes, une capture PNG et un README.md."
    )
    r = L.choose(svg)
    assert r.line == "code" and "svg" in r.why
    cat = "12 images aquarelle : le chat et la tasse. Livrer les douze images PNG, une planche contact, une page HTML de lecture et un README.md."
    assert L.choose(cat).line == "code"


def test_web_words_do_not_steal_a_real_video_request():
    assert L.choose("Fais une vidéo de 20 secondes d'un renard, avec une page html de présentation").line == "video"
    assert L.choose("Un clip mp4 d'une méduse en SVG").line == "video"
    assert L.choose("Une image de méduse bioluminescente").line == "image"
    assert L.choose("anime cette image", attachments=[{"name": "a.png", "kind": "image"}]).line == "animate-image"


def test_several_pictures_attached_are_not_a_single_retouch():
    from usine import lines

    seven = [{"name": f"perso{i}.png", "kind": "file"} for i in range(7)]
    r = lines.choose("génère les portraits d'expression de ces personnages à partir des masters joints", seven)
    assert r.line != "image-edit" and not r.tasks
    r = lines.choose("retouche la photo et livre 3 images PNG nommées exactement a, b, c", IMG)
    assert r.line != "image-edit"
    assert lines.choose("mets-lui un chapeau de pirate", IMG).line == "image-edit"


def test_a_dimensioned_part_or_a_mesh_to_repair_is_cad_work_not_a_picture_turned_into_a_model():
    cad = L.choose("Fais-moi un support d'etagere en equerre, 60 mm de long, 4 mm d'epaisseur, trous de vis de 5 mm")
    assert cad.line == "print-cad" and "3d.parametric.scad" in cad.candidates
    assert L.choose("Repare ce fichier, il doit etre etanche", [{"name": "piece.stl", "kind": "file"}]).line == "print-cad"
    assert L.choose("Cree une figurine d'character de 200 mm de haut a imprimer en 3D").line == "model-3d"


def test_a_figurine_uses_the_multiview_workflow_with_front_and_back_when_available():
    """25/12 (the owner) : une figurine passe par le workflow 3D multi-vues, alimente par la vue de face et une vue de dos."""
    mv = {"name": "3d_hunyuan3d_multiview_to_model", "title": "mv",
          "fields": [{"key": "56.image", "node": "LoadImage"}, {"key": "80.image", "node": "LoadImage"}],
          "profile": {"gives": "3d", "available": True, "needs_several_views": True, "traits": []}}
    single = {"name": "3d_hunyuan3d-v2.1", "title": "h", "fields": [{"key": "2.image", "node": "LoadImage"}],
              "profile": {"gives": "3d", "available": True, "needs_several_views": False, "traits": []}}
    r = L.choose("une figurine de guerriere elfique", [], RECIPES, [single, mv])
    assert r.line == "model-3d" and r.workflow == "3d_hunyuan3d_multiview_to_model"
    keys = [t["key"] for t in r.tasks]
    assert keys[:3] == ["image", "back", "model"]
    back = next(t for t in r.tasks if t["key"] == "back")
    assert back["capability"] == "media.image" and back["inputs"]["image"] == {"from": "image"}
    model = next(t for t in r.tasks if t["key"] == "model")
    assert model["inputs"]["image"] == {"from": "image"} and model["inputs"]["back"] == {"from": "back"}
    assert model["params"]["image_field"] == "56.image"
    assert "back" in model["depends_on"] and "image" in model["depends_on"]


def test_pixal3d_multi_views_is_preferred_and_hunyuan_mv_stays_a_rare_candidate():
    """25/12 (the owner) : 3d_pixal3d_multi_views a privilegier (planche turnaround 4 vues) ; Hunyuan MV moins souvent mais teste."""
    pixal = {"name": "3d_pixal3d_multi_views", "title": "p", "fields": [{"key": "364.image", "node": "LoadImage"}],
             "profile": {"gives": "3d", "available": True, "needs_several_views": False, "traits": ["textured"]}}
    hun = {"name": "3d_hunyuan3d_multiview_to_model", "title": "h",
           "fields": [{"key": "56.image", "node": "LoadImage"}, {"key": "80.image", "node": "LoadImage"}],
           "profile": {"gives": "3d", "available": True, "needs_several_views": True, "traits": ["grey"]}}
    single = {"name": "3d_hunyuan3d-v2.1", "title": "s", "fields": [{"key": "2.image", "node": "LoadImage"}],
              "profile": {"gives": "3d", "available": True, "needs_several_views": False, "traits": ["grey"]}}
    r = L.choose("une figurine de guerriere elfique", [], RECIPES, [single, hun, pixal])
    assert r.workflow == "3d_pixal3d_multi_views"
    keys = [t["key"] for t in r.tasks]
    assert keys[:3] == ["image", "sheet", "model"]
    sheet = next(t for t in r.tasks if t["key"] == "sheet")
    assert sheet["capability"] == "media.image" and sheet["inputs"]["image"] == {"from": "image"}
    model = next(t for t in r.tasks if t["key"] == "model")
    assert model["inputs"] == {"image": {"from": "sheet"}}
    assert model["params"]["image_field"] == "364.image"
    # Hunyuan MV (l'autre) reste essaye : un plan sur quatre
    rows = [{"workflow": "3d_pixal3d_multi_views"}] * 3
    assert L._multiview_workflow([single, hun, pixal], rows)[0]["name"] == "3d_hunyuan3d_multiview_to_model"
    assert L._multiview_workflow([single, hun, pixal], [])[0]["name"] == "3d_pixal3d_multi_views"
