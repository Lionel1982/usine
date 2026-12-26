"""14/12 (the owner: images and his own ComfyUI workflows must go through ComfyUI, and the factory never calls the Studio):
media.image and media.workflow."""

import json
import time

import pytest

from usine.adapters.base import AdapterError, RunContext
from usine.builtins import planner as P
from usine.builtins import studio_media as M
from usine.contracts import Task


def _wf(tmp_path):
    a, b = tmp_path / "studio", tmp_path / "comfy"
    a.mkdir()
    b.mkdir()
    (a / "3d_hunyuan.api.json").write_text(
        json.dumps(
            {
                "1": {"class_type": "LoadImage", "inputs": {"image": "x.png"}},
                "2": {"class_type": "KSampler", "inputs": {"seed": 5, "model": ["1", 0]}},
            }
        )
    )
    (b / "3d_hunyuan.json").write_text(
        json.dumps({"9": {"class_type": "LoadImage", "inputs": {"image": "other"}}})
    )  # same name: the first folder wins
    (b / "ui_format.json").write_text(json.dumps({"nodes": []}))
    (b / "video_minimax.json").write_text(json.dumps({"3": {"class_type": "TencentImageToModelNode", "inputs": {"prompt": "x"}}}))
    reg = tmp_path / "reg.json"
    reg.write_text(json.dumps({"3d_hunyuan": {"nom_affiche": "Figurine 3D"}}))
    return [a, b], reg


def test_workflows_listed_like_the_studio(tmp_path):
    dirs, reg = _wf(tmp_path)
    ws = M.list_workflows(dirs, reg)
    assert [w["name"] for w in ws] == ["3d_hunyuan"]
    w = ws[0]
    assert (
        w["title"] == "Figurine 3D"
        and {"key": "1.image", "node": "LoadImage", "value": "x.png"} in w["fields"]
        and any(f["key"] == "2.seed" for f in w["fields"])
    )



def test_a_multiview_workflow_is_not_offered_to_the_planner_for_a_single_image(monkeypatch, tmp_path):
    dirs, reg = _wf(tmp_path)
    ws = M.list_workflows(dirs, reg)
    assert ws
    multi = dict(ws[0], name="3d_pixal3d_multi_views", profile={**ws[0]["profile"], "needs_several_views": True})
    monkeypatch.setattr(M, "list_workflows", lambda: [multi])
    assert "3d_pixal3d_multi_views" not in M.workflows_for_planner()

def test_planner_is_told_about_the_workflows(monkeypatch, tmp_path):
    dirs, reg = _wf(tmp_path)
    ws = M.list_workflows(dirs, reg)
    monkeypatch.setattr(M, "list_workflows", lambda: ws)
    txt = M.workflows_for_planner()
    assert "3d_hunyuan — Figurine 3D" in txt and "media.workflow" in txt
    assert "image" in P.load_recipes() and P.load_recipes()["image"]["tasks"][0]["capability"] == "media.image"


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _ctx(u, tmp_path, cap, params, inputs):
    t = Task(ticket_id="tkt_img", title="Image", capability=cap, params=params)
    return RunContext(
        task=t, inputs=inputs, run_id="run_i", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings
    )


def test_image_made_in_comfyui(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    r = M.image(_ctx(u, tmp_path, "media.image", {"count": 2, "format": "paysage"}, {"request": "génère une image de dragon"}))
    g = calls[0][2]
    assert r.outputs["count"] == 2 and [c[0] for c in calls] == ["qwen", "qwen"]
    assert (
        g["7"]["inputs"]["prompt"] == "génère une image de dragon"
        and g["9"]["inputs"]["width"] == 1344
        and g["11"]["inputs"]["steps"] == 40
    )
    from usine.contracts import Artifact

    assert sorted(a.name for a in u.artifacts.store.find(Artifact, ticket_id="tkt_img")) == ["result/image_1.png", "result/image_2.png"]
    srv.shutdown()


def test_a_concept_image_for_3d_is_one_clean_single_view_not_the_3d_spec(u, tmp_path, monkeypatch):
    """22/12 (golem): the image step got the final 3D spec as prompt and drew a 2x2 sheet of wireframed golems."""
    from fake_comfy import use

    from usine.contracts import Task as ContractTask
    from usine.contracts import Ticket

    srv, calls, _root = use(monkeypatch, tmp_path)
    u.store.put(Ticket(
        id="tkt_golem",
        title="Création du corps d'un golem de pierre stylisé",
        goal="Créer le corps d'un petit golem de pierre stylisé (low-poly, 5000 triangles maximum) avec Blender.",
        spec="Un modèle 3D texturé d'un golem low-poly, livré en .glb, inspecté via des rendus multi-angles.",
    ))
    img = ContractTask(
        id="tsk_concept", ticket_id="tkt_golem", title="Générer l'image de concept", capability="media.image",
        params={"asset_ids": ["asset_concept_img"], "count": 1}, inputs={},
    )
    u.store.put(img)
    u.store.put(ContractTask(
        id="tsk_model", ticket_id="tkt_golem", title="Générer le modèle 3D", capability="media.workflow",
        depends_on=[img.id], inputs={"image": {"from_task": img.id}}, params={"workflow": "fake"},
    ))
    ctx = _ctx(u, tmp_path, "media.image", dict(img.params), {})
    ctx.task = img
    M.image(ctx)
    prompt = calls[0][2]["7"]["inputs"]["prompt"]
    assert "golem de pierre" in prompt.lower()
    assert ".glb" not in prompt.lower() and "multi-angles" not in prompt.lower()
    assert "ONE single subject" in prompt and "ONE single front view" in prompt
    assert "No turnaround or character sheet" in prompt and "no multiple views" in prompt
    assert "no wireframe or visible polygon edges" in prompt and "no construction lines" in prompt
    assert "plain uniform neutral background" in prompt and "no text" in prompt
    srv.shutdown()



def test_a_3d_reference_is_studied_before_the_clean_image_is_drawn(u, tmp_path, monkeypatch):
    """23/12 (ticket): understand the character before drawing a clean 3D reference."""
    from fake_comfy import use

    from usine.contracts import Artifact

    srv, calls, _root = use(monkeypatch, tmp_path)
    src = tmp_path / "ref.png"
    src.write_bytes(b"\x89PNG reference")
    seen = {}

    def fake(ctx, role, prompt, schema, **kw):
        seen.update(role=role, prompt=prompt, schema=schema, images=kw.get("images"))
        return {
            "subject": "Black-haired woman",
            "is_character": True,
            "identity": "An adult woman with a straight black bob and fringe, pale skin and a calm face.",
            "silhouette": "Adult proportions, full body, slim build.",
            "colours": "Black hair, pale skin, warm neutral tones.",
            "hidden": ["The feet are cropped by the source frame."],
            "must_keep": ["black bob with straight fringe", "pale skin"],
            "pose": "standing relaxed",
            "render_prompt": "One full-body adult woman with a straight black bob and fringe, pale skin, facing the viewer",
        }

    monkeypatch.setattr(M, "ask_json", fake)
    r = M.image(_ctx(
        u, tmp_path, "media.image", {"study_reference": True, "count": 1, "format": "portrait"},
        {"request": "modele 3D", "image": str(src)},
    ))
    assert seen["role"] == "vision" and len(seen["images"]) == 1 and "understand" in seen["prompt"].lower()
    prompt = calls[0][2]["7"]["inputs"]["prompt"]
    assert "One full-body adult woman with a straight black bob" in prompt
    assert "ONE single subject" in prompt and "No turnaround or character sheet" in prompt
    assert "black bob" in prompt and "An adult woman" in prompt  # the study is used for the drawing
    names = sorted(a.name for a in u.artifacts.store.find(Artifact, ticket_id="tkt_img"))
    assert "planning/reference_study.json" in names and "result/image_1.png" in names
    assert r.outputs.get("reference_study")
    srv.shutdown()


def test_a_partial_edit_asks_the_image_model_to_change_only_the_named_details(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    src = tmp_path / "reference.png"
    src.write_bytes(b"\x89PNG reference")
    monkeypatch.setattr(M, "ask_json", lambda *a, **k: {"prompt": "A clean full-body anime character with a red tie and a round badge"})
    M.image(_ctx(
        u, tmp_path, "media.image",
        {"prompt": "A clean full-body anime character with a blue tie and a square badge", "feedback": "la cravate doit être rouge et le badge rond",
         "partial_edit": True, "count": 1, "quality": "qualite"},
        {"request": "corriger les détails", "image": str(src)},
    ))
    prompt = calls[0][2]["7"]["inputs"]["prompt"]
    assert "A clean full-body anime character with a red tie and a round badge" in prompt
    assert "PARTIAL CORRECTION" in prompt and "Change ONLY the specific details" in prompt
    assert "same face, hair" in prompt and "Do not redesign the character" in prompt
    srv.shutdown()


def test_a_sketch_sheet_is_used_to_draw_one_final_concept_art(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    sheet = tmp_path / "sheet.png"
    sheet.write_bytes(b"\x89PNG sketch sheet")
    M.image(_ctx(
        u, tmp_path, "media.image",
        {"from_sketches": True, "count": 1, "quality": "qualite", "prompt": "FIG01 — femme glamour en robe de soirée, style anime",
         "suffix": "one single character, the whole body fully visible from head to feet"},
        {"request": "FIG01 — femme glamour en robe de soirée, style anime", "image": str(sheet)},
    ))
    prompt = calls[0][2]["7"]["inputs"]["prompt"]
    assert "The attached image is the sketch sheet made first" in prompt
    assert "choose ONE pose" in prompt and "ONE character as the final finished concept art" in prompt
    assert "Do not reproduce the sheet or several figures" in prompt
    srv.shutdown()

def test_workflow_run_in_comfyui(u, tmp_path, monkeypatch):
    dirs, reg = _wf(tmp_path)
    ws = M.list_workflows(dirs, reg)
    monkeypatch.setattr(M, "list_workflows", lambda: ws)
    from fake_comfy import use

    srv, calls, root = use(monkeypatch, tmp_path)
    photo = tmp_path / "photo.png"
    photo.write_bytes(b"\x89PNG photo")
    r = M.workflow(_ctx(u, tmp_path, "media.workflow", {"workflow": "3d_hunyuan", "values": {"1.image": str(photo), "2.seed": 7}}, {}))
    g = calls[0][2]
    assert g["1"]["inputs"]["image"] == "usine/tkt_img_photo.png" and (root / "input" / "usine" / "tkt_img_photo.png").exists()
    assert g["2"]["inputs"]["seed"] == 7 and r.outputs["values"] == {"1.image": "usine/tkt_img_photo.png", "2.seed": 7}
    assert json.loads((dirs[0] / "3d_hunyuan.api.json").read_text())["2"]["inputs"]["seed"] == 5  # the file is never changed
    with pytest.raises(AdapterError, match="unknown ComfyUI workflow"):
        M.workflow(_ctx(u, tmp_path, "media.workflow", {"workflow": "nope"}, {}))
    srv.shutdown()


def test_workflow_takes_the_image_of_an_earlier_step(u, tmp_path, monkeypatch):
    """3D line without an attached image: the image made by media.image goes into the workflow's LoadImage."""
    dirs, reg = _wf(tmp_path)
    ws = M.list_workflows(dirs, reg)
    monkeypatch.setattr(M, "list_workflows", lambda: ws)
    from fake_comfy import use

    srv, calls, root = use(monkeypatch, tmp_path)
    made = tmp_path / "made.png"
    made.write_bytes(b"\x89PNG made")
    up = {"images": [str(made)], "count": 1}
    M.workflow(_ctx(u, tmp_path, "media.workflow", {"workflow": "3d_hunyuan", "image_field": "1.image"}, {"image": up}))
    assert calls[0][2]["1"]["inputs"]["image"].startswith("usine/tkt_img_")
    srv.shutdown()


def test_untouched_image_inputs_never_keep_the_templates_picture(monkeypatch, tmp_path):
    """18/12: the multi-view 3D workflow kept 'Sans titre 4.png' (an old creation) on its second LoadImage: a character with
    nothing to do with the request. Every LoadImage the request did not fill takes the request's own picture."""
    wf = {
        "56": {"class_type": "LoadImage", "inputs": {"image": "Sans titre 1.png"}},
        "80": {"class_type": "LoadImage", "inputs": {"image": "Sans titre 4.png"}},
        "9": {"class_type": "KSampler", "inputs": {"seed": 1}},
    }
    f = tmp_path / "mv.json"
    f.write_text(json.dumps(wf))
    monkeypatch.setattr(M, "list_workflows", lambda *a, **k: [{"name": "mv", "file": str(f), "fields": []}])
    filled: list[str] = []
    g = M.build_workflow("mv", {"56.image": "photo.png"}, lambda v: f"usine/{v}", filled)
    assert g["56"]["inputs"]["image"] == "usine/photo.png" and g["80"]["inputs"]["image"] == "usine/photo.png"
    assert filled == ["80.image"] and json.loads(f.read_text()) == wf  # the file itself is never changed
    # nothing given: nothing invented
    assert M.build_workflow("mv", {}, lambda v: v)["80"]["inputs"]["image"] == "Sans titre 4.png"


def test_inventory_lists_every_file_and_says_why_one_is_not_offered(tmp_path):
    dirs, reg = _wf(tmp_path)
    inv = {w["name"]: w for w in M.inventory(dirs, reg)}
    assert inv["3d_hunyuan"]["state"] == "usable" and inv["3d_hunyuan"]["inputs"][0]["key"] == "1.image"
    assert inv["ui_format"]["state"] == "interface" and "API" in inv["ui_format"]["why_not"]
    assert inv["video_minimax"]["state"] == "paid"


def test_a_from_written_as_a_workflow_value_becomes_an_input_and_a_dependency():
    """18/12: the planner wrote "{from: gen_cartoon_image}" as the value of the 3D workflow's image field: a literal string."""
    tasks = [
        {"key": "gen", "title": "image", "capability": "media.image", "inputs": {}, "params": {}},
        {"key": "m", "title": "3D", "capability": "media.workflow", "params": {"workflow": "w", "values": {"122.image": "{from: gen}"}}},
    ]
    out = P.instantiate(tasks, "req", [])
    gen, model = out
    assert model["params"]["values"] == {} and model["params"]["image_field"] == "122.image"
    assert model["inputs"]["image"] == {"from_task": gen["id"]} and model["depends_on"] == [gen["id"]]


def test_upstream_images_are_found_through_the_steps_a_workflow_depends_on(u):
    from types import SimpleNamespace

    t = u.engine.create_ticket("x")
    img = Task(ticket_id=t.id, title="img", capability="media.image", outputs={"images": ["art_a", "art_b"]})
    judge = Task(ticket_id=t.id, title="judge", capability="content.structured", depends_on=[img.id])
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", depends_on=[judge.id])
    u.store.put(img), u.store.put(judge), u.store.put(model)
    ctx = SimpleNamespace(task=model, artifacts=u.artifacts)
    assert M._upstream_images(ctx) == ["art_a", "art_b"]

def test_a_from_written_as_a_whole_input_becomes_a_real_link():
    """18/12 (ticket): inputs.image = "{from: gen_images}" reached ComfyUI as a file name and was refused 3 times."""
    tasks = [
        {"key": "gen_images", "title": "images", "capability": "media.image", "inputs": {}, "params": {}},
        {"key": "m", "title": "3D", "capability": "media.workflow", "inputs": {"image": "{from: gen_images}"}, "params": {"workflow": "w"}},
    ]
    gen, model = P.instantiate(tasks, "req", [])
    assert model["inputs"]["image"] == {"from_task": gen["id"]} and model["depends_on"] == [gen["id"]]


def test_a_placeholder_input_image_is_replaced_by_the_upstream_picture(u, monkeypatch):
    from types import SimpleNamespace

    t = u.engine.create_ticket("x")
    img = Task(ticket_id=t.id, title="img", capability="media.image", outputs={"images": ["art_a"]})
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", depends_on=[img.id])
    u.store.put(img), u.store.put(model)
    ctx = SimpleNamespace(task=model, artifacts=u.artifacts)
    assert M._upstream_images(ctx) == ["art_a"]


def _remake_setup(u, tmp_path, goal, **extra):
    from usine.contracts import Task as ContractTask
    from usine.contracts import Ticket

    photo = u.artifacts.put_bytes("inputs/photo.png", b"\x89PNG photo", filename="photo.png")
    u.store.put(Ticket(id="tkt_photo", title="Personne en 3D", goal=goal, spec=goal))
    img = ContractTask(
        id="tsk_remake", ticket_id="tkt_photo", title="Refaire l'image", capability="media.image",
        params={"remake": True, "count": 1, "original_reference": photo.id, **extra}, inputs={"image": photo.id},
    )
    u.store.put(img)
    u.store.put(ContractTask(
        id="tsk_m3d", ticket_id="tkt_photo", title="3D", capability="media.workflow", depends_on=[img.id],
        inputs={"image": {"from_task": img.id}}, params={"workflow": "fake"},
    ))
    ctx = _ctx(u, tmp_path, "media.image", dict(img.params), dict(img.inputs))
    ctx.task = img
    return ctx


def test_a_remake_from_a_photo_starts_with_the_identity_rule_and_asks_for_no_low_poly_by_itself(u, tmp_path, monkeypatch):
    """23/12 (ticket 3D d'une personne): the redesign drew a stranger in low-poly facets. The rule is not part of the style."""
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    ctx = _remake_setup(u, tmp_path, "Un modèle 3D complet de cette personne, d'après la photo")
    M.image(ctx)
    prompt = calls[0][2]["7"]["inputs"]["prompt"]
    assert prompt.startswith(M.IDENTITY_RULE) and "same face, hairstyle, outfit" in prompt
    assert "low-poly" not in prompt.lower() and "faceted" not in prompt.lower() and "no wireframe" in prompt.lower()
    srv.shutdown()


def test_low_poly_is_kept_when_the_request_asks_for_it(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    M.image(_remake_setup(u, tmp_path, "Un modèle 3D low-poly de cette personne, d'après la photo"))
    sent = calls[0][2]["7"]["inputs"]["prompt"]
    assert "low-poly" in sent.lower() and sent.startswith(M.IDENTITY_RULE)
    srv.shutdown()


def test_the_identity_rule_survives_the_rewrite_of_the_prompt(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    monkeypatch.setattr(M, "ask_json", lambda *a, **k: {"prompt": "anime style, standing"})
    ctx = _remake_setup(u, tmp_path, "Un modèle 3D de cette personne", feedback="style anime, debout", suffix="plain white background")
    M.image(ctx)
    sent = calls[0][2]["7"]["inputs"]["prompt"]
    assert sent.startswith(M.IDENTITY_RULE) and "anime style, standing" in sent
    srv.shutdown()


def test_an_image_without_reference_gets_no_identity_rule(u, tmp_path, monkeypatch):
    from fake_comfy import use

    srv, calls, _root = use(monkeypatch, tmp_path)
    M.image(_ctx(u, tmp_path, "media.image", {"count": 1}, {"request": "un dragon"}))
    assert M.IDENTITY_RULE not in calls[0][1]
    srv.shutdown()


def test_a_seed_saved_in_the_template_is_renewed_at_every_run(monkeypatch, tmp_path):
    """24/12: Hunyuan 2.1 redid the same computation each time (same seed, same triangle count): a retry cannot be identical.
    A seed the request set is kept; the template file and the other fields are never changed."""
    wf = {
        "2": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
        "7": {"class_type": "KSampler", "inputs": {"seed": 808313731140526, "cfg": 20, "steps": 30}},
        "8": {"class_type": "RandomNoise", "inputs": {"noise_seed": 5}},
        "9": {"class_type": "KSampler", "inputs": {"seed": ["3", 0]}},
    }
    f = tmp_path / "h.json"
    f.write_text(json.dumps(wf))
    monkeypatch.setattr(M, "list_workflows", lambda *a, **k: [{"name": "h", "file": str(f), "fields": []}])
    seen = {M.build_workflow("h", {}, lambda v: v)["7"]["inputs"]["seed"] for _ in range(4)}
    assert len(seen) > 1 and 808313731140526 not in seen
    g = M.build_workflow("h", {}, lambda v: v)
    assert g["7"]["inputs"]["cfg"] == 20 and g["7"]["inputs"]["steps"] == 30 and g["8"]["inputs"]["noise_seed"] != 5
    assert g["9"]["inputs"]["seed"] == ["3", 0]  # a linked seed is not a number
    assert M.build_workflow("h", {"7.seed": 42}, lambda v: v)["7"]["inputs"]["seed"] == 42
    assert M.build_workflow("h", {}, lambda v: v, vary_seeds=False)["7"]["inputs"]["seed"] == 808313731140526
    assert json.loads(f.read_text()) == wf
