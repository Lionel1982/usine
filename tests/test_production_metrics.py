"""Production metrics read existing facts and never turn a technical done into quality success."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from usine import meta, product
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Project, Run, RunStatus, Task, TaskStatus, Ticket, TicketStatus


def _ticket(store, tid: str, status: TicketStatus, *, project="p1", created=None, updated=None):
    now = datetime(2026, 12, 20, 10, tzinfo=UTC)
    t = Ticket(id=tid, title=f"Projet {tid}", project_id=project, status=status,
               created_at=created or now, updated_at=updated or now + timedelta(minutes=20))
    store.put(t)
    return t


def _task(store, tid: str, task_id: str, capability: str, status: TaskStatus):
    t = Task(id=task_id, ticket_id=tid, title="Étape " + task_id, capability=capability, status=status)
    store.put(t)
    return t


def _run(store, tid: str, task_id: str, status: RunStatus, seconds: float, tokens: int = 0, *, component="comp.test"):
    start = datetime(2026, 12, 20, 10, 1, tzinfo=UTC)
    r = Run(id="run_" + task_id, ticket_id=tid, task_id=task_id, component_id=component, status=status,
            started_at=start, ended_at=start + timedelta(seconds=seconds),
            metrics={"duration_s": seconds, "prompt_tokens": tokens, "output_tokens": tokens // 2})
    store.put(r)
    return r


def _progress(store, tid: str, criteria: list[dict], all_satisfied: bool, blocks: list[dict] | None = None):
    store.meta_set(meta.GOAL_KEY.format(tid=tid), {
        "schema": meta.SCHEMA_GOAL, "ticket_id": tid, "blueprint_id": "bp_" + tid, "success_criteria": [],
    })
    store.meta_set(meta.PROGRESS_KEY.format(tid=tid), {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": tid, "criteria": criteria,
        "criteria_all_satisfied": all_satisfied, "review": {"blocks": blocks or []},
    })


def _review(monkeypatch):
    decisions = {
        "t1": {"decision": "accepted", "upheld": [], "rejected": [], "round": 1, "status": "succeeded"},
        "t2": {"decision": "reservations", "upheld": [{"kind": "block", "text": "défaut"}], "rejected": [], "round": 2, "status": "succeeded"},
        "t3": None,
        "t4": None,
    }
    monkeypatch.setattr(PM.review, "view", lambda store, tid: {
        "verdicts": [decisions[tid]] if decisions.get(tid) else [], "opinions": [],
    })


def _fixture(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    store = app.store
    store.put(Project(id="p1", name="Projet P1"))
    _ticket(store, "t1", TicketStatus.DONE)
    _ticket(store, "t2", TicketStatus.DONE)
    _ticket(store, "t3", TicketStatus.FAILED)
    _ticket(store, "t4", TicketStatus.CANCELLED)
    _ticket(store, "t5", TicketStatus.ACTIVE, project="p2")
    _task(store, "t1", "a1", "software.generate", TaskStatus.SUCCEEDED)
    _task(store, "t1", "a2", "software.test", TaskStatus.SUCCEEDED)
    _task(store, "t2", "b1", "media.image", TaskStatus.SUCCEEDED)
    _task(store, "t3", "c1", "software.generate", TaskStatus.FAILED)
    _run(store, "t1", "a1", RunStatus.SUCCEEDED, 10, 100)
    _run(store, "t1", "a2", RunStatus.SUCCEEDED, 5, 40)
    _run(store, "t2", "b1", RunStatus.SUCCEEDED, 30, 20, component="comp.image")
    _run(store, "t3", "c1", RunStatus.FAILED, 4, 8)
    _progress(store, "t1", [
        {"id": "crit_1", "required": True, "status": "satisfied"}, {"id": "crit_2", "required": True, "status": "satisfied"},
    ], True)
    _progress(store, "t2", [
        {"id": "crit_1", "required": True, "status": "satisfied"}, {"id": "crit_2", "required": True, "status": "unsatisfied"},
    ], False, [{"kind": "block", "text": "défaut"}])
    _review(monkeypatch)
    return app


def test_metrics_separate_done_from_criteria_and_review_quality(tmp_path, monkeypatch):
    app = _fixture(tmp_path, monkeypatch)
    try:
        report = PM.collect(app.store, at=datetime(2026, 12, 21, tzinfo=UTC))
        assert report["schema"] == PM.SCHEMA
        assert report["totals"]["tickets"] == 5
        assert report["totals"]["done"] == 2 and report["totals"]["failed"] == 1 and report["totals"]["cancelled"] == 1
        assert report["totals"]["done_over_executed"] == round(2 / 3, 4)
        assert report["quality"]["progress_ledgers"] == 2
        assert report["quality"]["criteria_required_satisfied"] == 3
        assert report["quality"]["criteria_required_total"] == 4
        assert report["quality"]["tickets_with_upheld_blocks"] == 1
        assert report["quality"]["review_decisions"] == {"accepted": 1, "reservations": 1}
        assert report["data_quality"]["warning_counts"]["required_criteria_unsatisfied"] == 1
        assert report["data_quality"]["warning_counts"]["upheld_review_blocks"] == 1
        assert report["work"]["tasks"] == 4 and report["work"]["tokens_total"] == 252
        assert report["work"]["human_decisions"] == 0
        assert report["work"]["tasks_by_status"]["succeeded"] == 3
        assert any(s["code"] == "required_criteria_unsatisfied" for s in report["signals"])
        json.dumps(report)  # the GitHub export stays JSON-serialisable
        assert "## Signals to improve" in PM.render_markdown(report)
    finally:
        app.close()


def test_metrics_flag_a_blueprint_ledger_gap_and_a_done_without_progress(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        monkeypatch.setattr(PM.review, "view", lambda store, tid: {"verdicts": [], "opinions": []})
        _ticket(app.store, "tgap", TicketStatus.DONE)
        app.artifacts.put_json(product.BLUEPRINT_NAME, {"ticket_id": "tgap", "criteria": [{"criterion_id": "c1"}]}, ticket_id="tgap")
        app.store.meta_set(meta.GOAL_KEY.format(tid="tgap"), {
            "schema": meta.SCHEMA_GOAL, "ticket_id": "tgap", "blueprint_id": None, "success_criteria": [],
        })
        report = PM.collect(app.store)
        warnings = report["data_quality"]["warning_counts"]
        assert warnings["goal_ledger_not_linked_to_blueprint"] == 1
        assert warnings["done_without_progress_ledger"] == 1
        codes = {s["code"] for s in report["signals"]}
        assert {"goal_ledger_not_linked_to_blueprint", "done_without_progress_ledger"} <= codes
        assert report["quality"]["criteria_satisfaction_rate"] is None
    finally:
        app.close()


def test_metrics_export_writes_latest_and_snapshot(tmp_path, monkeypatch):
    app = _fixture(tmp_path, monkeypatch)
    try:
        paths = PM.export(app.store, tmp_path / "metrics", at=datetime(2026, 12, 21, tzinfo=UTC))
        latest = json.loads(open(paths["json"], encoding="utf-8").read())
        snap = json.loads(open(paths["snapshot"], encoding="utf-8").read())
        assert latest == snap and latest["generated_at"].startswith("2026-12-21")
        md = open(paths["markdown"], encoding="utf-8").read()
        assert "# Usine — production metrics" in md and "Projet P1" in md
    finally:
        app.close()
