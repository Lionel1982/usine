"""The factory picks the installed model that measurably succeeds best for a role, and leaves the configuration alone otherwise."""
import json

from usine import autochoice


def log(home, rows):
    d = home / "logs"
    d.mkdir(parents=True, exist_ok=True)
    (d / "llm_calls.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def calls(role, model, ok, bad):
    return [{"qui": f"{role} titre", "modele": model, "profil": "texte", "ok": True, "secondes": 5}] * ok + [
        {"qui": f"{role} titre", "modele": model, "profil": "texte", "ok": False, "secondes": 5}] * bad


def test_a_clearly_better_installed_model_replaces_the_configured_one(tmp_path):
    log(tmp_path, calls("judge", "big", 4, 6) + calls("judge", "small", 9, 1))
    model, why = autochoice.pick(tmp_path, "judge", "big", {"big", "small"})
    assert model == "small" and "9/10" in why and "4/10" in why


def test_not_installed_or_too_few_calls_or_small_gap_change_nothing(tmp_path):
    log(tmp_path, calls("judge", "big", 4, 6) + calls("judge", "small", 9, 1) + calls("writer", "a", 8, 2) + calls("writer", "b", 9, 1) + calls("planner", "x", 2, 0))
    assert autochoice.pick(tmp_path, "judge", "big", {"big"}) is None  # better model not installed
    assert autochoice.pick(tmp_path, "writer", "a", {"a", "b"}) is None  # gap of 0.1 < margin
    assert autochoice.pick(tmp_path, "planner", "x", {"x", "y"}) is None  # configured model has too few calls
    assert autochoice.pick(tmp_path, "judge", "unknown", {"unknown", "small"}) is None  # no evidence on the configured model


def test_other_roles_and_search_steps_are_not_counted(tmp_path):
    log(tmp_path, calls("writer", "small", 10, 0) + [{"qui": "judge x", "modele": "small", "etape": "recherche_web", "ok": True}] * 20 + calls("judge", "big", 5, 5))
    assert autochoice.pick(tmp_path, "judge", "big", {"big", "small"}) is None
    assert autochoice.call_stats(tmp_path / "logs" / "llm_calls.jsonl", "judge") == {"big": (10, 5, 5.0)}


def test_model_for_uses_the_automatic_choice(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from usine.builtins import llm

    log(tmp_path, calls("judge", "big", 4, 6) + calls("judge", "small", 9, 1))
    monkeypatch.setattr(autochoice, "installed", lambda url: {"big", "small"})
    logs = []
    s = SimpleNamespace(models={"judge": "big"}, home=tmp_path, db_path=tmp_path / "x.db", ollama=SimpleNamespace(url="http://x"),
                        llm=SimpleNamespace(sequences={}, routing=True, routing_min_attempts=8, routing_margin=0.15))
    ctx = SimpleNamespace(params={}, inputs={}, settings=s, log=logs.append)
    assert llm.model_for(ctx, "judge") == "small" and "choix automatique" in logs[0]
    ctx.params = {"model": "big"}
    assert llm.model_for(ctx, "judge") == "big"
