"""Réglages rechargeables à chaud : validation avant prise en compte, version, retour arrière."""
from pathlib import Path

from usine import config, hot


def _settings(tmp_path: Path):
    config.init_home(tmp_path)
    return config.load(tmp_path)


def _put(home: Path, key: str, text: str):
    p = hot.prompt_path(home, key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _default():
    from usine.builtins import planner
    return planner.SYSTEM


def test_prompt_override_applied_without_restart(tmp_path):
    s = _settings(tmp_path)
    assert hot.system_for(s.home, _default()) == _default()
    _put(s.home, "planner.system", "Nouvelle consigne du planificateur, plus précise.")
    assert hot.system_for(s.home, _default()) == "Nouvelle consigne du planificateur, plus précise."
    assert hot.version_label(s.home) == "r1"
    assert hot.system_for(s.home, "autre consigne inconnue") == "autre consigne inconnue"


def test_invalid_prompt_keeps_last_valid(tmp_path):
    s = _settings(tmp_path)
    p = _put(s.home, "planner.system", "Consigne valide numéro un pour le planificateur.")
    assert hot.system_for(s.home, _default()).startswith("Consigne valide")
    p.write_text("trop court", encoding="utf-8")
    assert hot.system_for(s.home, _default()).startswith("Consigne valide")  # refusée, l'ancienne reste
    brief = hot.brief(s.home)
    assert brief["errors"] and "trop courte" in brief["errors"][0]
    assert brief["version"] == "r1"
    p.write_bytes(b"\xff\xfe\x00 pas de l'utf-8" * 5)
    assert hot.system_for(s.home, _default()).startswith("Consigne valide")


def test_rollback_prompt_stack_then_origin(tmp_path):
    s = _settings(tmp_path)
    _put(s.home, "planner.system", "Version A de la consigne du planificateur.")
    hot.system_for(s.home, _default())
    _put(s.home, "planner.system", "Version B de la consigne du planificateur.")
    assert hot.system_for(s.home, _default()).startswith("Version B")
    hot.rollback(s.home, "planner.system")
    assert hot.system_for(s.home, _default()).startswith("Version A")
    hot.rollback(s.home, "planner.system")
    assert hot.system_for(s.home, _default()) == _default()  # retour à la consigne d'origine


def test_settings_hot_sections_applied_invalid_rejected_cold_flagged(tmp_path):
    s = _settings(tmp_path)
    hot.reload_settings(s)
    toml = s.home / "usine.toml"
    base = toml.read_text(encoding="utf-8")
    llm_ref = s.llm
    toml.write_text(base + "\n[plan]\nmax_tasks = 7\n", encoding="utf-8")
    hot.reload_settings(s)
    assert s.plan.max_tasks == 7 and s.llm is llm_ref
    toml.write_text(base + "\n[plan\nbroken", encoding="utf-8")  # TOML cassé
    hot.reload_settings(s)
    assert s.plan.max_tasks == 7 and "refusé" in hot.brief(s.home)["errors"][0]
    toml.write_text(base.replace("port = 8765", "port = 9999") + "\n[plan]\nmax_tasks = 9\n", encoding="utf-8")
    hot.reload_settings(s)
    assert s.plan.max_tasks == 9 and s.web.port == 8765 and "web" in hot.brief(s.home)["restart_needed"]


def test_settings_rollback_restores_previous(tmp_path):
    s = _settings(tmp_path)
    hot.reload_settings(s)
    toml = s.home / "usine.toml"
    base = toml.read_text(encoding="utf-8")
    toml.write_text(base + "\n[plan]\nmax_tasks = 7\n", encoding="utf-8")
    hot.reload_settings(s)
    toml.write_text(base + "\n[plan]\nmax_tasks = 11\n", encoding="utf-8")
    hot.reload_settings(s)
    assert s.plan.max_tasks == 11
    hot.rollback(s, "usine.toml")
    assert s.plan.max_tasks == 7


def test_components_new_valid_registered_invalid_refused(tmp_path):
    from usine.registry import Registry
    from usine.store import Store

    s = _settings(tmp_path)
    reg = Registry(Store(tmp_path / "t.db"))
    hot.prime(s, reg)
    folder = s.home / "components"
    (folder / "mauvais.toml").write_text("id = 3\n[[", encoding="utf-8")
    assert hot.reload_components(s, reg) == []
    assert any("mauvais.toml" in e for e in hot.brief(s.home)["errors"])
    src = next((Path(config.__file__).parent / "components").glob("builtin.audio-sfx.toml"))
    (folder / "nouveau.toml").write_text(src.read_text(encoding="utf-8").replace('id = "builtin.audio-sfx"', 'id = "hot.test"'), encoding="utf-8")
    assert "hot.test" in hot.reload_components(s, reg) and "hot.test" in reg.components


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_throttle(monkeypatch):
    monkeypatch.setattr(hot, "POLL_S", 0.0)
    hot._states.clear()
