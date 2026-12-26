"""Case ticket (FIG02): non conforme at 10:49Z, then reopened by the automatic new try (11:04Z) and by the web
button (11:18Z) with identical files: two more verdict cycles and a second copy of the 36 MB bundle. A non-conforming ticket
stays closed until something it holds actually changes."""
from __future__ import annotations

import pytest
from test_nonconforming import _case, _put

from usine import nonconforming as NC
from usine.app import build
from usine.config import load
from usine.contracts import TicketStatus
from usine.engine import GraphError


@pytest.mark.parametrize("by", ["usine (auto)", "web", "human"])
def test_nobody_reopens_a_non_conforming_ticket_with_identical_files(tmp_path, by):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        with pytest.raises(GraphError, match="rien n'a chang"):
            u.engine.retry_task(package.id, reset_exclusions=True, by=by)
        assert u.store.require(type(t), t.id).status == TicketStatus.FAILED
    finally:
        u.close()


def test_automatic_try_is_skipped_but_a_person_gets_a_separate_linked_attempt(tmp_path):
    from usine import followup
    from usine.contracts import Ticket
    from usine.web import Api

    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        api = Api.__new__(Api)
        api.u = u
        assert api._retry_subject(t.id, "usine (auto)") == 0  # skipped, no crash, nothing opened
        assert [v for v in followup.versions(u.store, t.id) if v["ticket_id"] != t.id] == []
        assert api._retry_subject(t.id, "web") == 1  # a person is never blocked
        attempts = [v for v in followup.versions(u.store, t.id) if v["ticket_id"] != t.id]
        assert len(attempts) == 1 and attempts[0]["version"] == 2
        old = u.store.require(Ticket, t.id)
        assert old.status == TicketStatus.FAILED  # the old result stays a failure
        assert t.id not in (u.store.meta_get(followup.ABANDONED, {}) or {})  # and is not abandoned
        assert u.artifacts.latest(t.id, "result/image_1.png").version == 4  # untouched
        api._retry_subject(t.id, "web")  # a second click returns the attempt under way, no third ticket
        assert len([v for v in followup.versions(u.store, t.id) if v["ticket_id"] != t.id]) == 1
        # identical files never go back to review: the engine itself still refuses the package retry
        with pytest.raises(GraphError):
            u.engine.retry_task(package.id, reset_exclusions=True, by="web")
    finally:
        u.close()


def test_same_files_same_bundle_one_copy_only(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        u.orchestrator._nonconforming_tick()
        u.store.meta_set(NC.QUEUE_KEY, [{"ticket_id": t.id, "include": ["app", "result"]}])  # flagged again
        u.orchestrator._nonconforming_tick()
        assert len(u.artifacts.versions(t.id, NC.BUNDLE)) == 1
        _put(u, t.id, "result/ComfyUI_00071.glb", 2, "inspected")  # a real change: a new copy is justified
        u.store.meta_set(NC.QUEUE_KEY, [{"ticket_id": t.id, "include": ["app", "result"]}])
        u.orchestrator._nonconforming_tick()
        assert len(u.artifacts.versions(t.id, NC.BUNDLE)) == 2
    finally:
        u.close()
