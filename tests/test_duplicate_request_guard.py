"""ORCH-004: an identical active request is not duplicated by the web intake, even concurrently."""

from __future__ import annotations

import threading

from usine.app import build
from usine.config import load
from usine.contracts import Request, Ticket
from usine.web import Api


def test_identical_active_request_returns_the_existing_ticket(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        api = Api(app)
        first = api.create_request({"text": "Fais une petite page HTML avec un test."})
        second = api.create_request({"text": "  Fais une petite page HTML avec un test.  "})
        assert second.get("duplicate") is True
        assert second["ticket"]["id"] == first["ticket"]["id"]
        assert len(app.store.find(Ticket)) == 1
        # One request, one ticket for the duplicate; unrelated content and explicit force stay distinct.
        forced = api.create_request({"text": "Fais une petite page HTML avec un test.", "force": True})
        assert forced.get("duplicate") is None and forced["ticket"]["id"] != first["ticket"]["id"]
        other = api.create_request({"text": "Fais une autre page HTML avec un formulaire."})
        assert other.get("duplicate") is None and other["ticket"]["id"] != first["ticket"]["id"]
    finally:
        app.close()


def test_engine_duplicate_lookup_is_scoped_by_project_and_active_status(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        req = app.engine.create_request("Fais un petit site")
        ticket = app.engine.intake(req.id)
        assert app.engine.find_active_duplicate("  FAIS un petit site ", None).id == ticket.id
        assert app.engine.find_active_duplicate("Fais un petit site", "other-project") is None
        ticket.status = type(ticket.status).DONE
        app.store.put(ticket)
        assert app.engine.find_active_duplicate("Fais un petit site", None) is None
    finally:
        app.close()


def test_simultaneous_identical_requests_create_one_ticket_at_the_engine(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        barrier = threading.Barrier(4)
        results: list[dict] = []
        lock = threading.Lock()

        def submit() -> None:
            barrier.wait()
            res = app.engine.create_request_and_intake("Fais un petit site", source="api")
            with lock:
                results.append(res)

        threads = [threading.Thread(target=submit) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(app.store.find(Ticket)) == 1
        assert len(app.store.find(Request)) == 1
        assert len({r["ticket"].id for r in results}) == 1
        assert sum(1 for r in results if r["duplicate"]) == 3
        assert sum(1 for r in results if not r["duplicate"]) == 1
    finally:
        app.close()


def test_web_intake_is_race_safe_for_simultaneous_identical_requests(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        api = Api(app)
        barrier = threading.Barrier(4)
        results: list[dict] = []
        lock = threading.Lock()

        def submit() -> None:
            barrier.wait()
            res = api.create_request({"text": "Fais une page HTML avec un test."})
            with lock:
                results.append(res)

        threads = [threading.Thread(target=submit) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(app.store.find(Ticket)) == 1
        assert len(app.store.find(Request)) == 1
        assert sum(1 for r in results if r.get("duplicate")) == 3
    finally:
        app.close()
