"""Directive 8 brick: append-only events are SHA-256 hash-chained; tampering is detected."""

from __future__ import annotations

import json

from usine.app import build
from usine.config import load
from usine.events import verify_chain


def test_event_chain_is_valid_and_detects_tampering(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        t = u.engine.create_ticket("Audit trail")
        u.bus.emit("audit.test", "premier", ticket_id=t.id)
        u.bus.emit("audit.test", "deuxième", ticket_id=t.id, data={"x": 1})
        report = verify_chain(u.store)
        assert report["ok"] is True and report["checked"] >= 2 and report["head"]
        events = u.store.events(limit=1000)
        chained = [e for e in events if e.hash]
        assert len(chained) >= 2
        assert chained[0].prev_hash == chained[0].hash[:0] or chained[0].prev_hash == ""
        assert chained[1].prev_hash == chained[0].hash
        # tamper one stored event summary without recomputing the hash -> detected
        rows = u.store._cx.execute("SELECT id, doc FROM events ORDER BY id").fetchall()
        row = next(r for r in rows if json.loads(r["doc"]).get("hash"))
        doc = json.loads(row["doc"])
        doc["summary"] = "falsifié"
        u.store._cx.execute("UPDATE events SET doc=? WHERE id=?", (json.dumps(doc), row["id"]))
        u.store._cx.commit()
        bad = verify_chain(u.store)
        assert bad["ok"] is False and "mismatch" in bad["error"]
    finally:
        u.close()
