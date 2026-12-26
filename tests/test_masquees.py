"""24/12 (the owner) : un petit oeil masque une production de la liste, sans rien supprimer ni mettre en pause."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import TicketStatus
from usine.web import Api, make_handler


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield u, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    u.close()


def call(base, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_hiding_and_showing_a_production_only_changes_the_list(srv):
    u, base = srv
    t = u.engine.create_ticket("figurine")
    t.status = TicketStatus.ACTIVE
    u.store.put(t)
    assert call(base, "/api/masquees")["ids"] == []
    assert call(base, "/api/masquees", {"id": t.id, "hidden": True})["ids"] == [t.id]
    assert call(base, "/api/masquees", {"id": t.id, "hidden": True})["ids"] == [t.id]  # twice: still once
    assert call(base, "/api/masquees")["ids"] == [t.id]
    assert u.store.get(type(t), t.id).status == TicketStatus.ACTIVE  # nothing paused, nothing cancelled
    assert call(base, "/api/masquees", {"id": t.id, "hidden": False})["ids"] == []


def test_an_unknown_ticket_cannot_be_hidden(srv):
    _, base = srv
    with pytest.raises(urllib.error.HTTPError):
        call(base, "/api/masquees", {"id": "tkt_nope", "hidden": True})
