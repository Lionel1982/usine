"""Backlog file safety: exclusive lock file with stale timeout, concurrent writer detection, read-after-write check.
The backlog file is a temporary copy; the real one (<WORKDIR>/backlog.json) is never touched."""

import json
import os
import time
from pathlib import Path

import pytest

BOM = "\ufeff"


def item(id_, **kw):
    base = {"id": id_, "app": "regnes", "statut": "valide", "priorite": "haute", "titre": f"Title {id_}", "resume": f"Summary of {id_}", "_emb": [0.1, 0.2]}
    return {**base, **kw}


@pytest.fixture
def backlog(tmp_path):
    path = tmp_path / "backlog.json"
    data = {"items": [item("E130"), item("E131", apres=["E130"]), item("E071", priorite="basse"), item("T9", app="other")]}
    path.write_text(BOM + json.dumps(data), encoding="utf-8")
    return path


def make_app(tmp_path, settings=None):
    from usine.app import build
    from usine.config import load
    from usine.contracts import Project

    app = build(load(tmp_path / "home"))
    app.store.put(Project(id="regnes", name="Regnes", settings=settings or {}))
    return app


@pytest.fixture
def u(tmp_path):
    app = make_app(tmp_path)
    yield app
    app.close()


def raw(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))["items"]


def test_lock_is_exclusive_and_released(backlog):
    from usine.backlog_bridge import BacklogLock

    with BacklogLock(backlog):
        assert os.path.exists(str(backlog) + ".lock")
        with pytest.raises(TimeoutError):
            with BacklogLock(backlog, timeout_s=0.3):
                pass
        assert os.path.exists(str(backlog) + ".lock"), "the failed attempt does not remove the holder's lock"
    assert not os.path.exists(str(backlog) + ".lock")


def test_stale_lock_is_taken_over(backlog):
    from usine.backlog_bridge import LOCK_STALE_S, BacklogLock

    assert LOCK_STALE_S == 60.0
    lock = str(backlog) + ".lock"
    Path(lock).write_text("crashed", encoding="utf-8")
    old = time.time() - LOCK_STALE_S - 5
    os.utime(lock, (old, old))
    with BacklogLock(backlog, timeout_s=1):
        pass
    assert not os.path.exists(lock)


def test_concurrent_writer_is_detected_and_the_import_rolled_back(u, backlog, monkeypatch):
    import usine.backlog_bridge as B
    from usine.contracts import Ticket, TicketStatus

    real_mark = B.BM.mark_platform

    def mark_and_simulate_old_tool(row, ticket_id):
        real_mark(row, ticket_id)
        items = raw(backlog)
        items.append(item("NEW1"))
        backlog.write_text(json.dumps({"items": items}), encoding="utf-8")  # an old tool writes meanwhile

    monkeypatch.setattr(B.BM, "mark_platform", mark_and_simulate_old_tool)
    with pytest.raises(B.ConcurrentWriteError):
        B.import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    ids = [i["id"] for i in raw(backlog)]
    assert "NEW1" in ids, "the other writer's change is kept"
    assert all(i.get("circuit") != "platform" for i in raw(backlog))
    assert all(t.status == TicketStatus.CANCELLED for t in u.store.find(Ticket, origin="E130"))
    assert not os.path.exists(str(backlog) + ".lock")


def test_read_back_mismatch_restores_the_backup(u, backlog, monkeypatch):
    import usine.backlog_bridge as B
    from usine.contracts import Ticket, TicketStatus

    before = backlog.read_bytes()
    real_load = B.BM.load_document
    calls = {"n": 0}

    def load_then_lie(path):
        calls["n"] += 1
        doc = real_load(path)
        if calls["n"] >= 2:  # the read-back after the write
            doc["items"] = doc["items"][:-1]
        return doc

    monkeypatch.setattr(B.BM, "load_document", load_then_lie)
    with pytest.raises(B.ReadBackError):
        B.import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    assert backlog.read_bytes() == before, "previous content restored from .bak"
    assert all(t.status == TicketStatus.CANCELLED for t in u.store.find(Ticket, origin="E130"))


def test_read_back_passes_on_a_normal_write(u, backlog):
    from usine.backlog_bridge import import_items

    out = import_items(u, backlog, app="regnes", select={"ids": ["E130"]}, dry_run=False)
    assert out["created"] and len(raw(backlog)) == 4
