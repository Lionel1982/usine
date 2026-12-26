"""17/12: a project has a structure (rubriques) that every request is attached to and done in the light of."""

import time

import pytest

from usine import models, review, structure
from usine.adapters.base import RunContext
from usine.app import build
from usine.config import load
from usine.contracts import Project, Task


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def project(u, pid="lsl", name="LSL", description="Jeu de comédie grivoise en point and click, scènes et personnages"):
    p = Project(id=pid, name=name, description=description)
    u.store.put(p)
    return p


def ctx_for(u, ticket, **inputs):
    task = Task(ticket_id=ticket.id, title="t", capability="plan.request")
    return RunContext(task=task, inputs=inputs, run_id="r", workdir=u.settings.home, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)


def test_the_structure_depends_on_the_kind_of_project(u):
    game = structure.ensure(u.store, project(u))
    csv = structure.ensure(u.store, project(u, "ventes", "Ventes", "Un fichier CSV de ventes, colonnes et export"))
    assert game["kind"] == "jeu" and csv["kind"] == "donnees"
    assert {"characters", "places", "art"} <= {s["role"] for s in game["sections"]}
    assert "characters" not in {s["role"] for s in csv["sections"]} and {"rules", "content"} <= {s["role"] for s in csv["sections"]}
    assert {"context", "tech", "method"} <= {s["role"] for s in csv["sections"]}  # every structure has the generic ones


def test_a_delivered_request_feeds_the_structure_and_the_owner_extends_it(u):
    p = project(u)
    t = u.engine.create_ticket("Direction artistique", goal="Style cartoon adulte, palette chaude", project_id=p.id)
    u.engine.activate(t.id)
    structure.ensure(u.store, p)
    structure.absorb_delivery(u.store, t.id)  # what the bus does when the ticket is done
    st = structure.load(u.store, p.id)
    assert t.id in st["pending"] and any(t.title in i["text"] for s in st["sections"] if s["role"] == "deliverables" for i in s["items"])
    st = structure.edit(u.store, p.id, {"action": "add_item", "section": "characters", "text": "Lola : rousse, 30 ans, robe verte"})
    structure.edit(u.store, p.id, {"action": "add_section", "title": "Répliques cultes", "role": "content"})
    st = structure.load(u.store, p.id)
    assert structure.find_section(st, "Répliques cultes")["role"] == "content"
    assert structure.bible_seed(u.store, p.id)["characters"] == [{"name": "Lola", "description": "rousse, 30 ans, robe verte"}]


def test_a_request_is_attached_to_the_rubriques_it_touches_and_the_agents_read_them(u, monkeypatch):
    p = project(u)
    structure.ensure(u.store, p)
    structure.edit(u.store, p.id, {"action": "add_item", "section": "characters", "text": "Lola : rousse, robe verte"})
    structure.edit(u.store, p.id, {"action": "add_item", "section": "tech", "text": "Godot 4"})
    t = u.engine.create_ticket("Une scène avec Lola", goal="Lola dans la cuisine", project_id=p.id)
    assert structure.attach(u.store, p.id, t.id, "Lola dans la cuisine") and structure.load(u.store, p.id)["links"][t.id]
    ctx = ctx_for(u, t)
    seen = {}

    def call(url, model, prompt, **kw):
        seen["prompt"] = prompt
        return models.ModelAnswer(text="{}", raw={}, seconds=0)

    monkeypatch.setattr(models, "call", call)
    from usine.builtins.llm import ask_model

    ask_model(ctx, "writer", "Écris la scène.")
    assert "Lola : rousse, robe verte" in seen["prompt"] and "Godot 4" in seen["prompt"] and seen["prompt"].endswith("Écris la scène.")
    assert "this request is about this" in seen["prompt"]
    other = u.engine.create_ticket("Sans projet", goal="x")
    ask_model(ctx_for(u, other), "writer", "Seul.")
    assert seen["prompt"] == "Seul."  # no project, no structure: nothing added


def test_a_video_fiche_starts_from_the_structure_not_from_an_invention(u):
    p = project(u)
    structure.ensure(u.store, p)
    structure.edit(u.store, p.id, {"action": "add_item", "section": "art", "text": "Cartoon adulte, couleurs chaudes"})
    structure.edit(u.store, p.id, {"action": "add_item", "section": "characters", "text": "Lola : rousse"})
    seed = structure.bible_seed(u.store, p.id)
    assert seed["style"].startswith("Cartoon") and seed["characters"][0]["name"] == "Lola"
    # what a writer invents is kept apart, marked to confirm, and never reused as the project's truth
    structure.record_bible(u.store, p.id, {"style": "Cyberpunk", "characters": [{"name": "Kael", "description": "un homme"}], "places": []}, "tkt", deduced=True)
    assert [c["name"] for c in structure.bible_seed(u.store, p.id)["characters"]] == ["Lola"]
    assert "(à confirmer)" in structure.render(u.store, p, "", "Kael")
    t = u.engine.create_ticket("Suite", project_id=p.id)
    blocked = structure.block(ctx_for(u, t))
    assert "Lola : rousse" in blocked  # confirmed project fact
    assert "Kael : un homme" not in blocked  # a model's unverified deduction never enters an LLM prompt


def test_a_broken_structure_never_stops_a_step(u):
    p = project(u)
    u.store.meta_set("structure:lsl", {"sections": "not a list"})
    t = u.engine.create_ticket("x", goal="y", project_id=p.id)
    assert structure.block(ctx_for(u, t)) == ""


def test_the_3d_redo_never_takes_a_seed_for_the_source_image(u):
    t = u.engine.create_ticket("Figurine")
    img = Task(ticket_id=t.id, title="img", capability="media.image", outputs={"images": ["art_abc"]})
    model = Task(ticket_id=t.id, title="3D", capability="media.workflow", depends_on=[img.id], params={"values": {"3.seed": 42, "3.steps": 12}})
    u.engine.add_tasks(t.id, [img, model])
    assert review._source_image(u.store, u.store.require(Task, model.id), {"3.seed": 42, "3.steps": 12}) == "art_abc"
    assert review._source_image(u.store, u.store.require(Task, model.id), {"2.image": "art_own", "3.seed": 1}) == "art_own"
    assert review._source_image(u.store, u.store.require(Task, img.id), {"3.seed": 42}) is None


def test_the_model_proposes_rubriques_and_reads_the_delivered_requests(u, monkeypatch):
    p = project(u)
    t = u.engine.create_ticket("Direction artistique", goal="Ton grivois. Héroïne : Lola, rousse, robe verte.", project_id=p.id)
    u.engine.activate(t.id)
    st = structure.ensure(u.store, p)
    structure.absorb_delivery(u.store, t.id)
    u.settings.llm.structure = True

    def fake(ctx, role, prompt, schema, **kw):
        assert "PROJECT STRUCTURE" not in prompt  # the structure is not fed back into its own reading
        if schema is structure._SCHEMA_PROPOSE:
            return {"kind": "jeu", "sections": [{"title": "Répliques cultes", "role": "content", "hint": "x"}]}
        return {"items": [{"section": "characters", "text": "Lola : rousse, robe verte"}, {"section": "Humour", "text": "Registre grivois assumé"}], "new_sections": [{"title": "Humour", "role": "rules"}]}

    monkeypatch.setattr("usine.builtins.llm.ask_json", fake)
    structure.prepare(ctx_for(u, t), "Une scène de plus")
    st = structure.load(u.store, p.id)
    assert structure.find_section(st, "Répliques cultes") and structure.find_section(st, "Humour")["items"][0]["text"].startswith("Registre")
    assert structure.bible_seed(u.store, p.id)["characters"][0]["name"] == "Lola"
    assert not st["pending"] and t.id in st["digested"] and st["links"][t.id] is not None
