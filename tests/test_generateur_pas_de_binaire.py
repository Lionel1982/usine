"""24/12 (B02A01): the code generator wrote text into boucle.gif; binary files are never written by hand."""
from __future__ import annotations

from usine.builtins import software

FAKE = {"path": "boucle.gif", "content": "GIF content would be generated here. This is a placeholder for the actual GIF file."}
PAGE = {"path": "index.html", "content": "<html></html>"}
TEST = {"path": "tests/test_page.py", "content": "def test_x():\n    assert 1\n"}


def test_system_prompt_forbids_writing_binary_files():
    assert "Never write a binary file by hand" in software.SYSTEM and "placeholder" in software.SYSTEM


def test_generation_refuses_a_binary_entry_and_names_it():
    err = software._generation_errors({"files": [PAGE, TEST, FAKE, {"path": "capture.png", "content": "x"}]})
    assert err and "boucle.gif" in err and "capture.png" in err and "capture or generation step" in err


def test_generation_without_binary_entries_is_unchanged():
    assert software._generation_errors({"files": [PAGE, TEST]}) is None


def test_text_formats_are_never_concerned():
    files = [{"path": p, "content": "x"} for p in ("a.svg", "a.md", "a.json", "a.css", "a.js", "a.toml", "a.txt", "a.html")]
    assert software.binary_entry_errors({"files": files}) is None


def test_a_change_may_not_add_a_new_binary_file_but_existing_assets_are_left_to_drop_binary_entries():
    existing = {"index.html": "<html></html>"}
    err = software.answer_problems({"files": [{"path": "index.html", "content": "<html>v2</html>"}, FAKE]}, existing)
    assert err and "boucle.gif" in err
    ok = software.answer_problems({"files": [{"path": "index.html", "content": "<html>v2</html>"}]}, existing)
    assert ok is None
