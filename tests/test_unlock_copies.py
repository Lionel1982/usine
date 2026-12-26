"""Release of locked working copies (13/12: U233 and R26 kept 399 and 400 read-only files after the process died between
lock_out_of_scope and its `finally`). Every test works on a throwaway git repository, never on the factory's real copies."""

import os
import stat
import subprocess
import types

import pytest

from usine.quality import checks as FB
from usine.repo import workspace as WS


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def _sh(cmd, cwd, timeout=60, env=None):
    r = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True, encoding="utf-8")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


@pytest.fixture
def copy(tmp_path):
    d = tmp_path / "U1"
    d.mkdir()
    _git(d, "init", "-q", "-b", "main")
    _git(d, "config", "user.email", "t@t")
    _git(d, "config", "user.name", "t")
    for name in ("a.js", "b.js", "c.js"):
        (d / name).write_text("x", encoding="utf-8")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "base")
    return d


def _writable(p):
    return os.access(p, os.W_OK)


def test_locked_files_are_unlocked_and_counted(copy):
    FB.lock_out_of_scope(str(copy), ["a.js"], _sh)  # a.js is the ticket's, the other two are locked
    assert not _writable(copy / "b.js") and not _writable(copy / "c.js") and _writable(copy / "a.js")
    assert FB.unlock_copy(str(copy), _sh) == 2
    assert all(_writable(copy / n) for n in ("a.js", "b.js", "c.js"))


def test_an_unlocked_copy_reports_zero_and_changes_nothing(copy):
    assert FB.unlock_copy(str(copy), _sh) == 0


def test_untracked_files_are_left_alone(copy):
    (copy / "free.txt").write_text("x", encoding="utf-8")
    os.chmod(copy / "free.txt", stat.S_IREAD)
    FB.unlock_copy(str(copy), _sh)
    assert not _writable(copy / "free.txt")  # not tracked, not the factory's lock: untouched


def test_a_missing_file_does_not_stop_the_release(copy):
    FB.lock_out_of_scope(str(copy), [], _sh)
    os.chmod(copy / "a.js", stat.S_IREAD | stat.S_IWRITE)
    os.chmod(copy / "b.js", stat.S_IREAD | stat.S_IWRITE)  # Windows will not delete a read-only file
    os.remove(copy / "b.js")
    assert FB.unlock_copy(str(copy), _sh) == 1  # only c.js was still locked and present


def _factory(tmp_path, current):
    state = {"ticket": current}
    journal = []
    return types.SimpleNamespace(
        work_dir=tmp_path, state=state, sh=_sh, j=lambda **k: journal.append(k), _journal=journal
    )


def _two_copies(tmp_path):
    out = []
    for name in ("U1", "U2"):
        d = tmp_path / name
        d.mkdir()
        _git(d, "init", "-q", "-b", "main")
        _git(d, "config", "user.email", "t@t")
        _git(d, "config", "user.name", "t")
        (d / "a.js").write_text("x", encoding="utf-8")
        (d / "b.js").write_text("x", encoding="utf-8")
        _git(d, "add", "-A")
        _git(d, "commit", "-q", "-m", "base")
        FB.lock_out_of_scope(str(d), ["a.js"], _sh)
        out.append(d)
    return out


def test_start_up_spares_the_copy_of_the_ticket_in_progress(tmp_path):
    u1, u2 = _two_copies(tmp_path)
    f = _factory(tmp_path, "U2")
    assert WS.unlock_stale_copies(f) == {"U1": 1}
    assert _writable(u1 / "b.js") and not _writable(u2 / "b.js")
    assert f._journal and f._journal[0]["etape"] == "verrous_leves"


def test_before_an_exit_every_copy_is_released(tmp_path):
    u1, u2 = _two_copies(tmp_path)
    f = _factory(tmp_path, "U2")
    assert WS.unlock_stale_copies(f, spare_current=False) == {"U1": 1, "U2": 1}
    assert _writable(u1 / "b.js") and _writable(u2 / "b.js")


def test_a_folder_that_is_not_a_copy_is_ignored(tmp_path):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "x.txt").write_text("x", encoding="utf-8")
    assert WS.unlock_stale_copies(_factory(tmp_path, None)) == {}


def test_a_failure_never_stops_the_start(tmp_path, monkeypatch):
    f = _factory(tmp_path, None)
    (tmp_path / "U1").mkdir()
    (tmp_path / "U1" / ".git").write_text("gitdir: x", encoding="utf-8")
    monkeypatch.setattr(FB, "unlock_copy", lambda d, sh: (_ for _ in ()).throw(RuntimeError("boom")))
    assert WS.unlock_stale_copies(f) == {}
    assert f._journal[-1]["etape"] == "verrous_leves_echec"


def test_a_factory_without_a_journal_or_a_work_dir_never_raises():
    assert WS.unlock_stale_copies(types.SimpleNamespace(state={})) == {}
