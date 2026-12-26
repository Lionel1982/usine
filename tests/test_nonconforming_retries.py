"""Case ticket (FIG02): non conforme at 10:49Z, then reopened by the automatic new try (11:04Z) and by the web
button (11:18Z) with identical files: two more verdict cycles and a second copy of the 36 MB bundle. The automatic try never
reopens identical files. A person's click (FIG09, 26/12: the click re-ran only the package and failed identically) restarts from
the defects: a new review of the latest files, corrections with a fresh budget; after MAX_REOPENS, a linked new attempt."""
from __future__ import annotations

from datetime import UTC

import pytest
from test_nonconforming import _case, _put

from usine import followup, review
from usine import nonconforming as NC
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus
from usine.engine import GraphError, RetryUseless
from usine.web import Api


def test_automatic_try_never_reopens_identical_files(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        with pytest.raises(GraphError, match="rien n'a chang"):
            u.engine.retry_task(package.id, reset_exclusions=True, by="usine (auto)")
        assert u.store.require(Ticket, t.id).status == TicketStatus.FAILED
        useful, why = u.engine.retry_is_useful(t.id, by="usine (auto)")
        assert not useful and "rien n'a chang" in why
    finally:
        u.close()


def test_a_person_reopens_from_the_defects_not_from_the_package_alone(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        before = u.artifacts.latest(t.id, "result/image_1.png").version
        useful, why = u.engine.retry_is_useful(t.id, by="web")
        assert useful and "reprise depuis les d" in why
        u.engine.retry_task(package.id, reset_exclusions=True, by="web")
        tasks = u.store.find(Task, ticket_id=t.id)
        panel = [x for x in tasks if x.capability == "review.panel" and (x.params or {}).get("reopened")]
        assert len(panel) == 1 and panel[0].params.get("wide") is True and panel[0].status in (TaskStatus.PENDING, TaskStatus.READY)
        assert u.store.require(Task, package.id).status == TaskStatus.CANCELLED  # not run again with the same files
        assert u.store.require(Ticket, t.id).status == TicketStatus.ACTIVE
        assert u.store.meta_get(f"packaging.recovery.attempts.{t.id}") == 0
        assert not u.store.meta_get(f"nonconforme.fingerprint.{t.id}")
        assert (u.store.meta_get(f"packaging.recovery.spec.{t.id}") or {}).get("source_package_task") == package.id
        assert u.artifacts.latest(t.id, "result/image_1.png").version == before  # nothing deleted, nothing validated
        assert review.correction_usage(u.store, t.id)["rounds"] == 0  # the previous cycle's budget does not stop the new one
        assert u.store.meta_get(f"reopen.count.{t.id}") == 1
    finally:
        u.close()


def test_after_the_allowed_reopens_a_person_gets_a_separate_linked_attempt(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        api = Api.__new__(Api)
        api.u = u
        assert api._retry_subject(t.id, "usine (auto)") == 0  # skipped, no crash, nothing opened
        assert [v for v in followup.versions(u.store, t.id) if v["ticket_id"] != t.id] == []
        u.store.meta_set(f"reopen.count.{t.id}", u.engine.MAX_REOPENS)
        useful, why = u.engine.retry_is_useful(t.id, by="web")
        assert not useful and "nouvelle tentative" in why
        with pytest.raises(RetryUseless):
            u.engine.retry_task(package.id, reset_exclusions=True, by="web")
        assert api._retry_subject(t.id, "web") == 1  # a person is never blocked
        attempts = [v for v in followup.versions(u.store, t.id) if v["ticket_id"] != t.id]
        assert len(attempts) == 1 and attempts[0]["version"] == 2
        assert u.store.require(Ticket, t.id).status == TicketStatus.FAILED  # the old result stays a failure
        assert t.id not in (u.store.meta_get(followup.ABANDONED, {}) or {})
        api._retry_subject(t.id, "web")  # a second click returns the attempt under way
        assert len([v for v in followup.versions(u.store, t.id) if v["ticket_id"] != t.id]) == 1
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


def test_a_reopened_cycle_does_not_inherit_the_repeat_counter_or_the_unchanged_file_guard(tmp_path):
    import time
    from datetime import datetime

    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Figurine")
        u.engine.activate(t.id)
        upheld = [{"text": "le modele ne correspond pas a la photo", "argument": "pieds trop petits"}]
        for r in (1, 2):
            u.store.put(Task(ticket_id=t.id, title=f"V{r}", capability="review.verdict", status=TaskStatus.SUCCEEDED,
                             outputs={"decision": "redo", "round": r, "upheld": upheld}))
            time.sleep(0.01)
        time.sleep(0.01)
        current = Task(ticket_id=t.id, title="V3", capability="review.verdict", status=TaskStatus.RUNNING)
        u.store.put(current)
        assert review.loop_repeats(u.store, t.id, current.id, upheld) == 2
        assert review.correction_usage(u.store, t.id)["rounds"] == 2
        u.store.meta_set(f"reopen.since.{t.id}", datetime.now(UTC).isoformat())
        time.sleep(0.01)
        fresh = Task(ticket_id=t.id, title="V4", capability="review.verdict", status=TaskStatus.RUNNING)
        u.store.put(fresh)
        assert review.loop_repeats(u.store, t.id, fresh.id, upheld) == 0
        assert review.correction_usage(u.store, t.id)["rounds"] == 0
        assert review._unchanged_since_redo(u.store, t.id, fresh.id, "x") is False
    finally:
        u.close()


def test_the_resume_button_says_what_it_really_did(tmp_path):
    u = build(load(tmp_path))
    try:
        t, package = _case(u)
        api = Api.__new__(Api)
        api.u = u
        first = api.subject_action(t.id, {"action": "resume"})
        assert first["reprise"] == "defects" and "Reprise depuis les d" in first["note"]
        assert u.store.require(Ticket, t.id).status == TicketStatus.ACTIVE
        aside = api.subject_action(t.id, {"action": "backlog"})
        assert "reste en" in aside["note"] and aside["backlog"] is True
    finally:
        u.close()


def test_a_review_that_ends_without_accord_closes_the_ticket_as_non_conforming_and_blocks_blind_retries(tmp_path):
    """FIG01 / FIG20 (26/12): package refused, recovery review ends without accord, ticket failed but NOT flagged: the automatic
    new try and the buttons ran the package again, it failed within seconds, and the same failure came back to the list."""
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Figurine")
        u.engine.activate(t.id)
        _put(u, t.id, "result/image_1.png", 1, "inspected")
        package = Task(ticket_id=t.id, title="Rassembler", capability="deliver.package", status=TaskStatus.CANCELLED,
                       status_reason="contr\u00f4le qualit\u00e9 requis avant le packaging (failed: x)")
        panel = Task(ticket_id=t.id, title="Controle", capability="review.panel", status=TaskStatus.SUCCEEDED,
                     params={"recovery_package": True})
        verdict = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", status=TaskStatus.SUCCEEDED,
                       outputs={"decision": "reservations", "round": 1, "upheld": [{"text": "pieds trop petits"}]})
        for x in (package, panel, verdict):
            u.store.put(x)
        u.store.meta_set(f"packaging.recovery.spec.{t.id}", {"title": "Rassembler", "params": {}, "include": ["app", "result"],
                                                             "source_package_task": package.id})
        u.store.meta_set(f"packaging.recovery.attempts.{t.id}", 1)
        got = u.engine.refresh(t.id)
        assert got.status == TicketStatus.FAILED and "sans accord" in str(u.store.events(ticket_id=t.id)[-1].data)
        assert u.store.meta_get(f"nonconforme.fingerprint.{t.id}")  # flagged like an exhausted budget
        assert any(q.get("ticket_id") == t.id for q in u.store.meta_get(NC.QUEUE_KEY) or [])
        with pytest.raises(GraphError):
            u.engine.retry_task(package.id, by="usine (auto)")  # no blind automatic retry
        u.engine.retry_task(package.id, by="web")  # a person restarts from the defects
        assert any((x.params or {}).get("reopened") for x in u.store.find(Task, ticket_id=t.id))
        assert u.store.require(Ticket, t.id).status == TicketStatus.ACTIVE
    finally:
        u.close()
