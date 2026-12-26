"""MODEL-002: each run records its model, and metrics show observed results by capability × model."""

from __future__ import annotations

from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Task


def test_run_model_is_persisted_and_reported_by_capability(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Une page")
        app.engine.activate(ticket.id)
        task = Task(ticket_id=ticket.id, title="Rédiger", capability="text.generate")
        app.engine.add_tasks(ticket.id, [task])
        run = app.engine.start_run(task.id, "writer", model="qwen3:test")
        app.engine.complete_run(run.id, metrics={"prompt_tokens": 10, "output_tokens": 4})
        assert run.model == "qwen3:test"
        report = PM.collect(app.store)
        [row] = report["model_performance"]
        assert row["capability"] == "text.generate" and row["model"] == "qwen3:test"
        assert row["runs"] == 1 and row["succeeded"] == 1 and row["success_rate"] == 1.0
        assert row["prompt_tokens"] == 10 and row["output_tokens"] == 4
        assert "Observed model results by capability" in PM.render_markdown(report)
    finally:
        app.close()
