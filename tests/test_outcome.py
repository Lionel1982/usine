"""Execution finished, deliverable produced, deliverable verified, production succeeded and failed are different facts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from usine import discord_notify, meta, outcome
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Artifact, Ticket, TicketStatus

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


def _facts(produced=1, empty=0, verified=1):
    return {"produced": produced, "empty": empty, "verified": verified}


def _classify(status="done", deliverables=None, **kw):
    kw.setdefault("criteria_evaluable", True)
    return outcome.classify(status, deliverables=deliverables or _facts(), **kw)


def test_b10m04_done_with_5_criteria_out_of_31_is_a_failure_not_a_success():
    r = _classify(required_total=31, required_satisfied=5, criteria_met=False, review_decision="accepted")
    assert r["outcome"] == outcome.FAILED and r["success"] is False
    assert "5" in r["reason"] and "31" in r["reason"]


def test_only_proven_criteria_verified_deliverable_and_accepted_review_make_a_success():
    r = _classify(required_total=4, required_satisfied=4, criteria_met=True, review_decision="accepted")
    assert r["outcome"] == outcome.SUCCEEDED and r["success"] is True
    # each mandatory condition removed on its own breaks the success
    assert _classify(required_total=4, required_satisfied=4, criteria_met=True, review_decision="accepted",
                     deliverables=_facts(verified=0))["outcome"] == outcome.PRODUCED
    assert _classify(required_total=4, required_satisfied=4, criteria_met=True, review_decision="reservations")["outcome"] == outcome.VERIFIED
    assert _classify(required_total=4, required_satisfied=4, criteria_met=True, review_decision="accepted", upheld_blocks=1)["outcome"] == outcome.VERIFIED
    assert _classify(required_total=4, required_satisfied=3, criteria_met=False, review_decision="accepted")["outcome"] == outcome.VERIFIED
    assert _classify(criteria_evaluable=False, review_decision="accepted")["outcome"] == outcome.VERIFIED


def test_an_empty_file_is_never_a_success():
    r = _classify(deliverables=_facts(produced=0, empty=1, verified=0), required_total=2, required_satisfied=2, criteria_met=True,
                  review_decision="accepted")
    assert r["outcome"] == outcome.FAILED and "vide" in r["reason"]


def test_a_missing_deliverable_is_executed_not_succeeded():
    r = _classify(deliverables=_facts(produced=0, verified=0), required_total=2, required_satisfied=2, criteria_met=True,
                  review_decision="accepted")
    assert r["outcome"] == outcome.EXECUTED and r["success"] is False


def test_a_refused_review_is_a_failure_and_states_follow_the_ticket():
    assert _classify(review_decision="redo")["outcome"] == outcome.FAILED
    assert _classify("failed")["outcome"] == outcome.FAILED
    assert _classify("cancelled")["outcome"] == outcome.CANCELLED
    for status in ("active", "paused", "draft", "waiting_decision"):
        assert _classify(status)["outcome"] == outcome.IN_PROGRESS


def test_a_partial_result_is_verified_not_failed_and_never_a_success():
    r = _classify(required_total=10, required_satisfied=7, criteria_met=False, review_decision="accepted")
    assert r["outcome"] == outcome.VERIFIED and not r["success"]


def test_internal_files_are_not_deliverables():
    class A:
        def __init__(self, name, size, state=""):
            self.name, self.size_bytes, self.metadata = name, size, {"control_state": state}

    facts = outcome.deliverable_facts([A("product/blueprint.json", 900, "validated"), A("video.mp4", 5000, "inspected"),
                                       A("cover.png", 0), A("notes.txt", 10)])
    assert facts == {"produced": 2, "empty": 1, "verified": 1}


def test_a_split_request_is_as_good_as_its_weakest_child():
    own = {"outcome": outcome.SUCCEEDED, "label": "x", "reason": "", "success": True}
    ok = {"outcome": outcome.SUCCEEDED, "label": "x", "reason": "ok", "success": True}
    bad = {"outcome": outcome.FAILED, "label": "x", "reason": "hors brief", "success": False}
    merged = outcome.combine([ok, bad], own)
    assert merged["outcome"] == outcome.FAILED and merged["success"] is False and "1/2" in merged["reason"]
    assert outcome.combine([ok, ok], own)["success"] is True
    assert outcome.combine([], own) is own


# ---------------------------------------------------------------- with a real store


def _ticket(store, tid, status=TicketStatus.DONE, parent=None):
    store.put(Ticket(id=tid, title=f"Projet {tid}", status=status, parent_id=parent, created_at=NOW, updated_at=NOW))


def _artifact(store, tid, name="video.mp4", size=1000, state="validated"):
    art = Artifact(ticket_id=tid, name=name, path=f"{tid}/{name}", size_bytes=size, metadata={"control_state": state})
    store.put(art)
    return art


def _progress(store, tid, satisfied, total, evidence="ev"):
    criteria = [{"id": f"c{i}", "required": True, "status": "satisfied" if i < satisfied else "unsatisfied",
                 "evidence_ids": [evidence] if i < satisfied else []} for i in range(total)]
    store.meta_set(meta.GOAL_KEY.format(tid=tid), {"schema": meta.SCHEMA_GOAL, "ticket_id": tid, "blueprint_id": None, "success_criteria": []})
    store.meta_set(meta.PROGRESS_KEY.format(tid=tid), {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": tid, "criteria": criteria, "criteria_all_satisfied": satisfied == total,
        "review": {"blocks": []}})


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = build(load(tmp_path / "home"))
    decisions = {}
    monkeypatch.setattr(PM.review, "view", lambda store, tid: {"verdicts": [decisions[tid]] if tid in decisions else [], "opinions": []})
    monkeypatch.setattr("usine.review.view", lambda store, tid: {"verdicts": [decisions[tid]] if tid in decisions else [], "opinions": []})
    a.decisions = decisions
    yield a
    a.close()


def _accepted():
    return {"decision": "accepted", "upheld": [], "rejected": [], "round": 1, "status": "succeeded"}


def test_for_ticket_and_metrics_agree_on_a_nautilus_like_done_ticket(app):
    s = app.store
    _ticket(s, "nautilus")
    _artifact(s, "nautilus")
    _progress(s, "nautilus", satisfied=5, total=31)
    app.decisions["nautilus"] = _accepted()
    _ticket(s, "meduse")
    art = _artifact(s, "meduse")
    _progress(s, "meduse", satisfied=4, total=4, evidence=art.id)
    app.decisions["meduse"] = _accepted()
    _ticket(s, "vide")
    _artifact(s, "vide", name="bd.png", size=0, state="uninspected")
    _ticket(s, "absent")

    assert outcome.for_ticket(s, "nautilus")["outcome"] == outcome.FAILED
    assert outcome.for_ticket(s, "meduse")["outcome"] == outcome.SUCCEEDED
    assert outcome.for_ticket(s, "vide")["outcome"] == outcome.FAILED
    assert outcome.for_ticket(s, "absent")["outcome"] == outcome.EXECUTED

    report = PM.collect(s, at=NOW)
    rows = {r["ticket_id"]: r for r in report["tickets"]}
    assert {k: v["outcome"] for k, v in rows.items()} == {
        "nautilus": "failed", "meduse": "succeeded", "vide": "failed", "absent": "executed"}
    assert rows["meduse"]["success"] is True and rows["nautilus"]["success"] is False
    totals = report["totals"]
    assert totals["done"] == 4 and totals["succeeded"] == 1 and totals["done_not_succeeded"] == 3
    assert totals["failed_production"] == 2 and totals["by_outcome"]["executed"] == 1
    assert totals["success_rate_over_executed"] == 0.25
    md = PM.render_markdown(report)
    assert "Production succeeded" in md and "Done but not a success" in md


def test_a_parent_is_only_a_success_when_its_children_are(app):
    s = app.store
    _ticket(s, "parent")
    for kid, sat in (("k1", 3), ("k2", 1)):
        _ticket(s, kid, parent="parent")
        art = _artifact(s, kid)
        _progress(s, kid, satisfied=sat, total=3, evidence=art.id)
        app.decisions[kid] = _accepted()
    # the parent alone looks like an empty `done`; seen through its children it is as weak as the worst one
    assert outcome.for_ticket(s, "k1")["outcome"] == outcome.SUCCEEDED
    assert outcome.for_ticket(s, "parent")["outcome"] == outcome.FAILED
    rows = {r["ticket_id"]: r for r in PM.collect(s, at=NOW)["tickets"]}
    assert rows["parent"]["outcome"] == "failed" and rows["parent"]["success"] is False
    assert rows["k1"]["success"] is True


def test_discord_does_not_announce_a_non_success_as_delivered(app):
    t = Ticket(id="d1", title="Nautilus", status=TicketStatus.DONE)
    ok = discord_notify.delivery_text(t, "http://x", result={"success": True, "label": "production réussie", "reason": ""})
    ko = discord_notify.delivery_text(t, "http://x", result={"success": False, "label": "production échouée", "reason": "hors brief : 5 critère(s) requis sur 31 satisfaits"})
    assert ok.startswith("📦 **Livré")
    assert "Livré" not in ko and "pas une réussite" in ko and "hors brief" in ko
    assert discord_notify.delivery_text(t, "http://x").startswith("📦 **Livré")  # old callers unchanged
