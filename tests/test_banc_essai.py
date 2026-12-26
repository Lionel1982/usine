"""BANC-* items from the 2026-12-22/23 bench: deterministic fixes, no GPU/model needed."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from usine import autochoice
from usine.adapters.base import AdapterError
from usine.builtins.llm import preflight_models


def _llm_ctx(model: str, home) -> SimpleNamespace:
    return SimpleNamespace(
        params={},
        settings=SimpleNamespace(
            models={"planner": model, "decomposer": model},
            llm=None,
            ollama=SimpleNamespace(url="http://127.0.0.1:11434"),
            home=home,
            db_path=home / "usine.db",
        ),
    )


def test_preflight_fails_once_when_the_planner_model_is_missing(tmp_path, monkeypatch):
    # 23/12: a missing model is replaced by an installed one that can serve the role; it only fails when none can
    ctx = _llm_ctx("gemma4-26b-a4b-q3km", tmp_path)
    monkeypatch.setattr(autochoice, "installed", lambda url: {"llama3:8b"})
    with pytest.raises(AdapterError, match="gemma4-26b-a4b-q3km"):
        preflight_models(ctx, ["planner"])


def test_a_missing_model_falls_back_to_an_installed_one(tmp_path, monkeypatch):
    from usine.builtins.llm import model_for

    ctx = _llm_ctx("gemma4-26b-a4b-q3km", tmp_path)
    monkeypatch.setattr(autochoice, "installed", lambda url: {"qwen3-coder:30b"})
    assert model_for(ctx, "planner") == "qwen3-coder:30b"  # the default of the role, installed
    preflight_models(ctx, ["planner"])  # no raise: the run goes on with it instead of failing 8 times
    monkeypatch.setattr(autochoice, "installed", lambda url: {"gemma4-26b-a4b-q3km"})
    assert model_for(ctx, "planner") == "gemma4-26b-a4b-q3km"  # installed: untouched


def test_preflight_passes_when_the_model_is_installed(tmp_path, monkeypatch):
    ctx = _llm_ctx("qwen3-coder:30b", tmp_path)
    monkeypatch.setattr(autochoice, "installed", lambda url: {"qwen3-coder:30b"})
    preflight_models(ctx, ["planner"])  # no raise


def test_preflight_is_silent_when_ollama_is_unreachable(tmp_path, monkeypatch):
    ctx = _llm_ctx("gemma4-26b-a4b-q3km", tmp_path)
    monkeypatch.setattr(autochoice, "installed", lambda url: set())
    preflight_models(ctx, ["planner"])  # no raise: the real call reports reachability
