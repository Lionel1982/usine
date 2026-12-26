"""Le code des opérations et des contrôles se recharge à chaud : validé, restauré en cas d'échec, importeurs mis à jour."""
import importlib
import sys
import time

import pytest

from usine import hot_code


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(hot_code, "HOT_MODULES", frozenset({"hotdemo_ops", "hotdemo_user"}))
    for k in ("_stamps", "_baseline", "_errors", "applied"):
        monkeypatch.setattr(hot_code, k, {})
    (tmp_path / "hotdemo_ops.py").write_text("def check(x):\n    return 'v1'\n", encoding="utf-8")
    (tmp_path / "hotdemo_user.py").write_text("from hotdemo_ops import check\n\ndef run():\n    return check(1)\n", encoding="utf-8")
    ops = importlib.import_module("hotdemo_ops")
    user = importlib.import_module("hotdemo_user")
    hot_code.prime()
    yield tmp_path, ops, user
    for n in ("hotdemo_ops", "hotdemo_user"):
        sys.modules.pop(n, None)


def _write(tmp, name, text):
    p = tmp / f"{name}.py"
    p.write_text(text, encoding="utf-8")
    t = time.time() + 5
    import os
    os.utime(p, (t, t))


def test_changed_code_is_reloaded_and_from_imports_follow(demo):
    tmp, ops, user = demo
    assert user.run() == "v1" and hot_code.changed() == []
    _write(tmp, "hotdemo_ops", "def check(x):\n    return 'v2'\n")
    assert hot_code.reload_changed() == ["hotdemo_ops"]
    assert ops.check(1) == "v2" and user.run() == "v2"  # `from hotdemo_ops import check` a suivi
    assert hot_code.reload_changed() == []  # une seule fois


def test_syntax_error_is_refused_and_old_code_stays(demo):
    tmp, ops, user = demo
    _write(tmp, "hotdemo_ops", "def check(x:\n    return 'oops'\n")
    assert hot_code.reload_changed() == []
    assert user.run() == "v1" and ops.check(1) == "v1"
    assert hot_code.errors() and "refusé" in hot_code.errors()[0]
    _write(tmp, "hotdemo_ops", "def check(x):\n    return 'v3'\n")  # corrigé : repris tout seul
    assert hot_code.reload_changed() == ["hotdemo_ops"] and user.run() == "v3" and not hot_code.errors()


def test_import_time_failure_and_failed_selftest_restore_everything(demo):
    tmp, ops, user = demo
    _write(tmp, "hotdemo_ops", "raise RuntimeError('boom')\n")
    assert hot_code.reload_changed() == [] and ops.check(1) == "v1" and user.run() == "v1"
    _write(tmp, "hotdemo_ops", "def check(x):\n    return 'v4'\n\ndef hot_selftest():\n    assert check(1) == 'attendu'\n")
    assert hot_code.reload_changed() == [] and ops.check(1) == "v1" and user.run() == "v1"
    assert "refusé" in hot_code.errors()[0]


def test_core_modules_are_never_hot():
    for n in ("usine.engine", "usine.orchestrator", "usine.store", "usine.web", "usine.app", "usine.hot", "usine.contracts"):
        assert not hot_code.is_hot(n)
    for n in ("usine.wf.ops_native", "usine.builtins.refine3d", "usine.quality.checks", "usine.modeler"):
        assert hot_code.is_hot(n)
