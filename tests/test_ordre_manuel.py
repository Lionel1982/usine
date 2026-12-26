"""24/12 (the owner) : l'ordre fait a la main commande vraiment la prochaine tache qui prend la carte."""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus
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


def _wants_card(u, title, priority=5):
    t = u.engine.create_ticket(title)
    t.status = TicketStatus.ACTIVE
    t.priority = priority
    u.store.put(t)
    u.store.put(Task(ticket_id=t.id, title="image", capability="media.image", status=TaskStatus.READY))
    return t


def _head(u):
    orch = u.orchestrator
    orch._needs_gpu = lambda task: True  # every step of this test wants the card
    ready = u.store.find(Task, status=TaskStatus.READY)
    orch._card_reliability = None
    orch._apply_reliability = lambda cands: cands  # the reliability rule has its own tests
    h = orch._card_head(ready)
    return h.id if h else None


def test_without_a_manual_order_the_factory_keeps_its_rules(srv):
    u, base = srv
    a, b, c = (_wants_card(u, n) for n in "abc")
    assert _head(u) == a.id  # oldest request first
    urgent = _wants_card(u, "urgent", priority=0)
    assert _head(u) == urgent.id  # priority 0 passes before the others


def test_a_move_changes_the_next_ticket_to_get_the_card(srv):
    u, base = srv
    a, b, c = (_wants_card(u, n) for n in "abc")
    urgent = _wants_card(u, "urgent", priority=0)
    view = call(base, "/api/ordre")
    assert [i["id"] for i in view["items"]][0] == urgent.id and not view["manual"]
    assert [i["pinned"] for i in view["items"]] == [False] * 4
    call(base, "/api/ordre", {"ids": [c.id, a.id, b.id], "by": "the owner"})
    assert _head(u) == c.id  # set by hand: before the priority-0 ticket too
    view = call(base, "/api/ordre")
    assert [i["id"] for i in view["items"]] == [c.id, a.id, b.id, urgent.id] and view["manual"]
    call(base, "/api/ordre", {"ids": [b.id, c.id], "by": "the owner"})
    assert _head(u) == b.id
    call(base, "/api/ordre", {"ids": []})  # given back to the factory
    assert _head(u) == urgent.id and not call(base, "/api/ordre")["manual"]


def test_an_application_quick_request_still_passes_before_a_manual_order(srv):
    from usine.flows import LIVE

    u, base = srv
    a = _wants_card(u, "a")
    live = _wants_card(u, "app request")
    live.flow = LIVE
    u.store.put(live)
    call(base, "/api/ordre", {"ids": [a.id]})
    assert _head(u) == live.id


def test_unknown_ids_are_dropped_and_the_reason_to_wait_is_shown(srv):
    u, base = srv
    a, b = _wants_card(u, "a"), _wants_card(u, "b")
    assert call(base, "/api/ordre", {"ids": ["tkt_nope", a.id, a.id]})["n"] == 1
    u.orchestrator._head = a
    u.orchestrator._deferred = {b.id: "attend des preuves : 3d, taux 50 %"}
    items = {i["id"]: i for i in call(base, "/api/ordre")["items"]}
    assert items[a.id]["has_card"] and items[b.id]["reason"].startswith("attend des preuves")
