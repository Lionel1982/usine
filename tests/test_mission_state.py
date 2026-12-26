"""The pinned mission state survives compaction: nothing essential is summarised by a model or dropped."""

from __future__ import annotations

import pytest

from usine import mission_state
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.web import Api


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def _ticket_with_graph(u):
    res = u.engine.create_request_and_intake("Fais un mini jeu de plateforme en 2D avec musique", force=True)
    t = res["ticket"]
    t.goal = "Mini jeu de plateforme 2D avec une musique originale"
    t.acceptance = ["le jeu se lance dans le navigateur", "la musique boucle sans coupure"]
    t.unknowns = ["résolution cible ?"]
    u.store.put(t)
    for task in u.store.find(Task, ticket_id=t.id):
        task.status = TaskStatus.CANCELLED
        u.store.put(task)
    a = Task(ticket_id=t.id, title="Compose la musique", capability="audio.music", status=TaskStatus.SUCCEEDED, outputs={"summary": "boucle de 32 s en do mineur"})
    b = Task(ticket_id=t.id, title="Code le jeu", capability="software.generate", depends_on=[a.id], status=TaskStatus.READY)
    c = Task(ticket_id=t.id, title="Teste le jeu", capability="review.panel", depends_on=[b.id], status=TaskStatus.PENDING)
    for x in (a, b, c):
        u.store.put(x)
    return t, a, b, c


def test_pack_is_rebuilt_from_the_store_and_complete(u):
    t, a, b, c = _ticket_with_graph(u)
    pack = mission_state.build(u.store, t.id)
    assert pack["goal"].startswith("Mini jeu") and pack["constraints"]["acceptance"][1].startswith("la musique")
    assert {g["id"] for g in pack["graph"]} >= {a.id, b.id, c.id}
    assert pack["results"][0]["result"] == "summary: boucle de 32 s en do mineur"
    assert pack["next_steps"]["ready"] == [b.id] and pack["next_steps"]["blocked"] == [c.id]
    text, lost = mission_state.render(pack)
    for needle in ("Mini jeu de plateforme 2D", "la musique boucle sans coupure", "résolution cible", a.id, b.id, c.id, "boucle de 32 s"):
        assert needle in text
    assert lost == []


def test_compaction_keeps_the_pack_whole_and_says_what_it_leaves_out(u):
    t, *_ = _ticket_with_graph(u)
    pack = mission_state.build(u.store, t.id)
    history = [f"étape {i}: " + "le modèle a lu un très long fichier " * 40 for i in range(40)]
    out = mission_state.compact(pack, history, budget_chars=5000)
    assert out["chars"] <= 5200 and out["pinned_intact"]
    assert "Mini jeu de plateforme 2D" in out["text"] and "la musique boucle sans coupure" in out["text"]
    assert out["dropped_steps"] > 0 and "older step(s) left out" in out["text"]
    assert "étape 39" in out["text"]  # the newest steps stay
    assert "étape 0:" not in out["text"].split("RECENT STEPS:")[0] or out["dropped_steps"] == 0


def test_tiny_budget_shortens_free_text_but_never_drops_a_section(u):
    t, *_ = _ticket_with_graph(u)
    t.spec = "x " * 2000
    u.store.put(t)
    pack = mission_state.build(u.store, t.id)
    text, lost = mission_state.render(pack, max_chars=1500)
    assert lost and all(section in text for section in ("GOAL:", "ACCEPTANCE:", "DECISIONS:", "GRAPH:", "RESULTS:", "ARTIFACTS:", "NEXT:", "RESUME:"))


def test_api_state(u):
    t, *_ = _ticket_with_graph(u)
    res = Api(u).ticket_state(t.id)
    assert res["pack"]["schema"] == mission_state.SCHEMA and "GOAL:" in res["text"]
