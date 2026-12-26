"""FIAB-001 / PLAN-005: a done ticket is distinguished from a verified-conformant delivery."""

from __future__ import annotations

from usine import meta, review
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Artifact, TicketStatus


def _evidence(app, ticket_id, artifact_id="art_1"):
    app.store.put(Artifact(id=artifact_id, ticket_id=ticket_id, name=f"preuves/{artifact_id}.txt", kind="text"))


def test_verified_done_requires_all_required_criteria_and_an_accepted_review(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        a = app.engine.create_ticket("Livrable vérifié")
        a.status = TicketStatus.DONE
        app.store.put(a)
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=a.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": a.id,
            "criteria": [{"id": "crit_01", "text": "Critère exigé", "required": True, "status": "satisfied", "evidence_ids": ["art_a"]}],
            "criteria_all_satisfied": True,
        })
        b = app.engine.create_ticket("Techniquement fini, non vérifié")
        b.status = TicketStatus.DONE
        app.store.put(b)
        _evidence(app, a.id, "art_a")
        _evidence(app, b.id, "art_b")
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=b.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": b.id,
            "criteria": [{"id": "crit_01", "text": "Critère exigé", "required": True, "status": "satisfied", "evidence_ids": ["art_b"]}],
            "criteria_all_satisfied": True,
        })

        def view(store, tid):
            if tid == a.id:
                return {"verdicts": [{"round": 1, "status": "succeeded", "decision": "accepted", "upheld": []}], "opinions": []}
            return {"verdicts": [], "opinions": []}

        monkeypatch.setattr(review, "view", view)
        report = PM.collect(app.store)
        assert report["totals"]["verified_done"] == 1
        assert report["totals"]["done_not_verified"] == 1
        rows = {r["ticket_id"]: r for r in report["tickets"]}
        assert rows[a.id]["verified_done"] is True and rows[b.id]["verified_done"] is False
        assert any(s["code"] == "done_without_verified_conformance" for s in report["signals"])
        assert "Done with verified conformance" in PM.render_markdown(report)
    finally:
        app.close()


def test_upheld_review_blocks_prevent_verified_conformance(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Presque livré")
        t.status = TicketStatus.DONE
        app.store.put(t)
        _evidence(app, t.id)
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=t.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": t.id,
            "criteria": [{"id": "crit_01", "text": "Critère exigé", "required": True, "status": "satisfied", "evidence_ids": ["art_1"]}],
            "criteria_all_satisfied": True,
        })
        monkeypatch.setattr(review, "view", lambda store, tid: {
            "verdicts": [{"round": 1, "status": "succeeded", "decision": "reservations",
                          "upheld": [{"kind": "block", "text": "défaut"}]}], "opinions": [],
        })
        report = PM.collect(app.store)
        assert report["totals"]["verified_done"] == 0
        assert report["totals"]["done_not_verified"] == 1
    finally:
        app.close()


def test_unknown_or_foreign_evidence_does_not_make_a_done_ticket_verified(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Preuve non rattachée")
        other = app.engine.create_ticket("Autre ticket")
        t.status = TicketStatus.DONE
        app.store.put(t)
        _evidence(app, other.id, "art_foreign")
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=t.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": t.id,
            "criteria": [{"id": "crit_01", "text": "Critère exigé", "required": True, "status": "satisfied",
                           "evidence_ids": ["art_foreign", "art_unknown"]}],
            "criteria_all_satisfied": True,
        })
        monkeypatch.setattr(review, "view", lambda store, tid: {
            "verdicts": [{"round": 1, "status": "succeeded", "decision": "accepted", "upheld": []}], "opinions": [],
        })
        report = PM.collect(app.store)
        row = next(r for r in report["tickets"] if r["ticket_id"] == t.id)
        assert row["verified_done"] is False
        assert row["criteria_satisfied_with_unlinked_evidence"] == 1
        assert "required_criteria_evidence_unlinked" in row["warnings"]
        assert report["totals"]["verified_done"] == 0
    finally:
        app.close()


def test_satisfied_criteria_without_evidence_are_not_verified(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Sans preuve")
        t.status = TicketStatus.DONE
        app.store.put(t)
        app.store.meta_set(meta.PROGRESS_KEY.format(tid=t.id), {
            "schema": meta.SCHEMA_PROGRESS, "ticket_id": t.id,
            "criteria": [{"id": "crit_01", "text": "Critère exigé", "required": True, "status": "satisfied", "evidence_ids": []}],
            "criteria_all_satisfied": True,
        })
        monkeypatch.setattr(review, "view", lambda store, tid: {
            "verdicts": [{"round": 1, "status": "succeeded", "decision": "accepted", "upheld": []}], "opinions": [],
        })
        report = PM.collect(app.store)
        row = next(r for r in report["tickets"] if r["ticket_id"] == t.id)
        assert row["verified_done"] is False
        assert row["criteria_satisfied_without_evidence"] == 1
        assert "required_criteria_without_evidence" in row["warnings"]
        assert "done_without_artifact" in row["warnings"]
    finally:
        app.close()


def test_task_artifact_reference_to_missing_artifact_is_flagged(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        from usine.contracts import Task, TaskStatus

        t = app.engine.create_ticket("Référence cassée")
        app.store.put(Task(ticket_id=t.id, title="Écrire", capability="software.generate",
                           status=TaskStatus.SUCCEEDED, artifact_ids=["art_does_not_exist"]))
        report = PM.collect(app.store)
        row = next(r for r in report["tickets"] if r["ticket_id"] == t.id)
        assert row["missing_artifact_references"] == ["art_does_not_exist"]
        assert "task_artifact_reference_missing" in row["warnings"]
    finally:
        app.close()
