"""Ticket tree on the dashboard (docs/spec-ticket-hierarchy-and-decompose.md, section 7).

GET /api/tickets/tree returns the root tickets with their descendants nested, a progress count of the children
("7/11 done") and, for a child that cannot progress, the cause. Written before the code.
"""

import json
import threading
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


def get(base, path):
    with urllib.request.urlopen(base + path) as r:
        return json.loads(r.read())


def post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def spec(key, **kw):
    return {"key": key, "title": f"{key.title()} expansion", "request": f"Create the {key} card series for the game.", **kw}


def make_family(u, base, keys=("foundation", "elves", "dwarves")):
    root = post(base, "/api/requests", {"text": "Create three expansions for the game"})["ticket"]
    deps = {k: ({"depends_on": ["foundation"]} if "foundation" in keys and k != "foundation" else {}) for k in keys}
    ids = u.engine.create_children(root["id"], [spec(k, **deps.get(k, {})) for k in keys])
    return root["id"], dict(zip(keys, ids, strict=True))


def test_tree_nests_children_under_their_root_and_hides_them_from_the_top_level(srv):
    u, base = srv
    root_id, kids = make_family(u, base)
    tree = get(base, "/api/tickets/tree")
    assert [n["id"] for n in tree] == [root_id]
    assert sorted(c["id"] for c in tree[0]["children"]) == sorted(kids.values())


def test_tree_counts_children_done_over_total(srv):
    u, base = srv
    root_id, kids = make_family(u, base)
    u.engine.cancel_ticket(kids["dwarves"], reason="test", by="test")
    node = get(base, "/api/tickets/tree")[0]
    assert node["children_total"] == 3
    assert node["children_done"] == 0
    assert node["progress"] == "0/3 done"


def test_tree_gives_the_cause_of_a_waiting_or_cancelled_child(srv):
    u, base = srv
    root_id, kids = make_family(u, base)
    children = {c["id"]: c for c in get(base, "/api/tickets/tree")[0]["children"]}
    waiting = children[kids["elves"]]
    assert waiting["depends_on_tickets"] == [kids["foundation"]]
    assert waiting["cause"] and kids["foundation"] in waiting["cause"]
    u.engine.cancel_ticket(kids["dwarves"], reason="too big", by="test")
    cancelled = {c["id"]: c for c in get(base, "/api/tickets/tree")[0]["children"]}[kids["dwarves"]]
    assert cancelled["status"] == str(TicketStatus.CANCELLED) and "too big" in cancelled["cause"]


def test_tree_nests_grandchildren_and_counts_only_direct_children(srv):
    u, base = srv
    root_id, kids = make_family(u, base, keys=("a", "b"))
    u.engine.create_children(kids["a"], [spec("a1"), spec("a2")])
    node = get(base, "/api/tickets/tree")[0]
    assert node["children_total"] == 2
    child_a = next(c for c in node["children"] if c["id"] == kids["a"])
    assert child_a["children_total"] == 2 and len(child_a["children"]) == 2


def test_a_ticket_without_children_has_no_progress_line(srv):
    u, base = srv
    post(base, "/api/requests", {"text": "Fix the typo in the rules title."})
    node = get(base, "/api/tickets/tree")[0]
    assert node["children"] == [] and node["children_total"] == 0 and node["progress"] == ""
