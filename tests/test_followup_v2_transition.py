"""Régressions du passage en V2 : une seule version doit travailler, et rien d'utile de la V1 ne doit être perdu."""

import pytest

from usine import followup
from usine.app import build
from usine.config import load
from usine.contracts import Artifact, Request, Task, Ticket, TicketStatus
from usine.web import Api


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    app = build(load())
    yield app
    app.close()


GAME = {"app/index.html": b"<h1>game</h1>", "app/logic.js": b"class Creature {}", "delivery.zip": b"PK"}


def delivered(u, files, attachments=()):
    req = u.engine.create_request("Mini creature game", attachments=list(attachments))
    t = u.engine.intake(req.id, title="Mini creature game")
    for name, data in files.items():
        u.artifacts.put_bytes(name, data, ticket_id=t.id)
    u.store.put(u.store.require(Ticket, t.id).model_copy(update={"status": TicketStatus.DONE}))
    return t


def test_restart_from_a_version_that_is_still_running_stops_that_version(u):
    """« Repartir de celle-ci » sur une V1 en cours ne doit pas laisser la V1 travailler en parallèle de la V2."""
    v1 = u.engine.create_ticket("Mini creature game")
    u.engine.activate(v1.id)
    v2 = followup.start(u.engine, u.artifacts, v1.id, "plutôt en bleu", restart=True)
    assert u.store.require(Ticket, v2.id).status == TicketStatus.ACTIVE
    old = u.store.require(Ticket, v1.id)
    assert old.status == TicketStatus.PAUSED
    assert u.store.meta_get(followup.ABANDONED, {})[v1.id]["by"] == v2.id
    assert v1.id not in {t.id for t in u.engine.ready_tasks()}


def test_a_new_version_never_reuses_an_abandoned_delivery_as_its_base(u):
    """v1 livrée, v2 livrée puis abandonnée en repartant de v1 : la suite de v1 ne doit pas repartir des fichiers de v2."""
    v1 = delivered(u, GAME)
    v2 = followup.start(u.engine, u.artifacts, v1.id, "ajoute des sons")
    u.artifacts.put_bytes("app/sounds.js", b"const sound = true;", ticket_id=v2.id)
    u.store.put(u.store.require(Ticket, v2.id).model_copy(update={"status": TicketStatus.DONE}))
    v3 = followup.start(u.engine, u.artifacts, v1.id, "repartir de v1, en plus sombre", restart=True)
    assert followup.versions(u.store, v1.id)[1]["abandoned"]  # v2 est bien abandonnée
    v4 = followup.start(u.engine, u.artifacts, v1.id, "encore un changement")
    assert followup.links(u.store)[v4.id]["of"] == v1.id
    assert "app/sounds.js" not in followup.delivered_files(u.artifacts, v4.id)
    assert followup.links(u.store)[v4.id]["version"] == 4
    assert v3.id != v4.id


def test_a_new_version_keeps_every_original_attachment_not_only_pictures(u):
    """Les pièces jointes d'origine (CSV, PDF, son, modèle...) suivent comme les images : sinon la V2 travaille sans elles."""
    csv = u.artifacts.put_bytes("inputs/ventes.csv", b"mois,ventes\nnovembre,42\n", filename="ventes.csv")
    photo = u.artifacts.put_bytes("inputs/photo.png", b"\x89PNG\r\n\x1a\n", filename="photo.png")
    request = u.engine.create_request("rapport des ventes", attachments=[csv.id, photo.id])
    v1 = u.engine.intake(request.id, title="rapport des ventes")
    u.store.put(u.store.require(Ticket, v1.id).model_copy(update={"status": TicketStatus.DONE}))
    v2 = followup.start(u.engine, u.artifacts, v1.id, "ajoute un graphique")
    (plan,) = u.store.find(Task, ticket_id=v2.id)
    assert {csv.id, photo.id} <= set(plan.inputs["attachments"])
    assert {csv.id, photo.id} <= set(u.store.require(Request, v2.request_id).attachments)


def test_original_attachment_kept_even_when_it_has_no_mime_type(u):
    """Un fichier sans type MIME connu ne doit pas être écarté silencieusement."""
    odd = u.artifacts.put_bytes("inputs/donnees.bin", b"\x00\x01\x02", filename="donnees.bin")
    a = u.store.require(Artifact, odd.id)
    assert a.mime  # jamais vide : au pire octet-stream
    request = u.engine.create_request("traite ces données", attachments=[odd.id])
    v1 = u.engine.intake(request.id, title="traite ces données")
    u.store.put(u.store.require(Ticket, v1.id).model_copy(update={"status": TicketStatus.DONE}))
    v2 = followup.start(u.engine, u.artifacts, v1.id, "continue")
    (plan,) = u.store.find(Task, ticket_id=v2.id)
    assert odd.id in plan.inputs["attachments"]


def test_auto_retry_does_not_resurrect_an_abandoned_version(u):
    """Une version abandonnée restée « failed » ne doit pas être relancée par la relance auto : c'est l'ancienne branche."""

    def failed_ticket(title):
        t = u.engine.create_ticket(title)
        u.store.put(t.model_copy(update={"status": TicketStatus.ACTIVE}))
        step = Task(ticket_id=t.id, title="étape en panne", capability="text.generate", status="failed", status_reason="boom")
        u.store.put(step)
        u.engine.refresh(t.id)
        return u.store.require(Ticket, t.id)

    abandoned = failed_ticket("v1 ancienne branche")
    current = failed_ticket("v2 branche courante")
    assert abandoned.status == TicketStatus.FAILED and current.status == TicketStatus.FAILED
    u.store.meta_set(followup.ABANDONED, {abandoned.id: {"at": "2026-12-21T00:00:00Z", "by": current.id, "note": "restart"}})
    retried = Api(u).auto_retry("code-qui-a-change")
    assert current.id in retried
    assert abandoned.id not in retried
    assert u.store.require(Ticket, abandoned.id).status == TicketStatus.FAILED


def test_the_owners_remark_on_a_file_follows_into_the_next_version(u):
    """« souris plus bleue » écrit sur un fichier de la V1 doit rester une consigne pour les modèles de la V2."""
    v1 = delivered(u, GAME)
    logo = u.artifacts.put_bytes("app/logo.png", b"\x89PNG\r\n\x1a\n", ticket_id=v1.id, kind="image", mime="image/png")
    followup.note(u.store, logo.id, "rends le bleu plus clair")
    v2 = followup.start(u.engine, u.artifacts, v1.id, "change le logo")
    text = followup.remarks_text(u.store, v2.id)
    assert "rends le bleu plus clair" in text and "app/logo.png" in text
    # une branche abandonnée n'impose pas ses remarques à la nouvelle version
    logo_v2 = followup.delivered_files(u.artifacts, v2.id)["app/logo.png"]
    followup.note(u.store, logo_v2.id, "remarque de la branche v2")
    v3 = followup.start(u.engine, u.artifacts, v1.id, "repartir de v1", restart=True)
    text3 = followup.remarks_text(u.store, v3.id)
    assert "rends le bleu plus clair" in text3
    assert "remarque de la branche v2" not in text3
