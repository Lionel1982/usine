"""proteger_principal: undoes what an agent wrote into the main repository during an attempt, but never what was already
there when the attempt began (the owner's own work)."""

import os
import subprocess
import time

from usine.repo.factory import Factory
from usine.repo.workspace import etat_principal, proteger_principal


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / "tracked.txt").write_text("one\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root, Factory(root, tmp_path / "home", {})


def _age(path, seconds):
    old = time.time() - seconds
    for p in [path] + ([os.path.join(r, x) for r, _d, fs in os.walk(path) for x in fs] if os.path.isdir(path) else []):
        os.utime(p, (old, old))


def test_without_a_start_time_everything_new_is_undone(tmp_path):
    root, f = _repo(tmp_path)
    avant = etat_principal(f)
    (root / "stray.txt").write_text("x")
    assert proteger_principal(f, avant) == ["stray.txt"]
    assert not (root / "stray.txt").exists()


def test_a_file_written_after_the_start_is_removed(tmp_path):
    root, f = _repo(tmp_path)
    avant = etat_principal(f)
    start = time.time() - 1
    (root / "stray.txt").write_text("x")
    assert proteger_principal(f, avant, depuis=start) == ["stray.txt"]
    assert not (root / "stray.txt").exists()
    assert f.respectes_principal == []


def test_a_folder_created_by_the_owner_before_the_start_is_kept(tmp_path):
    root, f = _repo(tmp_path)
    (root / "mcp").mkdir()
    (root / "mcp" / "server.py").write_text("print(1)")
    _age(str(root / "mcp"), 3600)
    avant = set()  # the snapshot did not see it (taken just before the owner's edit)
    start = time.time() - 60
    assert proteger_principal(f, avant, depuis=start) == []
    assert (root / "mcp" / "server.py").exists()
    assert f.respectes_principal == ["mcp/"]


def test_a_folder_with_one_recent_file_is_removed(tmp_path):
    root, f = _repo(tmp_path)
    (root / "mcp").mkdir()
    (root / "mcp" / "old.py").write_text("a")
    _age(str(root / "mcp"), 3600)
    start = time.time() - 60
    (root / "mcp" / "new.py").write_text("b")  # the agent added a file inside it during the attempt
    assert proteger_principal(f, set(), depuis=start) == ["mcp/"]
    assert not (root / "mcp").exists()


def test_a_tracked_file_edited_before_the_start_is_kept(tmp_path):
    root, f = _repo(tmp_path)
    (root / "tracked.txt").write_text("two\n")
    _age(str(root / "tracked.txt"), 3600)
    start = time.time() - 60
    assert proteger_principal(f, set(), depuis=start) == []
    assert (root / "tracked.txt").read_text() == "two\n"
    assert f.respectes_principal == ["tracked.txt"]


def test_a_tracked_file_edited_after_the_start_is_restored(tmp_path):
    root, f = _repo(tmp_path)
    avant = etat_principal(f)
    start = time.time() - 1
    (root / "tracked.txt").write_text("changed by the agent\n")
    assert proteger_principal(f, avant, depuis=start) == ["tracked.txt"]
    assert (root / "tracked.txt").read_text() == "one\n"


def test_what_was_already_in_the_snapshot_is_never_touched(tmp_path):
    root, f = _repo(tmp_path)
    (root / "mine.txt").write_text("x")
    avant = etat_principal(f)
    assert proteger_principal(f, avant, depuis=time.time() - 1) == []
    assert (root / "mine.txt").exists()
