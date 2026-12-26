from __future__ import annotations

from usine import reliability as R
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus


def test_cancelled_steps_do_not_make_a_ticket_complex(tmp_path):
    u = build(load(tmp_path / "home"))
    try:
        t = u.engine.create_ticket("Figurine")
        u.engine.activate(t.id)
        live = ["media.image", "media.workflow", "3d.print.check", "3d.print.prepare", "review.panel"]
        for cap in live:
            u.store.put(Task(ticket_id=t.id, title=cap, capability=cap, status=TaskStatus.SUCCEEDED))
        before = R.band_of(R._capabilities(u.store, t.id))
        for cap in ("media.image", "media.image", "media.workflow", "3d.print.prepare"):
            u.store.put(Task(ticket_id=t.id, title=cap, capability=cap, status=TaskStatus.CANCELLED))
        caps = R._capabilities(u.store, t.id)
        assert sorted(caps) == sorted(live)
        assert R.band_of(caps) == before != R.COMPLEX
    finally:
        u.close()
