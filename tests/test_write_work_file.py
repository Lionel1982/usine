"""write_work_file (13/12, U232 and U233): the developer's brief lives in a file of the ticket's working copy that an earlier attempt
may have left read-only. The loop died on a PermissionError every minute until the attribute was lifted by hand."""

import os
import stat

import pytest

from usine.repo.workspace import write_work_file


def _read_only(path):
    os.chmod(path, stat.S_IREAD)


def test_a_new_file_is_written(tmp_path):
    p = tmp_path / "consigne.md"
    write_work_file(str(p), "hello")
    assert p.read_text(encoding="utf-8") == "hello"


def test_an_existing_file_is_overwritten(tmp_path):
    p = tmp_path / "consigne.md"
    p.write_text("old", encoding="utf-8")
    write_work_file(str(p), "new")
    assert p.read_text(encoding="utf-8") == "new"


def test_a_read_only_file_is_overwritten_and_made_writable(tmp_path):
    p = tmp_path / "consigne.md"
    p.write_text("old", encoding="utf-8")
    _read_only(p)
    write_work_file(str(p), "new")
    assert p.read_text(encoding="utf-8") == "new"
    assert os.access(p, os.W_OK)


def test_non_ascii_text_survives(tmp_path):
    p = tmp_path / "consigne.md"
    write_work_file(str(p), "Réparer le test é à ü ✓")
    assert p.read_text(encoding="utf-8") == "Réparer le test é à ü ✓"


def test_a_missing_folder_is_still_an_error(tmp_path):
    with pytest.raises(OSError):
        write_work_file(str(tmp_path / "absent" / "consigne.md"), "x")


def test_a_permission_error_on_a_missing_file_is_not_hidden(tmp_path, monkeypatch):
    real_open = open

    def refuse(path, *a, **k):
        if str(path).endswith("never.md"):
            raise PermissionError("denied")
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", refuse)
    with pytest.raises(PermissionError):
        write_work_file(str(tmp_path / "never.md"), "x")
