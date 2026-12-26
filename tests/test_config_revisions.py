"""ORCH-010: inspectable usine.toml revisions and rollback."""

from __future__ import annotations

from usine import config_revisions, model_switch


def test_config_revisions_record_compare_and_restore(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_text('[models]\nplanner = "a"\n', encoding="utf-8")
    r1 = config_revisions.record(p, reason="initial", by="test")
    p.write_text('[models]\nplanner = "b"\n', encoding="utf-8")
    r2 = config_revisions.record(p, reason="switch", by="test")
    assert r1 and r2 and config_revisions.record(p, reason="no change", by="test") is None
    assert [r["id"] for r in config_revisions.history(p)] == [r1["id"], r2["id"]]
    diff = config_revisions.compare(p, r1["id"])
    assert diff["current_changed"] is True and 'planner = "a"' in diff["diff"]
    back = config_revisions.restore(p, r1["id"], by="test")
    assert back["restored"] == r1["id"]
    assert 'planner = "a"' in p.read_text(encoding="utf-8")
    assert len(config_revisions.history(p)) == 3


def test_model_switch_automatically_records_before_and_after(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_text('[models]\nplanner = "a"\n', encoding="utf-8")
    model_switch.apply_switch(p, "planner", "b", known={"a", "b"})
    rows = config_revisions.history(p)
    assert len(rows) == 2
    assert rows[0]["by"] == rows[1]["by"] == "model-switch"
    assert rows[0]["reason"] == "before switching planner to b"
    assert rows[1]["reason"] == "switching planner to b"
