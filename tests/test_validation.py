"""23/12 phase 5: a bench scenario passes only with a succeeded production AND the deliverable the scenario asks for."""

from datetime import UTC, datetime

import pytest

from usine import continuity, meta, validation
from usine.app import build
from usine.config import load
from usine.contracts import Artifact, Ticket, TicketStatus

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = build(load(tmp_path / "home"))
    monkeypatch.setattr("usine.review.view", lambda store, tid: {"verdicts": [{"decision": "accepted", "upheld": [], "round": 1, "status": "succeeded"}], "opinions": []})
    yield a
    a.close()


def ticket(store, tid, title, files, satisfied=2, total=2):
    store.put(Ticket(id=tid, title=title, status=TicketStatus.DONE, created_at=NOW, updated_at=NOW))
    for _n, (name, size) in enumerate(files):
        store.put(Artifact(ticket_id=tid, name=name, path=f"{tid}/{name}", size_bytes=size, metadata={"control_state": "validated"}))
    crit = [{"id": f"c{i}", "required": True, "status": "satisfied" if i < satisfied else "unsatisfied", "evidence_ids": ["e"] if i < satisfied else []} for i in range(total)]
    store.meta_set(meta.GOAL_KEY.format(tid=tid), {"schema": meta.SCHEMA_GOAL, "ticket_id": tid, "blueprint_id": None, "success_criteria": []})
    store.meta_set(meta.PROGRESS_KEY.format(tid=tid), {"schema": meta.SCHEMA_PROGRESS, "ticket_id": tid, "criteria": crit,
                                                      "criteria_all_satisfied": satisfied == total, "review": {"blocks": []}})


def test_every_scenario_needs_its_own_deliverable(app):
    s = app.store
    ticket(s, "m", "B02A01 — Boucle SVG d'une méduse", [("result/meduse.svg", 900)])
    ticket(s, "bd", "B07T02 — Bande dessinée muette", [("result/case1.png", 10), ("result/case2.png", 10)])  # 2 panels, 4 asked
    ticket(s, "n", "B10M04 — Nautilus", [("result/nautilus.html", 500)], satisfied=5, total=31)  # 5/31 criteria: off brief
    ticket(s, "v", "B05V02 — Anime l'image", [("result/clip.mp4", 0)])  # empty video
    rows = {r["scenario"]: r for r in validation.run(s, app.settings.home)}
    assert rows["meduse"]["passed"] is True
    assert rows["bd_muette"]["passed"] is False and "2 fichier" in rows["bd_muette"]["why"]
    assert rows["nautilus"]["passed"] is False and rows["nautilus"]["outcome"] == "failed"
    assert rows["image_video"]["passed"] is False and rows["image_video"]["outcome"] == "failed"
    assert "RÉUSSI" in validation.render(list(rows.values()))


def test_a_missing_case_is_reported_absent_not_passed(app):
    r = validation.check(app.store, "meduse")
    assert r["passed"] is False and r["outcome"] == "absent"


def test_recurring_character_identity(app):
    home = app.settings.home
    assert validation.check_recurring(home, "", "Léa")["passed"] is False
    m = continuity.Memory(home, "lsl")
    m.remember("character", "Léa", "rousse")
    ref = home / "ref.png"
    ref.write_bytes(b"png")
    m.validate_reference("character", "Léa", ref, validator="owner")
    m.record_production("t1", "succeeded", "Léa au bar")
    assert validation.check_recurring(home, "lsl", "Léa")["passed"] is False  # one production only
    m.record_production("t2", "succeeded", "Léa dans la rue")
    assert validation.check_recurring(home, "lsl", "Léa")["passed"] is True
