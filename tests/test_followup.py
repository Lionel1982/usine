"""16/12, owner: « ajoute des illustrations pour chaque créature » written on a delivered game did nothing. What is asked on
a delivered request is its next version, and requests can be grouped in a project."""

import pytest
from test_orchestration import py_component

from usine import followup
from usine.adapters import AdapterError, Result
from usine.adapters.base import RunContext
from usine.app import build
from usine.builtins.software import binary_files, load_project
from usine.builtins.studio_media import _save_as
from usine.config import load
from usine.contracts import Artifact, Task, Ticket, TicketStatus
from usine.web import Api


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def delivered(u, files):
    t = u.engine.create_ticket("Mini creature game")
    u.engine.activate(t.id)
    step = Task(ticket_id=t.id, title="write", capability="text.generate")
    py_component(u, "gen", "text.generate", lambda ctx: Result(outputs={}))
    u.engine.add_tasks(t.id, [step])
    u.orchestrator.run_until_idle(10)
    for name, data in files.items():
        u.artifacts.put_bytes(name, data, ticket_id=t.id)
    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE
    return t


GAME = {"app/index.html": b"<h1>game</h1>", "app/logic.js": b"class Creature {}", "delivery.zip": b"PK"}


def test_writing_on_a_delivered_request_starts_its_next_version(u):
    old = delivered(u, GAME)
    sent = Api(u).post_message({"text": "add a picture for each creature", "ticket_id": old.id, "author": "owner"})
    new = u.store.require(Ticket, sent["followup"]["id"])
    assert new.title == "v2 : Mini creature game" and new.status == TicketStatus.ACTIVE
    assert sorted(followup.delivered_files(u.artifacts, new.id)) == ["app/index.html", "app/logic.js"]
    (plan,) = u.store.find(Task, ticket_id=new.id)
    assert plan.inputs["followup"] and plan.inputs["request"].startswith("add a picture for each creature")
    assert "class Creature" in plan.inputs["request"] and "do not start over" in plan.inputs["request"]
    assert u.store.require(Ticket, old.id).status == TicketStatus.DONE  # the delivery is untouched
    assert [v["version"] for v in followup.versions(u.store, old.id)] == [1, 2]
    assert Api(u).ticket(new.id)["versions"][0]["ticket_id"] == old.id


def test_only_a_delivered_request_gets_a_new_version(u):
    t = u.engine.create_ticket("in progress")
    u.engine.activate(t.id)
    assert "followup" not in Api(u).post_message({"text": "be careful", "ticket_id": t.id})
    with pytest.raises(ValueError):
        followup.start(u.engine, u.artifacts, t.id, "more")


def test_pictures_of_a_program_are_kept_and_never_read_as_text(u):
    t = delivered(u, GAME | {"app/assets/cat.png": b"\x89PNG\r\n\x1a\n\xff"})
    ctx = RunContext.__new__(RunContext)
    ctx.task, ctx.artifacts = Task(ticket_id=t.id, title="x", capability="software.change"), u.artifacts
    files = load_project(ctx, "app")
    assert sorted(files) == ["index.html", "logic.js"]
    assert binary_files(ctx, "app", files) == ["assets/cat.png"]
    assert _save_as("app/assets/cat.png") == "app/assets/cat"
    with pytest.raises(AdapterError):
        _save_as("../outside")


def test_a_project_groups_requests_and_their_versions(u):
    old = delivered(u, GAME)
    new = followup.start(u.engine, u.artifacts, old.id, "add sounds")
    api = Api(u)
    first, second = api.create_project({"name": "Créatures"}), api.create_project({"name": "Créatures"})
    assert first["id"] == "creatures" and second["id"] == "creatures-2"
    api.ticket_action(old.id, {"action": "set_project", "project_id": "creatures"})
    assert u.store.require(Ticket, new.id).project_id == "creatures"
    (listed,) = [p for p in api.projects() if p["id"] == "creatures"]
    assert {x["id"] for x in listed["tickets"]} == {old.id, new.id}
    api.ticket_action(new.id, {"action": "set_project", "project_id": ""})
    assert u.store.require(Ticket, old.id).project_id is None


def test_restarting_from_an_older_version_sets_the_later_ones_aside(u):
    v1 = delivered(u, GAME)
    v2 = followup.start(u.engine, u.artifacts, v1.id, "add sounds")
    u.store.put(u.store.require(Ticket, v2.id).model_copy(update={"status": TicketStatus.DONE}))
    v3 = followup.start(u.engine, u.artifacts, v1.id, "go on from v1, but darker", restart=True)  # v2 is set aside
    vs = {v["version"]: v for v in followup.versions(u.store, v1.id)}
    assert sorted(vs) == [1, 2, 3] and vs[3]["of"] == v1.id and vs[3]["ticket_id"] == v3.id
    assert vs[2]["abandoned"]["by"] == v3.id and vs[1]["abandoned"] is None and vs[3]["abandoned"] is None
    assert followup.notes(u.store, v1.id)[0]["text"] == "go on from v1, but darker"
    assert sorted(followup.delivered_files(u.artifacts, v3.id)) == ["app/index.html", "app/logic.js"]
    data = Api(u).lineage(v3.id)
    assert [v["version"] for v in data["versions"]] == [1, 2, 3] and data["versions"][1]["abandoned"]


def test_a_controller_dropped_on_a_step_becomes_a_step_that_waits_for_it(u):
    t = u.engine.create_ticket("Figurine")
    u.engine.activate(t.id)
    first = Task(ticket_id=t.id, title="Image du personnage", capability="media.image")
    u.engine.add_tasks(t.id, [first])
    out = Api(u).ticket_action(t.id, {"action": "attach", "kind": "controleur", "agent": "Expert graphiste", "text": "vérifie les mains", "task": first.id})
    new = u.store.require(Task, out["step"])
    assert new.capability == "review.expert" and new.depends_on == [first.id] and "vérifie les mains" in new.params["expert"]["focus"]
    assert Api(u).ticket(t.id)["attachments"][first.id][0]["agent"] == "Expert graphiste"
    with pytest.raises(ValueError):
        Api(u).ticket_action(t.id, {"action": "attach", "kind": "inconnu", "agent": "x", "task": first.id})

def test_a_new_version_of_a_3d_model_keeps_the_owners_original_photo(u):
    """18/12 (the owner: « je dois relancer moi-même »): v2 had only .glb files, no picture, so the planner asked for the photo and waited."""
    photo = u.artifacts.put_bytes("inputs/photo.png", b"\x89PNG", filename="photo.png")
    req = u.engine.create_request("une figurine pixar", attachments=[photo.id])
    t = u.engine.intake(req.id, title="figurine")
    py_component(u, "gen3d", "plan.request", lambda ctx: Result(outputs={}))
    u.orchestrator.run_until_idle(10)
    u.artifacts.put_bytes("result/a.glb", b"glTF", ticket_id=t.id)
    u.store.put(u.store.require(Ticket, t.id).model_copy(update={"status": TicketStatus.DONE}))
    new = followup.start(u.engine, u.artifacts, t.id, "on recommence")
    (plan,) = u.store.find(Task, ticket_id=new.id)
    assert photo.id in plan.inputs["attachments"]
    assert any(u.artifacts.store.get(Artifact, aid) and u.artifacts.store.get(Artifact, aid).name.endswith(".glb") for aid in plan.inputs["attachments"])
    assert plan.inputs["line"] == ""
    assert u.store.require(type(req), new.request_id).attachments == [photo.id]


def test_a_remark_on_a_file_is_kept_and_given_to_model_steps(u):
    t = u.engine.create_ticket("Perso")
    u.engine.activate(t.id)
    gen = Task(ticket_id=t.id, title="Génération de l'image", capability="media.image")
    u.engine.add_tasks(t.id, [gen])
    pic = u.artifacts.put_bytes("result/image_2.png", b"x", ticket_id=t.id, task_id=gen.id, kind="image", mime="image/png")
    Api(u).ticket_action(t.id, {"action": "comment", "text": "sourire plus marqué", "artifact": pic.id})
    Api(u).ticket_action(t.id, {"action": "comment", "text": "plus sombre", "task": gen.id})
    assert [n["text"] for n in Api(u).ticket(t.id)["notes"][pic.id]] == ["sourire plus marqué"]
    text = followup.remarks_text(u.store, t.id)
    assert "« result/image_2.png »: sourire plus marqué" in text and "« Génération de l'image »: plus sombre" in text
    with pytest.raises(ValueError):
        Api(u).ticket_action(t.id, {"action": "comment", "text": " ", "task": gen.id})

def test_start_over_takes_the_prompt_again_from_zero_and_keeps_the_old_path_as_abandoned(u):
    """18/12 (the owner: « annuler tout et recommencer avec le prompt d'origine »)."""
    photo = u.artifacts.put_bytes("inputs/photo.png", b"\x89PNG", filename="photo.png")
    req = u.engine.create_request("une figurine pixar", attachments=[photo.id])
    old = u.engine.intake(req.id, title="figurine", priority=3)
    u.artifacts.put_bytes("result/a.glb", b"glTF", ticket_id=old.id)
    api = Api(u)
    assert api.ticket(old.id)["prompt"] == "une figurine pixar"
    new = api.ticket_action(old.id, {"action": "start_over", "text": "une figurine pixar, plus petite"})
    assert new["title"] == "v2 : figurine" and new["status"] == "active" and new["priority"] == 3
    assert u.store.require(Ticket, old.id).status == TicketStatus.PAUSED  # stopped, not erased
    (plan,) = u.store.find(Task, ticket_id=new["id"])
    assert plan.inputs["request"].startswith("une figurine pixar, plus petite") and plan.inputs["attachments"] == [photo.id]
    assert followup.delivered_files(u.artifacts, new["id"]) == {}  # nothing of the old run is carried over
    vs = {v["version"]: v for v in followup.versions(u.store, old.id)}
    assert sorted(vs) == [1, 2] and vs[1]["abandoned"]["by"] == new["id"] and vs[2]["abandoned"] is None
    # started over again from v2: the prompt shown is the one of v2
    assert api.ticket(new["id"])["prompt"] == "une figurine pixar, plus petite"
    with pytest.raises(ValueError):
        api.ticket_action(new["id"], {"action": "start_over", "text": "  "})


def test_clearing_comfyui_cancels_everything_it_holds(u, monkeypatch):
    from usine.builtins import comfy

    calls = []
    cf = comfy.Comfy.__new__(comfy.Comfy)
    cf.url = "http://x"
    monkeypatch.setattr(cf, "_get", lambda p, timeout=0: {"queue_running": [[0, "r1", {}, {}]], "queue_pending": [[1, "p1", {}, {}], [2, "p2", {}, {}]]}, raising=False)
    monkeypatch.setattr(cf, "_post", lambda p, body, timeout=0: calls.append((p, body)), raising=False)
    monkeypatch.setattr(comfy.urllib.request, "urlopen", lambda req, timeout=0: calls.append((req.full_url, None)))
    assert cf.clear_all() == {"running": 1, "waiting": 2}
    assert ("/queue", {"delete": ["p1", "p2"]}) in calls and ("http://x/interrupt", None) in calls
    assert ("/free", {"unload_models": True, "free_memory": True}) in calls
