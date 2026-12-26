"""Acceptance test G1 of the old factory (test_gpu_bail.py, written by Opus on 02/12-03/12), translated
case by case. Every assertion of the original is kept."""

import glob
import json
import os
import shutil
import tempfile
import threading
import time

import psutil
import pytest

from usine import gpu_lease as G

DEAD = lambda pid, start: False  # noqa: E731
ALIVE = lambda pid, start: True  # noqa: E731


def journal(d):
    f = os.path.join(d, "journal.jsonl")
    return [json.loads(line) for line in open(f, encoding="utf-8")] if os.path.exists(f) else []


@pytest.fixture
def d():
    root = tempfile.mkdtemp()
    yield os.path.join(root, "gpu")  # does not exist yet: must be created
    shutil.rmtree(root, ignore_errors=True)


def test_acquire_and_content(d):
    j = G.acquire(d, "studio", "job abc animate", duration_s=60, now=1000.0)
    assert isinstance(j, str) and len(j) >= 16
    b = G.read_lease(d)
    for k in ("proprietaire", "pid", "debut_processus", "hote", "motif", "acquis_a", "bail_jusqu_a", "jeton"):
        assert k in b
    assert (b["proprietaire"], b["motif"], b["pid"], b["jeton"]) == ("studio", "job abc animate", os.getpid(), j)
    assert (b["acquis_a"], b["bail_jusqu_a"]) == (1000.0, 1060.0)
    assert isinstance(b["debut_processus"], (int, float)) and b["debut_processus"] > 0
    assert journal(d)[-1]["evenement"] == "acquis"


def test_refused_when_held(d):
    G.acquire(d, "studio", "a", now=1000.0)
    assert G.acquire(d, "usine", "b", now=1001.0, alive=ALIVE) is None
    e = journal(d)[-1]
    assert (e["evenement"], e["proprietaire"]) == ("refuse", "usine")
    assert G.read_lease(d)["proprietaire"] == "studio"


def test_only_holder_releases(d):
    j = G.acquire(d, "usine", "U1", now=1000.0)
    assert not G.release(d, "faux-jeton")
    assert G.read_lease(d) is not None
    assert G.release(d, j)
    assert G.read_lease(d) is None
    assert journal(d)[-1]["evenement"] == "libere"
    assert not G.release(d, j), "releasing twice: False"


def test_renew(d):
    j = G.acquire(d, "usine", "U1", duration_s=60, now=1000.0)
    assert G.renew(d, j, duration_s=60, now=1030.0)
    assert G.read_lease(d)["bail_jusqu_a"] == 1090.0
    assert not G.renew(d, "faux", now=1031.0)
    assert G.read_lease(d)["bail_jusqu_a"] == 1090.0
    assert sorted(os.listdir(d)) == ["bail.json", "journal.jsonl"], "no temporary file left"


def test_orphan_taken_over(d):
    G.acquire(d, "usine", "U1", duration_s=60, now=1000.0)
    assert G.acquire(d, "studio", "job x", now=1100.0, alive=DEAD) is not None
    assert G.read_lease(d)["proprietaire"] == "studio"
    assert len(glob.glob(os.path.join(d, "bail.orphelin.*.json"))) == 1
    assert "orphelin_recupere" in [e["evenement"] for e in journal(d)]


def test_expired_but_alive_not_broken(d):
    G.acquire(d, "usine", "U1", duration_s=60, now=1000.0)
    assert G.acquire(d, "studio", "job x", now=1100.0, alive=ALIVE) is None
    assert G.read_lease(d)["proprietaire"] == "usine"


def test_not_expired_and_dead_not_broken(d):
    G.acquire(d, "usine", "U1", duration_s=60, now=1000.0)
    assert G.acquire(d, "studio", "job x", now=1030.0, alive=DEAD) is None


def test_priority_request(d):
    ju = G.acquire(d, "usine", "appel 1", now=1000.0)
    jd = G.post_request(d, "studio", "job anim", duration_s=900, now=1001.0)
    assert jd is not None
    assert G.active_request(d, now=1002.0, alive=ALIVE)["proprietaire"] == "studio"
    assert G.post_request(d, "studio", "autre", now=1002.0) is None, "one request at a time"
    assert G.release(d, ju)
    assert G.acquire(d, "usine", "appel 2", now=1003.0, alive=ALIVE) is None, "factory refused while the studio has a request"
    js = G.acquire(d, "studio", "job anim", now=1004.0, alive=ALIVE)
    assert js is not None, "the requester itself acquires"
    assert G.withdraw_request(d, jd)
    assert G.active_request(d, now=1005.0, alive=ALIVE) is None
    assert G.release(d, js)
    assert G.acquire(d, "usine", "appel 3", now=1006.0, alive=ALIVE) is not None
    ev = [e["evenement"] for e in journal(d)]
    assert "demande_posee" in ev and "demande_retiree" in ev


def test_request_of_dead_expired_process_ignored(d):
    G.post_request(d, "studio", "job", duration_s=60, now=1000.0)
    assert G.active_request(d, now=1100.0, alive=DEAD) is None
    assert G.acquire(d, "usine", "U1", now=1100.0, alive=DEAD) is not None


def test_orphan_request_replaced(d):
    # 02/12: a Studio that crashes after posting its request must not block the next ones
    G.post_request(d, "studio", "job plante", duration_s=60, now=1000.0)
    assert G.post_request(d, "studio", "job 2", now=1030.0, alive=DEAD) is None, "still valid: not replaced"
    assert G.post_request(d, "studio", "job 2", now=1100.0, alive=ALIVE) is None, "expired but alive: not replaced"
    j = G.post_request(d, "studio", "job 2", now=1100.0, alive=DEAD)
    assert j is not None, "expired and dead: replaced"
    assert G.active_request(d, now=1101.0, alive=ALIVE)["jeton"] == j
    assert len(glob.glob(os.path.join(d, "demande.orpheline.*.json"))) == 1
    assert "orphelin_recupere" in [e["evenement"] for e in journal(d)]


def test_recent_unreadable_request_never_deleted(d):
    # 03/12: an empty request file may be being written by another process
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, "demande.json")
    open(f, "w").close()
    assert G.post_request(d, "studio", "job", alive=DEAD) is None, "recent unreadable request: refused"
    assert os.path.exists(f), "the file is not deleted"
    old = time.time() - 120
    os.utime(f, (old, old))
    assert G.post_request(d, "studio", "job", alive=DEAD) is not None, "unreadable for more than 60 s: replaced"
    assert len(glob.glob(os.path.join(d, "demande.illisible.*.json"))) == 1, "archived, not deleted"
    assert "orphelin_recupere" in [e["evenement"] for e in journal(d)]


def test_concurrency(d):
    os.makedirs(d, exist_ok=True)
    tokens, lock, go = [], threading.Lock(), threading.Event()

    def attempt(i):
        go.wait()
        j = G.acquire(d, "usine" if i % 2 else "studio", f"t{i}", now=1000.0, alive=ALIVE)
        if j:
            with lock:
                tokens.append(j)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    go.set()
    for t in threads:
        t.join()
    assert len(tokens) == 1, f"one holder, not {len(tokens)}"
    assert G.read_lease(d)["jeton"] == tokens[0]


def test_real_alive_check():
    me = psutil.Process()
    assert G.process_alive(os.getpid(), me.create_time())
    assert G.process_alive(os.getpid(), me.create_time() + 1.5), "2 s tolerance (start time seen by Node)"
    assert not G.process_alive(os.getpid(), me.create_time() - 3600), "reused PID: different start time"
    assert not G.process_alive(99999999, 1.0)


# --- takeover under exclusive lock (03/12, validated by the owner) ---

ORPH_PID = 99999999
ALIVE_EXCEPT_ORPH = lambda pid, start: pid != ORPH_PID  # noqa: E731


def write_orphan(path, token="orphelin0000000000000000000000000"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {"proprietaire": "usine", "pid": ORPH_PID, "debut_processus": 1.0, "hote": "x", "motif": "plante",
             "acquis_a": 1000.0, "bail_jusqu_a": 1060.0, "jeton": token},
            f,
        )


def _race(d, monkeypatch, reader_name, filename, call):
    """B reads the orphan; meanwhile A takes it over. Only one may win, and the final file is the winner's."""
    write_orphan(os.path.join(d, filename))
    real = getattr(G, reader_name)
    state = {"n": 0, "a": None}

    def racing_read(folder):
        r = real(folder)
        state["n"] += 1
        if state["n"] == 1:
            state["a"] = call("A")
        return r

    monkeypatch.setattr(G, reader_name, racing_read)
    b = call("B")
    monkeypatch.setattr(G, reader_name, real)
    assert state["n"] >= 2, f"reads must go through {reader_name}()"
    winners = [j for j in (state["a"], b) if j]
    assert len(winners) == 1, f"one winner, not {len(winners)}: the takeover overwrote a brand new file"
    assert real(d)["jeton"] == winners[0], "the file in place is the winner's"
    assert not os.path.exists(os.path.join(d, "recup.lock")), "takeover lock released"


def test_race_lease_orphan(d, monkeypatch):
    _race(d, monkeypatch, "read_lease", "bail.json",
          lambda who: G.acquire(d, who, who, now=1100.0 if who == "A" else 1100.5, alive=ALIVE_EXCEPT_ORPH))
    assert len(glob.glob(os.path.join(d, "bail.orphelin.*.json"))) == 1, "the orphan is archived once"


def test_race_request_orphan(d, monkeypatch):
    _race(d, monkeypatch, "read_request", "demande.json",
          lambda who: G.post_request(d, "studio", who, now=1100.0 if who == "A" else 1100.5, alive=ALIVE_EXCEPT_ORPH))
    assert len(glob.glob(os.path.join(d, "demande.orpheline.*.json"))) == 1


def test_recent_lock_blocks_takeover(d):
    write_orphan(os.path.join(d, "bail.json"))
    open(os.path.join(d, "recup.lock"), "w").close()
    assert G.acquire(d, "studio", "x", now=1100.0, alive=DEAD) is None, "takeover in progress elsewhere: refused"
    assert G.read_lease(d)["jeton"] == "orphelin0000000000000000000000000", "the orphan is untouched"
    assert os.path.exists(os.path.join(d, "recup.lock")), "someone else's lock is not deleted"


def test_stale_lock_archived(d):
    write_orphan(os.path.join(d, "bail.json"))
    v = os.path.join(d, "recup.lock")
    open(v, "w").close()
    old = time.time() - 120
    os.utime(v, (old, old))
    attempts = [G.acquire(d, "studio", "x", now=1100.0, alive=DEAD) for _ in range(2)]
    assert any(attempts), "lock older than 30 s: takeover succeeds by the 2nd call at the latest"
    assert not os.path.exists(v)
    assert len(glob.glob(os.path.join(d, "recup.lock.perime.*"))) == 1, "stale lock archived, not deleted"
    assert "verrou_perime" in [e["evenement"] for e in journal(d)]


def test_unreadable_lease(d):
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, "bail.json")
    open(f, "w").close()
    assert G.acquire(d, "studio", "x", alive=DEAD) is None, "recent unreadable lease (being written): refused"
    assert os.path.exists(f)
    old = time.time() - 120
    os.utime(f, (old, old))
    assert G.acquire(d, "studio", "x", alive=DEAD) is not None, "unreadable for more than 60 s: taken over"
    assert len(glob.glob(os.path.join(d, "bail.illisible.*.json"))) == 1, "archived, not deleted"
    assert not os.path.exists(os.path.join(d, "recup.lock"))


def test_recent_unreadable_request_blocks_acquire(d):
    os.makedirs(d, exist_ok=True)
    f = os.path.join(d, "demande.json")
    open(f, "w").close()
    assert G.acquire(d, "usine", "U1", alive=ALIVE) is None, "a request being written blocks the factory"
    assert os.path.exists(f)
    old = time.time() - 120
    os.utime(f, (old, old))
    assert G.acquire(d, "usine", "U1", alive=ALIVE) is not None, "unreadable for more than 60 s: ignored by acquire"
    assert os.path.exists(f), "acquire does not archive the request (post_request does)"


def test_read_request(d):
    assert G.read_request(d) is None
    j = G.post_request(d, "studio", "job", now=1000.0)
    assert G.read_request(d)["jeton"] == j
