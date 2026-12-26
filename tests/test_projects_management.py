"""Gestion des projets : création avec une demande, modification, rattachement et suppression."""

from __future__ import annotations

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Project, Request, Ticket
from usine.engine import GraphError
from usine.web import Api


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


def test_a_request_can_create_its_project_at_the_same_time(u):
    made = Api(u).create_request({
        "title": "Une nouvelle aventure",
        "text": "Créer le jeu et son univers.",
        "new_project": {"name": "Aventure", "description": "Les jeux d’aventure"},
    })
    project = u.store.require(Project, made["new_project"]["id"])
    ticket = u.store.require(Ticket, made["ticket"]["id"])
    request = u.store.require(Request, made["request"]["id"])
    assert project.id == "aventure" and project.name == "Aventure"
    assert project.description == "Les jeux d’aventure"
    assert ticket.project_id == project.id and request.project_id == project.id
    listed = next(p for p in Api(u).projects(resume=True) if p["id"] == project.id)
    assert [t["id"] for t in listed["tickets"]] == [ticket.id]


def test_two_requests_creating_the_same_project_name_get_distinct_project_ids(u):
    api = Api(u)
    first = api.create_request({"title": "un", "text": "un", "new_project": {"name": "Même nom"}})
    second = api.create_request({"title": "deux", "text": "deux", "new_project": {"name": "Même nom"}})
    assert first["new_project"]["id"] == "meme-nom"
    assert second["new_project"]["id"] == "meme-nom-2"
    assert first["ticket"]["id"] != second["ticket"]["id"]


def test_choosing_an_existing_project_and_creating_one_are_mutually_exclusive(u):
    api = Api(u)
    existing = api.create_project({"name": "Existant"})
    before = len(u.store.find(Ticket))
    with pytest.raises(ValueError, match="pas les deux"):
        api.create_request({"title": "x", "text": "x", "project_id": existing["id"], "new_project": {"name": "Autre"}})
    assert len(u.store.find(Ticket)) == before


def test_a_new_project_without_a_name_is_rejected_without_creating_a_request(u):
    with pytest.raises(ValueError, match="nom"):
        Api(u).create_request({"title": "x", "text": "x", "new_project": {"name": "  "}})
    assert not u.store.find(Ticket)


def test_a_project_can_be_renamed_and_described_and_keeps_its_id(u):
    api = Api(u)
    project = api.create_project({"name": "Ancien", "description": "avant"})
    changed = api.update_project(project["id"], {"name": "Nouveau nom", "description": "après"})
    assert changed["id"] == project["id"]
    saved = u.store.require(Project, project["id"])
    assert saved.name == "Nouveau nom" and saved.description == "après"
    with pytest.raises(ValueError, match="name"):
        api.update_project(project["id"], {"name": "  "})


def test_requests_can_be_attached_to_and_detached_from_a_project(u):
    api = Api(u)
    project = api.create_project({"name": "Regroupement"})
    ticket_id = api.create_request({"title": "x", "text": "x"})["ticket"]["id"]
    api.ticket_action(ticket_id, {"action": "set_project", "project_id": project["id"]})
    assert u.store.require(Ticket, ticket_id).project_id == project["id"]
    api.ticket_action(ticket_id, {"action": "set_project", "project_id": ""})
    assert u.store.require(Ticket, ticket_id).project_id is None
    assert any(p["id"] == project["id"] for p in api.projects())


def test_deleting_a_project_requires_its_exact_confirmation_and_removes_its_requests(u):
    api = Api(u)
    project = api.create_project({"name": "À supprimer"})
    made = api.create_request({"title": "x", "text": "x", "project_id": project["id"]})
    ticket_id = made["ticket"]["id"]
    with pytest.raises(GraphError, match="confirmation"):
        api.delete_project(project["id"], {"confirm": "oui"})
    assert u.store.get(Project, project["id"]) is not None
    api.delete_project(project["id"], {"confirm": project["id"], "by": "web"})
    assert u.store.get(Project, project["id"]) is None
    assert u.store.get(Ticket, ticket_id) is None
