"""MEM-003: observed planning time is reported beside memory reuse groups."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from usine import memory
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus, TicketStatus


def test_memory_groups_include_measured_planning_time(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une page à planifier")
        ticket.status = TicketStatus.DONE
        app.store.put(ticket)
        memory.record_reuse(app.store, app.settings.home, ticket.id, {
            "matched_runs": 1, "reused_skills": ["software.generate"], "reused_artifacts": [], "matches": [],
        })
        task = Task(ticket_id=ticket.id, title="Planifier", capability="plan.request", status=TaskStatus.SUCCEEDED)
        app.store.put(task)
        start = datetime(2026, 12, 22, 9, tzinfo=UTC)
        app.store.put(Run(ticket_id=ticket.id, task_id=task.id, component_id="planner", status=RunStatus.SUCCEEDED,
                           started_at=start, ended_at=start + timedelta(seconds=12),
                           metrics={"duration_s": 12.5, "prompt_tokens": 20, "output_tokens": 5}))
        report = PM.collect(app.store, home=app.settings.home, at=datetime.now(UTC) + timedelta(days=1))
        group = report["memory"]["groups"]["with_reuse"]
        assert group["tickets"] == 1 and group["planning_tickets"] == 1
        assert group["median_planning_s"] == 12.5
        assert "Median planning (s)" in PM.render_markdown(report)
    finally:
        app.close()
