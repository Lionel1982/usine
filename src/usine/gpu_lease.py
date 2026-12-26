"""GPU lease shared between Studio Creation and Usine (ported from the old factory's gpu_bail.py, plan G,
written by Opus on 03/12 and validated by the owner).

A lease is <dir>/bail.json; a priority request is <dir>/demande.json. The file names, the JSON keys and the
journal event names are kept in French on purpose: the Studio side reads and writes the same files.

Rules kept exactly:
  - exclusive creation (O_CREAT | O_EXCL); one holder at a time;
  - an entry is orphaned only if it is expired AND its process is dead (pid + start time, 2 s tolerance
    because Node reports the start time slightly differently);
  - any takeover of an orphaned or unreadable file happens under the exclusive lock <dir>/recup.lock,
    after re-reading the file; a lock older than 30 s is considered abandoned (archived, not deleted);
  - an unreadable file younger than 60 s is being written by someone else: never touched;
  - nothing is ever deleted except by its holder: taken-over files are archived (renamed);
  - no signal is ever sent to any process; journal.jsonl gets one line per event and a journal write
    error never fails the operation.
"""

from __future__ import annotations

import json
import os
import socket
import time
import uuid

DEFAULT_DIR = r"<WORKDIR>"
LEASE = "bail.json"
REQUEST = "demande.json"
LOCK = "recup.lock"
WRITING_S = 60  # an unreadable file younger than this is being written
LOCK_STALE_S = 30  # a takeover lock older than this is abandoned


def _psutil():
    import psutil  # only needed when the lease is enabled

    return psutil


def _journal(folder, event, owner, pid, reason, detail=None):
    try:
        line = {"t": time.time(), "evenement": event, "proprietaire": owner, "pid": pid, "motif": reason, "detail": detail}
        with open(os.path.join(folder, "journal.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _my_start():
    return _psutil().Process().create_time()


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _age_s(path):
    try:
        return time.time() - os.path.getmtime(path)
    except OSError:
        return None


def _create_exclusive(path, content):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        os.write(fd, json.dumps(content, ensure_ascii=False).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def _record(owner, reason, now, duration_s, token):
    return {
        "proprietaire": owner,
        "pid": os.getpid(),
        "debut_processus": _my_start(),
        "hote": socket.gethostname(),
        "motif": reason,
        "acquis_a": now,
        "bail_jusqu_a": now + duration_s,
        "jeton": token,
    }


def _orphaned(rec, now, alive):
    return now > rec.get("bail_jusqu_a", 0) and not alive(rec.get("pid"), rec.get("debut_processus"))


def process_alive(pid, start):
    """True only if the process exists and started at `start` (+/- 2 s)."""
    try:
        return abs(_psutil().Process(pid).create_time() - float(start)) <= 2.0
    except Exception:
        return False


def read_lease(folder):
    return _read_json(os.path.join(folder, LEASE))


def read_request(folder):
    return _read_json(os.path.join(folder, REQUEST))


def _take_over(folder, name, reader, token, archive, owner, reason, now, alive):
    """Archive <name> if it is still the same orphan (token given) or still unreadable (token None).
    Returns (ok, refusal_detail)."""
    lock = os.path.join(folder, LOCK)
    if os.path.exists(lock):
        age = _age_s(lock)
        if age is not None and age < LOCK_STALE_S:
            return False, "reprise_en_cours"
        if age is not None:
            try:
                os.rename(lock, f"{lock}.perime.{int(time.time() * 1000)}")
                _journal(folder, "verrou_perime", owner, os.getpid(), reason, detail=f"age {int(age)} s")
            except OSError:
                pass  # someone else archived it
    if not _create_exclusive(lock, {"pid": os.getpid(), "debut_processus": _my_start(), "t": time.time()}):
        return False, "reprise_en_cours"
    try:
        path = os.path.join(folder, name)
        current = reader(folder)
        if token is not None:
            if not current or current.get("jeton") != token or not _orphaned(current, now, alive):
                return False, "change"
            detail = "orphelin"
        else:
            age = _age_s(path)
            if age is None:
                return True, None  # vanished meanwhile: nothing to archive
            if current is not None or age < WRITING_S:
                return False, "change"
            detail = "illisible"
        try:
            os.rename(path, os.path.join(folder, f"{archive}.{int(now * 1000)}.json"))
        except OSError:
            return False, "change"
        _journal(folder, "orphelin_recupere", owner, os.getpid(), reason, detail=detail)
        return True, None
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def _make_room(folder, name, reader, archive, owner, reason, now, alive, active):
    """None if the place is free (or freed), else the refusal detail. active(rec) -> True if the existing
    entry must be respected."""
    path = os.path.join(folder, name)
    rec = reader(folder)
    if rec is not None:
        if active(rec):
            return "detenteur"
        suffix = ".orphelin" if name == LEASE else ".orpheline"
        ok, det = _take_over(folder, name, reader, rec.get("jeton"), archive + suffix, owner, reason, now, alive)
        return None if ok else det
    if not os.path.exists(path):
        return None
    age = _age_s(path)
    if age is None:
        return None
    if age < WRITING_S:
        return "en_ecriture"
    ok, det = _take_over(folder, name, reader, None, archive + ".illisible", owner, reason, now, alive)
    return None if ok else det


def acquire(folder=DEFAULT_DIR, owner="", reason="", duration_s=60, alive=None, now=None):
    """Token (str) if the lease is acquired, else None."""
    alive = alive or process_alive
    now = time.time() if now is None else now
    os.makedirs(folder, exist_ok=True)

    req = active_request(folder, now=now, alive=alive)
    if req is None and os.path.exists(os.path.join(folder, REQUEST)) and read_request(folder) is None:
        age = _age_s(os.path.join(folder, REQUEST))
        if age is not None and age < WRITING_S:
            req = {"proprietaire": None}  # request being written: counted as someone else's
    if req is not None and req.get("proprietaire") != owner:
        _journal(folder, "refuse", owner, os.getpid(), reason, detail="demande")
        return None

    refusal = _make_room(folder, LEASE, read_lease, "bail", owner, reason, now, alive, active=lambda b: not _orphaned(b, now, alive))
    if refusal is not None:
        b = read_lease(folder) or {}
        detail = f"{refusal} : {b.get('proprietaire')} ({b.get('motif')})" if refusal == "detenteur" else refusal
        _journal(folder, "refuse", owner, os.getpid(), reason, detail=detail)
        return None

    token = uuid.uuid4().hex
    if not _create_exclusive(os.path.join(folder, LEASE), _record(owner, reason, now, duration_s, token)):
        _journal(folder, "refuse", owner, os.getpid(), reason, detail="existant")
        return None
    _journal(folder, "acquis", owner, os.getpid(), reason)
    return token


def renew(folder=DEFAULT_DIR, token=None, duration_s=60, now=None):
    now = time.time() if now is None else now
    b = read_lease(folder)
    if not b or not token or b.get("jeton") != token:
        return False
    b["bail_jusqu_a"] = now + duration_s
    tmp = os.path.join(folder, f"{LEASE}.{token}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(b, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(folder, LEASE))
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    _journal(folder, "renouvele", b.get("proprietaire"), os.getpid(), b.get("motif"))
    return True


def release(folder=DEFAULT_DIR, token=None):
    b = read_lease(folder)
    if not b or not token or b.get("jeton") != token:
        return False
    try:
        os.remove(os.path.join(folder, LEASE))
    except OSError:
        return False
    _journal(
        folder,
        "libere",
        b.get("proprietaire"),
        os.getpid(),
        b.get("motif"),
        detail={"duree_s": round(time.time() - b.get("acquis_a", time.time()), 3)},
    )
    return True


def active_request(folder=DEFAULT_DIR, now=None, alive=None):
    """The request (dict) if it exists and is not (expired AND its process dead), else None."""
    alive = alive or process_alive
    now = time.time() if now is None else now
    d = read_request(folder)
    if d is None or _orphaned(d, now, alive):
        return None
    return d


def post_request(folder=DEFAULT_DIR, owner="", reason="", duration_s=900, now=None, alive=None):
    """Token if the priority request is posted (only one at a time), else None."""
    alive = alive or process_alive
    now = time.time() if now is None else now
    os.makedirs(folder, exist_ok=True)
    refusal = _make_room(folder, REQUEST, read_request, "demande", owner, reason, now, alive, active=lambda d: not _orphaned(d, now, alive))
    if refusal is not None:
        _journal(folder, "refuse", owner, os.getpid(), reason, detail=f"demande : {refusal}")
        return None
    token = uuid.uuid4().hex
    if not _create_exclusive(os.path.join(folder, REQUEST), _record(owner, reason, now, duration_s, token)):
        _journal(folder, "refuse", owner, os.getpid(), reason, detail="demande : existante")
        return None
    _journal(folder, "demande_posee", owner, os.getpid(), reason)
    return token


def withdraw_request(folder=DEFAULT_DIR, token=None):
    d = read_request(folder)
    if not d or not token or d.get("jeton") != token:
        return False
    try:
        os.remove(os.path.join(folder, REQUEST))
    except OSError:
        return False
    _journal(folder, "demande_retiree", d.get("proprietaire"), os.getpid(), d.get("motif"))
    return True
