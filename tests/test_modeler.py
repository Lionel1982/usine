"""17/12, owner: the factory knows what each ComfyUI workflow does, the 3D modeler agent chooses, the judge reviews a 3D model
by itself, a refused model is made again with another workflow, and what the review said is learnt."""

import json
import struct
from datetime import UTC

import pytest
from test_orchestration import py_component

from usine import modeler, review, skills
from usine.adapters import Result
from usine.app import build
from usine.config import load
from usine.contracts import Task, Ticket, TicketStatus

GREY = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}}, "9": {"class_type": "SaveGLB", "inputs": {}}}
FULL = {**GREY, "5": {"class_type": "ApplyTextureToMesh", "inputs": {}}, "6": {"class_type": "UNETLoader", "inputs": {"unet_name": "nothere.safetensors"}}}


def glb(textured: bool) -> bytes:
    j = {
        "accessors": [{"count": 30}, {"count": 90}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, **({"TEXCOORD_0": 0, "NORMAL": 0} if textured else {})}, "indices": 1}]}],
        "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}} if textured else {}}],
        "images": [{}] if textured else [],
    }
    body = json.dumps(j).encode()
    body += b" " * (-len(body) % 4)
    return b"glTF" + struct.pack("<II", 2, 20 + len(body)) + struct.pack("<I", len(body)) + b"JSON" + body


def test_a_profile_says_what_a_workflow_gives_and_what_is_missing(tmp_path):
    grey = modeler.profile_of("grey", GREY, tmp_path)
    assert grey["gives"] == "3d" and "grey" in grey["traits"] and grey["available"]
    full = modeler.profile_of("full", FULL, tmp_path)
    assert "textured" in full["traits"] and full["missing_models"] == ["nothere.safetensors"] and not full["available"]
    (tmp_path / "diffusion_models").mkdir()
    (tmp_path / "diffusion_models" / "nothere.safetensors").write_bytes(b"x")
    assert modeler.profile_of("full", FULL, tmp_path)["available"]


def test_a_workflow_with_missing_models_is_never_chosen(tmp_path):
    ws = [
        {"name": n, "fields": [{"key": "1.image", "node": "LoadImage"}], "profile": modeler.profile_of(n, g, tmp_path)}
        for n, g in (("grey", GREY), ("full", FULL))
    ]
    assert [r["workflow"]["name"] for r in modeler.rank(ws, "une figurine", True)] == ["grey"]


def test_glb_facts_are_read_from_the_file(tmp_path):
    (tmp_path / "a.glb").write_bytes(glb(False))
    (tmp_path / "b.glb").write_bytes(glb(True))
    a, b = modeler.glb_facts(tmp_path / "a.glb"), modeler.glb_facts(tmp_path / "b.glb")
    assert a["triangles"] == 30 and not a["uv"] and not a["base_colour_texture"]
    assert b["uv"] and b["base_colour_texture"]
    assert "NO colour" in modeler.facts_text("a.glb", a)


def _glb_two_triangles() -> bytes:
    """One mesh whose single primitive contains two separate triangles far apart (two objects in one file)."""
    positions = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 5.0, 0.0, 0.0, 6.0, 0.0, 0.0, 5.0, 1.0, 0.0]
    indices = [0, 1, 2, 3, 4, 5]
    pos_bytes, idx_bytes = struct.pack("<18f", *positions), struct.pack("<6I", *indices)
    j = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(pos_bytes) + len(idx_bytes)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_bytes)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 6, "type": "VEC3", "min": [0.0, 0.0, 0.0], "max": [6.0, 1.0, 0.0]},
            {"bufferView": 1, "componentType": 5125, "count": 6, "type": "SCALAR"},
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
    }
    body = json.dumps(j).encode()
    body += b" " * (-len(body) % 4)
    binary = pos_bytes + idx_bytes
    chunks = struct.pack("<I", len(body)) + b"JSON" + body + struct.pack("<I", len(binary)) + b"BIN\0" + binary
    return b"glTF" + struct.pack("<II", 2, 12 + len(chunks)) + chunks


def test_a_single_mesh_can_hold_several_models(tmp_path):
    """22/12 (golem): nodes=1, meshes=1 is not proof of one object; the geometry itself must be counted."""
    path = tmp_path / "two.glb"
    path.write_bytes(_glb_two_triangles())
    facts = modeler.glb_facts(path)
    assert facts["triangles"] == 2
    groups = modeler.glb_object_groups(path)
    assert len(groups) == 2 and all(g["vertices"] == 3 for g in groups)
    assert abs(groups[0]["diagonal"] - groups[1]["diagonal"]) < 1e-6  # two comparable copies spaced apart


def test_the_review_blocks_a_glb_holding_several_models_in_one_object(tmp_path, monkeypatch):
    """The deterministic review check does not need a model: the geometry itself proves the file has several objects."""
    import time

    from usine.adapters.base import RunContext
    from usine.contracts import Task as ContractTask

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    try:
        ticket = app.engine.create_ticket("Créer un golem")
        art = app.artifacts.put_bytes(
            "result/golem.glb", _glb_two_triangles(), filename="golem.glb", ticket_id=ticket.id, kind="file", mime="model/gltf-binary"
        )
        task = ContractTask(
            ticket_id=ticket.id, title="3D", capability="media.workflow", params={"workflow": "fake"},
            outputs={"files": [art.id]},
        )
        app.store.put(task)
        ctx = RunContext(
            task=task, inputs={}, run_id="run_c", workdir=tmp_path, artifacts=app.artifacts, deadline=time.monotonic() + 60,
            settings=app.settings,
        )
        items = review._model_defects(ctx)
        blocks = [i for i in items if "2 separate large objects" in i["text"]]
        assert blocks and blocks[0]["fact"] is True
        assert "several separate solid groups" in blocks[0]["argument"] and "multi-view sheet" in blocks[0]["argument"]
    finally:
        app.close()


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    ws = [
        {"name": "wf_grey", "title": "Grey", "fields": [{"key": "1.image", "node": "LoadImage"}], "profile": modeler.profile_of("wf_grey", GREY)},
        {"name": "wf_full", "title": "Full", "fields": [{"key": "1.image", "node": "LoadImage"}], "profile": {**modeler.profile_of("wf_full", GREY), "traits": ["textured", "uv", "coloured"]}},
    ]
    monkeypatch.setattr("usine.builtins.studio_media.list_workflows", lambda *a, **k: ws)
    # the judge's model is never called: the 3D defects are read from the file
    monkeypatch.setattr(review, "ask_json", lambda ctx, role, prompt, schema, **kw: {"experts": [{"name": "Expert modeleur 3D", "focus": "model"}]} if schema is review.PANEL_SCHEMA else {"summary": "ok", "items": []})
    for cid in ("builtin.judge", "builtin.expert", "builtin.verdict"):
        app.registry.components[cid].requirements.gpu_vram_mb = 0
        app.registry.components[cid].requirements.exclusive = []
        app.registry.components[cid].execution.config.pop("check", None)
    monkeypatch.setattr(modeler, "preview", lambda *a, **k: None)
    app.registry.set_enabled("builtin.comfy-workflow", False)
    made = []

    def workflow(ctx):
        name = ctx.params["workflow"]
        made.append(name)
        a = ctx.save_text("result/model.glb", "")
        p = ctx.artifacts.path(a)
        p.write_bytes(glb(name == "wf_full"))
        return Result(outputs={"files": [a.id], "workflow": name, "values": ctx.params.get("values") or {}})

    py_component(app, "wf-stand-in", "media.workflow", workflow, quality=0.9)
    app.made = made
    yield app
    app.close()


def test_a_grey_model_is_refused_made_again_with_another_workflow_and_learnt(u):
    t = u.engine.create_ticket("Une figurine de guerrier")
    u.engine.activate(t.id)
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", params={"workflow": "wf_grey", "values": {"1.image": "x.png"}})
    judge = Task(ticket_id=t.id, title="Juge", capability="review.panel", depends_on=[model.id])
    u.engine.add_tasks(t.id, [model, judge])
    u.orchestrator.run_until_idle(60)
    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE
    assert u.made == ["wf_grey", "wf_full"]
    verdicts = sorted(review.view(u.store, t.id)["verdicts"], key=lambda v: v["round"])
    assert [v["decision"] for v in verdicts] == ["redo", "accepted"]
    rows = modeler.history(skills.journal(u.settings.home))
    assert [(r["workflow"], r["ok"]) for r in rows] == [("wf_grey", False), ("wf_full", True)]
    assert "character" in rows[0]["tags"]


def test_nothing_left_to_try_ends_with_reservations(u):
    t = u.engine.create_ticket("Une figurine de guerrier")
    u.engine.activate(t.id)
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", params={"workflow": "wf_grey", "values": {"1.image": "x.png"}})
    judge = Task(ticket_id=t.id, title="Juge", capability="review.panel", depends_on=[model.id])
    u.engine.add_tasks(t.id, [model, judge])
    u.orchestrator.run_until_idle(60)
    assert review.redo_steps(u.store, t.id, [], "x", u.settings.home) == []  # both tried


# ---------------------------------------------------------------- 18/12: the choice rests on what the factory measured

def _wf(name, graph):
    return {"name": name, "title": name, "fields": [{"key": "1.image", "node": "LoadImage"}], "profile": modeler.profile_of(name, graph)}


UNKNOWN_TEXTURING = {**GREY, "7": {"class_type": "SomeNewTextureNode", "inputs": {}}}  # the code does not know this node: it looks grey


def _row(workflow, ok, tags, facts=None, at="2026-12-01T00:00:00+00:00"):
    detail = modeler._facts_code(facts) + ("accepted" if ok else "refused")
    return {"workflow": workflow, "ok": ok, "tags": tags, "detail": detail, "at": at, "facts": modeler._parse_facts(detail)}


def test_measured_files_correct_a_wrong_first_guess_without_naming_anyone():
    old, new = _wf("old", FULL_KNOWN), _wf("new", UNKNOWN_TEXTURING)
    assert [r["workflow"]["name"] for r in modeler.rank([old, new], "une figurine", True)] == ["old", "new"]  # the guess: new looks grey
    tags = modeler.request_tags("une figurine", True)
    good = {"base_colour_texture": True, "uv": True, "vertex_colours": False, "normals": True, "triangles": 90000}
    grey = {"base_colour_texture": False, "uv": False, "vertex_colours": False, "normals": False, "triangles": 800000}
    rows = [_row("new", True, tags, good)] * 3 + [_row("old", False, tags, grey)] * 2
    assert modeler.best([old, new], "une figurine", True, rows)["workflow"]["name"] == "new"


def test_recent_verdicts_weigh_more_so_a_newcomer_can_take_over():
    a, b = _wf("a", FULL_KNOWN), _wf("b", FULL_KNOWN)
    tags = modeler.request_tags("une figurine", True)
    rows = [_row("a", True, tags)] * 4 + [_row("a", False, tags)] * 2 + [_row("b", True, tags)] * 2  # a was good, then went bad
    assert modeler.best([a, b], "une figurine", True, rows)["workflow"]["name"] == "b"


def test_trials_needed_lists_new_and_under_tested_and_stale_without_preferring_one():
    from datetime import datetime

    a, b, c = _wf("a", FULL_KNOWN), _wf("b", FULL_KNOWN), _wf("c", FULL_KNOWN)
    tags = modeler.request_tags("une figurine", True)
    rows = [_row("a", True, tags, at="2026-12-17T00:00:00+00:00")] * 3 + [_row("b", True, tags, at="2026-10-01T00:00:00+00:00")] * 3
    need = modeler.trials_needed([a, b, c], rows, tags, now=datetime(2026, 12, 18, tzinfo=UTC))
    assert [(n["workflow"]["name"], n["rank"]) for n in need] == [("c", 0), ("b", 2)]  # c never judged, b's last verdict is 78 days old
    assert "nouveau" in need[0]["reason"] and "jours" in need[1]["reason"]


def test_learn_keeps_what_the_file_contained(tmp_path):
    tags = modeler.request_tags("une figurine", True)
    facts = {"base_colour_texture": True, "uv": True, "vertex_colours": False, "normals": False, "triangles": 1234}
    modeler.learn(tmp_path, "w", True, tags, "t", "accepted", facts)
    rows = modeler.history(skills.journal(tmp_path))
    assert rows[0]["facts"] == {"tex": 1, "uv": 1, "col": 0, "nor": 0, "tri": 1234} and rows[0]["detail"].endswith("accepted")

FULL_KNOWN = {**GREY, '5': {'class_type': 'ApplyTextureToMesh', 'inputs': {}}}


# ---------------------------------------------------------------- 18/12: the night exploration

def test_exploration_replays_a_real_request_with_the_workflow_that_lacks_verdicts():
    from usine import exploration3d as X

    a, b = _wf("a", FULL_KNOWN), _wf("b", FULL_KNOWN)
    case = {"ticket": "tkt_1", "title": "figurine", "goal": "une figurine de guerrier", "attachments": ["art_1"], "project_id": None}
    tags = modeler.request_tags(case["goal"], True)
    rows = [_row("a", True, tags)] * 3
    pick = X.next_trial([case], [a, b], rows, set())
    assert pick["workflow"]["name"] == "b" and "nouveau" in pick["reason"]
    assert X.next_trial([case], [a, b], rows, {"tkt_1|b"}) is None  # already replayed: nothing more until the evidence ages


def test_exploration_only_runs_at_night():
    from usine import exploration3d as X

    assert X.in_window(23) and X.in_window(3) and not X.in_window(12) and not X.in_window(7)


def test_every_workflow_tried_makes_the_source_picture_again_before_giving_up(u):
    """18/12 (the owner: « pas normal que l'usine ne cherche pas à réussir »): after every workflow, the photo is restyled again with what
    the judge said and the best workflow runs on it; only after MAX_REMAKES such tries is it a real exhaustion."""
    photo = u.artifacts.put_bytes("inputs/p.png", b"\x89PNG", filename="p.png")
    req = u.engine.create_request("Une figurine de guerrier", attachments=[photo.id])
    t = u.engine.intake(req.id, title="Une figurine de guerrier")
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", params={"workflow": "wf_grey", "values": {"1.image": photo.id}})
    judge = Task(ticket_id=t.id, title="Juge", capability="review.panel", depends_on=[model.id])
    u.engine.add_tasks(t.id, [model, judge])
    u.orchestrator.run_until_idle(60)
    assert u.made[:2] == ["wf_grey", "wf_full"]  # both workflows were tried
    steps = review.redo_steps(u.store, t.id, [], "posture à corriger", u.settings.home)
    assert [s["capability"] for s in steps][:2] == ["media.image", "media.workflow"]
    image, again = steps[0], steps[1]
    assert image["inputs"]["image"] == photo.id and image["params"]["remake"] and "posture à corriger" in image["params"]["feedback"]
    assert again["inputs"]["image"] == {"from_task": image["id"]} and again["depends_on"] == [image["id"]]
    for _ in range(review.MAX_REMAKES):
        u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="img", capability="media.image", params={"remake": True})])
    assert review.redo_steps(u.store, t.id, [], "x", u.settings.home) == []  # a real exhaustion


def test_a_detail_refusal_retouches_the_generated_reference_with_the_same_workflow(u):
    """23/12: after the faithful rework, a detail complaint must correct the factory's own reference, not restart from the photo."""
    photo = u.artifacts.put_bytes("inputs/p.png", b"\x89PNG", filename="p.png")
    req = u.engine.create_request("modele 3D", attachments=[photo.id])
    t = u.engine.intake(req.id, title="modele 3D")
    ref = u.artifacts.put_bytes("result/image_1.png", b"\x89PNG", filename="image_1.png", ticket_id=t.id)
    maker = Task(ticket_id=t.id, title="Comprendre le sujet et préparer la référence 3D", capability="media.image",
                 status="succeeded", outputs={"images": [ref.id], "prompt": "Clean full body anime character, red tie, round badge, face visible"})
    u.store.put(maker)
    glb = u.artifacts.put_bytes("result/model.glb", b"glTF", filename="model.glb", ticket_id=t.id)
    model = Task(ticket_id=t.id, title="Modèle 3D", capability="media.workflow", status="succeeded", depends_on=[maker.id],
                 inputs={"image": {"from_task": maker.id}}, params={"workflow": "wf_full", "image_field": "1.image", "values": {}},
                 outputs={"files": [glb.id], "workflow": "wf_full"})
    u.store.put(model)
    asked = "Les détails ne sont pas bons : la cravate doit être rouge et le badge plus arrondi."
    steps = review.redo_steps(u.store, t.id, ["tsk_verdict"], asked, u.settings.home)
    assert [s["capability"] for s in steps][:2] == ["media.image", "media.workflow"]
    edit, again = steps[0], steps[1]
    assert edit["params"]["partial_edit"] is True and edit["params"]["feedback"] == asked
    assert edit["inputs"] == {"image": ref.id} and edit["inputs"]["image"] != photo.id  # the proposal, not the original photo
    assert edit["params"]["prompt"].startswith("Clean full body anime character") and not edit["params"].get("remake")
    assert again["params"]["workflow"] == "wf_full" and again["params"]["image_field"] == "1.image"
    assert again["inputs"] == {"image": {"from_task": edit["id"]}} and again["depends_on"] == [edit["id"]]


def test_a_grey_or_cut_model_does_not_go_to_reference_retouch(u):
    """24/12: retouching the reference cannot paint a grey workflow or add a missing leg: those go to another workflow."""
    req = u.engine.create_request("modele 3D")
    t = u.engine.intake(req.id, title="modele 3D")
    ref = u.artifacts.put_bytes("result/concept_art.png", b"\x89PNG", filename="concept_art.png", ticket_id=t.id)
    maker = Task(ticket_id=t.id, title="Concept art", capability="media.image", status="succeeded",
                 outputs={"images": [ref.id], "prompt": "A complete anime character"})
    u.store.put(maker)
    glb = u.artifacts.put_bytes("result/model.glb", b"glTF", filename="model.glb", ticket_id=t.id)
    model = Task(ticket_id=t.id, title="Modele 3D", capability="media.workflow", status="succeeded", depends_on=[maker.id],
                 inputs={"image": {"from_task": maker.id}}, params={"workflow": "wf_full", "image_field": "1.image"},
                 outputs={"files": [glb.id], "workflow": "wf_full"})
    u.store.put(model)
    asked = ("result/model.glb: the 3D model has no colour and no texture (plain grey mesh). "
             "Le modèle présente une anomalie anatomique : une jambe gauche est absente ou mal représentée.")
    steps = review.redo_steps(u.store, t.id, ["tsk_verdict"], asked, u.settings.home)
    assert steps and not any(s.get("params", {}).get("partial_edit") for s in steps)
    assert steps[0]["capability"] == "media.workflow"  # another workflow, not a useless retouch

def test_the_judge_sees_the_files_of_the_step_it_judges_not_the_whole_delivery(u):
    """18/12 (the owner, vague 4): the experts judged old models and the first pictures by name instead of the artifact just made."""
    photo = u.artifacts.put_bytes("inputs/p.png", b"\x89PNG", filename="p.png")
    req = u.engine.create_request("Une figurine de guerrier", attachments=[photo.id])
    t = u.engine.intake(req.id, title="Une figurine de guerrier")
    u.artifacts.put_bytes("result/old.glb", b"glTF", filename="old.glb", ticket_id=t.id)
    img = u.artifacts.put_bytes("result/image_1.png", b"\x89PNG1", filename="i1.png", ticket_id=t.id)
    new = u.artifacts.put_bytes("result/new.glb", b"glTF", filename="new.glb", ticket_id=t.id)
    maker = Task(ticket_id=t.id, title="img", capability="media.image", status="succeeded", outputs={"images": [img.id]})
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", depends_on=[maker.id], status="succeeded",
                 outputs={"files": [new.id], "workflow": "wf_full"})
    u.store.put(maker)
    u.store.put(model)
    names = list(review._current(u.store, t.id))
    assert "result/old.glb" not in names and "result/new.glb" in names and "source/result/image_1.png" in names


def test_the_judge_notices_pictures_asked_first_that_were_never_made(u):
    """18/12 (the owner, ticket): a missing prerequisite step sends the work back to the pictures, not to another workflow."""
    photo = u.artifacts.put_bytes("inputs/p.png", b"\x89PNG", filename="p.png")
    text = "Génère 3 images cartoon de cette personne puis génère une modélisation 3D d'une de ces images"
    req = u.engine.create_request(text, attachments=[photo.id])
    t = u.engine.intake(req.id, title="Rémi")
    done = Task(ticket_id=t.id, title="3D", capability="media.workflow", status="succeeded",
                params={"workflow": "wf_full", "values": {"1.image": photo.id}}, outputs={"workflow": "wf_full", "files": []})
    u.store.put(done)
    assert review._missing_images(u.store, t.id) == 3
    steps = review.redo_steps(u.store, t.id, ["tsk_x"], "x", u.settings.home)
    assert [s["capability"] for s in steps][:2] == ["media.image", "media.workflow"]
    assert steps[0]["params"]["count"] == 3 and steps[0]["params"]["prerequisite"] and not steps[0]["params"].get("remake")
    assert steps[0]["inputs"]["image"] == photo.id
    u.store.put(Task(ticket_id=t.id, title="img", capability="media.image", status="succeeded"))
    assert review._missing_images(u.store, t.id) == 0  # made now: no loop


# ---------------------------------------------------------------- 23/12: Hunyuan and complete people on a photo (the owner)

def _hunyuan_pair():
    return [_wf("3d_hunyuan_photo", GREY), _wf("3d_other", GREY)]  # same profile: only the starting knowledge can tell them apart


def test_a_person_is_a_character_whatever_the_typing_slip():
    for text in ("modélisation 3D complète de cette personne", "cette perrsonne", "cette pers+onne en 3D", "a woman in a dress", "une femme debout",
                 "portrait en pied", "le corps complet de la fille", "this person", "a full body man"):
        assert modeler.request_tags(text, True) == ["photo", "character"], text
    for text in ("une figurine de dragon", "le corps d'un golem de pierre", "un arbre", "a rock"):
        assert modeler.request_tags(text, True) == ["photo", "object"], text


def test_the_starting_knowledge_puts_hunyuan_behind_on_a_person_on_a_photo_and_says_why():
    ranked = modeler.rank(_hunyuan_pair(), "modélisation 3D complète de cette personne", True, [])
    assert [r["workflow"]["name"] for r in ranked] == ["3d_other", "3d_hunyuan_photo"]
    hunyuan = ranked[1]
    assert "savoir de départ (the owner, 23/12)" in hunyuan["why"] and hunyuan["score"] < ranked[0]["score"]
    page = modeler.standings(_hunyuan_pair(), [], ["photo", "character"])
    assert "savoir de départ" in next(r for r in page if r["workflow"] == "3d_hunyuan_photo")["why"]


def test_the_starting_knowledge_never_touches_a_simple_organic_subject():
    with_prior = modeler.rank(_hunyuan_pair(), "une figurine de dragon", True, [])
    saved = modeler.PRIORS
    try:
        modeler.PRIORS = []
        without = modeler.rank(_hunyuan_pair(), "une figurine de dragon", True, [])
    finally:
        modeler.PRIORS = saved
    assert [(r["workflow"]["name"], r["score"], r["why"]) for r in with_prior] == [(r["workflow"]["name"], r["score"], r["why"]) for r in without]


def test_real_successes_on_that_kind_of_request_lift_hunyuan_back():
    wins = [_row("3d_hunyuan_photo", True, ["photo", "character"], at=f"2026-12-2{i}T00:00:00+00:00") for i in range(3)]
    ranked = modeler.rank(_hunyuan_pair(), "cette personne", True, wins)
    assert ranked[0]["workflow"]["name"] == "3d_hunyuan_photo"


def test_real_failures_keep_hunyuan_behind_on_a_person():
    rows = [_row("3d_hunyuan_photo", False, ["photo", "character"])]
    ranked = modeler.rank(_hunyuan_pair(), "cette personne", True, rows)
    assert ranked[-1]["workflow"]["name"] == "3d_hunyuan_photo"


def test_a_refusal_for_a_budget_written_in_that_request_does_not_count_against_the_engine():
    rows = modeler.history([
        {"skill": modeler.SKILL, "component": "3d_a", "ok": False, "goal": "photo,object|golem",
         "detail": "F:tex=1;uv=1;col=0;nor=1;tri=699502|Le mod\u00e8le d\u00e9passe la limite de 5000 triangles."},
    ] * 5)
    assert all(r["constraint_only"] for r in rows)
    score, _ = modeler._experience(rows, "3d_a", ["text", "character"])
    assert score == 0.0


def test_colour_is_not_a_defect_for_a_model_made_to_be_printed():
    grey = {"tex": 0, "uv": 1, "col": 0, "nor": 1}
    assert modeler.measured_score(grey) < 0 < modeler.measured_score(grey, colour_matters=False)
    assert modeler.PRINT_USE.search("figurine 3D imprimable") and not modeler.PRINT_USE.search("un golem pour un jeu")


def test_the_factory_never_excludes_an_engine_for_its_licence():
    assert not hasattr(modeler, "LICENCE_EXCLUDED")


def test_verdicts_older_than_the_workflow_file_weigh_a_small_share():
    from datetime import UTC, datetime

    rows = [{"workflow": "w", "ok": False, "tags": ["text", "character"], "detail": "x", "at": "2026-12-24T05:00:00+00:00"}] * 4
    newer = datetime(2026, 12, 24, 7, 55, tzinfo=UTC)
    older = datetime(2026, 12, 20, tzinfo=UTC)
    full = modeler._experience(rows, "w", ["text", "character"], older)[0]
    stale = modeler._experience(rows, "w", ["text", "character"], newer)[0]
    assert full == modeler._experience(rows, "w", ["text", "character"])[0]
    assert full < stale < 0
