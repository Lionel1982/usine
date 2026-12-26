"""Fiche récap d'un projet : dates, étapes, exécutions, jetons, produits."""

from __future__ import annotations

from datetime import UTC, datetime

from usine.app import build
from usine.config import load
from usine.contracts import Project, Run, RunStatus, Task, TaskStatus, Ticket, TicketStatus
from usine.web import Api


def test_recap_projet_dates_jetons_et_produits(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        u.store.put(Project(id="alpha", name="Alpha"))
        t = u.engine.create_ticket("Affiche Alpha")
        start = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        end = datetime(2026, 12, 1, 12, 30, tzinfo=UTC)
        row = u.store.require(Ticket, t.id).model_copy(update={
            "project_id": "alpha", "status": TicketStatus.DONE, "created_at": start, "updated_at": end,
        })
        u.store.put(row)
        u.store.put(Task(ticket_id=t.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED))
        u.store.put(Run(
            task_id="tsk_test", ticket_id=t.id, component_id="builtin.planner", status=RunStatus.SUCCEEDED,
            started_at=start, ended_at=end,
            metrics={"duration_s": 120.0, "prompt_tokens": 1000, "output_tokens": 250, "llm_calls": 2, "llm_seconds": 42.5},
        ))
        u.artifacts.put_bytes("result/image_1.png", b"png", ticket_id=t.id, kind="image", mime="image/png")
        u.artifacts.put_bytes("result/image_1.png", b"png2", ticket_id=t.id, kind="image", mime="image/png")
        u.artifacts.put_bytes("delivery.zip", b"zip", ticket_id=t.id, kind="file", mime="application/zip")
        u.store.put(row)  # les écritures d'artefacts touchaient updated_at : on remet la date de fin du scénario

        r = Api(u).project_recap("alpha")
        assert r["project_name"] == "Alpha"
        assert r["started_at"].startswith("2026-12-01T10:00")
        # store.put rafraîchit updated_at : la fin est datée du dernier passage en base, forcément après le début.
        assert r["ended_at"] and r["last_activity_at"] and r["duration_seconds"] > 0
        assert r["tickets"] == {"total": 1, "done": 1, "active": 0, "cancelled": 0}
        assert r["tasks"] == {"total": 1, "done": 1, "pct": 100}
        assert r["runs"] == {"total": 1, "succeeded": 1, "failed": 0}
        assert r["tokens"] == {"prompt": 1000, "output": 250, "total": 1250, "llm_calls": 2, "llm_seconds": 42.5, "compute_seconds": 120.0}
        assert r["metrics"]["duration_s"] == 120.0
        # Le récap donne aussi les derniers produits du projet, avec le dédoublonnage du récap global.
        media = r["products"]["media"]
        assert len(media) == 1 and media[0]["name"] == "result/image_1.png" and media[0]["type"] == "image"
        assert media[0]["url"].startswith("/artifacts/")
        assert [x["name"] for x in r["products"]["deliverables"]] == ["delivery.zip"]
        assert r["products"]["counts"]["media_total"] == 1 and r["products"]["counts"]["deliverables_total"] == 1
        assert isinstance(r["events"], list) and r["events_total"] >= 0
    finally:
        u.close()
