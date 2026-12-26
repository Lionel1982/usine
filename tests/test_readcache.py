import json
import os
import time

from usine import readcache
from usine.contracts import Task, TaskStatus
from usine.store import Store


def test_load_json_rereads_when_file_changes(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"id": "a", "n": 1}), encoding="utf-8")
    first = readcache.load_json(f)
    assert readcache.load_json(f) is first  # unchanged file: same shared object, no new read
    f.write_text(json.dumps({"id": "a", "n": 22}), encoding="utf-8")
    os.utime(f, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    assert readcache.load_json(f)["n"] == 22


def test_load_json_tolerates_bom_and_raises_on_bad_file(tmp_path):
    f = tmp_path / "bom.json"
    f.write_bytes(b"\xef\xbb\xbf" + json.dumps({"id": "b"}).encode())
    assert readcache.load_json(f) == {"id": "b"}
    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    try:
        readcache.load_json(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("a corrupt file must raise")


def test_store_find_since_keeps_only_recent_documents():
    st = Store(":memory:")
    st.put(Task(id="t1", ticket_id="k", capability="x", title="a"))
    assert [t.id for t in st.find(Task, since="2000-01-01T00:00:00+00:00")] == ["t1"]
    assert st.find(Task, since="2999-01-01T00:00:00+00:00") == []
    assert TaskStatus  # imported for the contract of find(status=...)
