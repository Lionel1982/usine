"""Culprit of a red test (13/12, U233 to U236): the factory must not create a repair ticket that rewrites correct code when
the break comes from a delivered ticket. The decision is pure (no git); the git search only feeds it."""

import subprocess
import sys

import pytest

from usine.repo import workspace as WS
from usine.repo.workspace import pick_culprit


def test_the_first_commit_going_back_whose_parent_is_green_is_the_culprit():
    # newest first: the parents of c3 and c2 are red (already broken), the parent of c1 is green -> c1 turned it red
    assert pick_culprit([("c3", False), ("c2", False), ("c1", True)]) == "c1"


def test_the_newest_commit_is_the_culprit_when_its_parent_was_green():
    assert pick_culprit([("c3", True), ("c2", True)]) == "c3"


def test_no_examined_commit_with_a_green_parent_means_nobody_is_blamed():
    assert pick_culprit([("c3", False), ("c2", False)]) is None


def test_no_suspect_means_no_culprit():
    assert pick_culprit([]) is None


# ---------------------------------------------------------------- the git search, on throwaway repositories

NODE_OK = "process.exit(0)\n"
NODE_RED = "process.exit(1)\n"
TEST_COMMAND = f'"{sys.executable}" t.py'  # the "test" is a tiny script that exits 0 or 1, no node needed


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def _edit(repo, name, text, message):
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "commit", "-qam", message)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    (r / "t.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
    (r / "a.txt").write_text("1", encoding="utf-8")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "base")
    _git(r, "branch", "dernier-vert")
    monkeypatch.setattr(WS, "link_node_modules", lambda f, d: None)
    return r


class Fac:
    VERT = "dernier-vert"

    def __init__(self, work_dir):
        self.work_dir = work_dir

    def sh(self, cmd, cwd, timeout=60, env=None):
        r = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True, encoding="utf-8")
        return r.returncode, (r.stdout or "") + (r.stderr or "")


RED = "import sys; sys.exit(1)\n"


def _search(repo, tmp_path):
    return WS.culprit_of_red_test(Fac(tmp_path), str(repo), TEST_COMMAND)


def test_the_break_in_the_middle_is_found_with_its_ticket(repo, tmp_path):
    _edit(repo, "a.txt", "2", "U9 harmless change")
    _edit(repo, "t.py", RED, "R27 R26.1 two empty cards")
    _edit(repo, "a.txt", "3", "U10 later change")
    found = _search(repo, tmp_path)
    assert found["ticket"] == "R27" and found["subject"].startswith("R27")


def test_a_break_in_the_newest_commit_is_found(repo, tmp_path):
    _edit(repo, "t.py", RED, "U12 breaks the test")
    found = _search(repo, tmp_path)
    assert found["ticket"] == "U12"


def test_no_break_means_no_culprit(repo, tmp_path):
    _edit(repo, "a.txt", "2", "U9 harmless change")
    assert _search(repo, tmp_path) is None


def test_a_manual_commit_is_found_but_carries_no_ticket(repo, tmp_path):
    _edit(repo, "t.py", RED, "the owner : manual work")
    found = _search(repo, tmp_path)
    assert found is not None and found["ticket"] is None


def test_without_a_last_green_marker_nothing_is_blamed(repo, tmp_path):
    _git(repo, "branch", "-D", "dernier-vert")
    _edit(repo, "t.py", RED, "U12 breaks the test")
    assert _search(repo, tmp_path) is None


def test_a_break_older_than_the_window_is_not_blamed(repo, tmp_path):
    _edit(repo, "t.py", RED, "U1 breaks the test")
    for i in range(2, 6):
        _edit(repo, "a.txt", str(i), f"U{i} harmless change")
    assert WS.culprit_of_red_test(Fac(tmp_path), str(repo), TEST_COMMAND, limit=3) is None


def test_the_probe_leaves_no_worktree_behind(repo, tmp_path):
    _edit(repo, "t.py", RED, "U12 breaks the test")
    _search(repo, tmp_path)
    assert not list(tmp_path.glob("_sonde_*"))
    assert "_sonde_" not in _git(repo, "worktree", "list").stdout


def test_the_ticket_id_is_read_from_acceptance_and_split_ticket_subjects(repo, tmp_path):
    _edit(repo, "t.py", RED, "Test du sous-ticket R27 de R26 (redecoupage)")
    assert _search(repo, tmp_path)["ticket"] == "R27"
