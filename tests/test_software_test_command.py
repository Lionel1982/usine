"""Regression: planner test commands may use {project}/{python} and must not mask the project's real tests."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from usine.adapters import AdapterError
from usine.builtins import software


def _ctx(tmp_path, params):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return SimpleNamespace(params=params, inputs={}, workdir=work)


def test_project_placeholder_is_rendered_instead_of_raising_keyerror(tmp_path):
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_game.js").write_text("", encoding="utf-8")
    ctx = _ctx(tmp_path, {"command": ["{python}", "{project}/tests/test_game.js", "{out}/report.json"]})
    command, note = software.test_command_for(ctx, {"tests/test_game.js": ""}, root)
    assert note == ""
    assert command[0] == sys.executable
    assert command[1] == (root / "tests" / "test_game.js").as_posix()
    assert command[2] == (tmp_path / "work" / "out" / "report.json").as_posix()


def test_a_planned_python_test_that_does_not_exist_falls_back_to_the_real_js_tests(tmp_path):
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_game.js").write_text("", encoding="utf-8")
    files = {"tests/test_game.js": "", "game.js": ""}
    ctx = _ctx(tmp_path, {"command": ["{python}", "{project}/test_game_logic.py"]})
    command, note = software.test_command_for(ctx, files, root)
    assert command == ["node", "--test", "tests/test_game.js"]
    assert "missing path" in note and "auto-detected" in note


def test_a_valid_explicit_python_test_command_is_kept(tmp_path):
    root = tmp_path / "project"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    ctx = _ctx(tmp_path, {"command": ["{python}", "-m", "pytest", "tests"]})
    command, note = software.test_command_for(ctx, {"tests/test_app.py": ""}, root)
    assert command == [sys.executable, "-m", "pytest", "tests"] and note == ""


def test_no_command_uses_the_detected_js_runner(tmp_path):
    root = tmp_path / "project"
    ctx = _ctx(tmp_path, {})
    command, note = software.test_command_for(ctx, {"tests/test_game.js": ""}, root)
    assert command == ["node", "--test", "tests/test_game.js"] and note == ""


def test_unknown_braces_in_a_command_are_left_literal(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    ctx = _ctx(tmp_path, {"command": ["{python}", "-c", "print('{not_a_placeholder}')"]})
    command, _ = software.test_command_for(ctx, {"tests/test_app.py": ""}, root)
    assert command[2] == "print('{not_a_placeholder}')"


def test_missing_command_with_no_auto_detection_raises_a_clear_error(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    ctx = _ctx(tmp_path, {"command": ["{python}", "{project}/nope.py"]})
    with pytest.raises(AdapterError, match="missing file"):
        software.test_command_for(ctx, {"main.py": ""}, root)
