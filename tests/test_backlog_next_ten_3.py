"""PLAN-003 (bounded component recommendation) and PLAN-001 (comprehension gap report)."""
from __future__ import annotations

from usine import arbitration, product


# ------------------------------------------------------------------ PLAN-003: bounded recommendation
def test_recommend_component_prefers_deterministic_only_beyond_the_threshold():
    candidates = [
        {"id": "model.qwen", "deterministic": False, "expected_tokens": 8000, "expected_seconds": 90},
        {"id": "tool.ffmpeg", "deterministic": True, "expected_tokens": 0, "expected_seconds": 12},
    ]
    below = arbitration.recommend_component(candidates, token_threshold=10_000)
    assert below["component_id"] == "model.qwen" and below["deterministic"] is False

    above = arbitration.recommend_component(candidates, token_threshold=5_000)
    assert above["component_id"] == "tool.ffmpeg" and above["deterministic"] is True
    assert above["avoided"]["id"] == "model.qwen"
    assert "ffmpeg" in above["reason"] and "8000" in above["reason"]


def test_recommend_component_never_drops_the_model_without_an_alternative():
    candidates = [
        {"id": "model.qwen", "deterministic": False, "expected_tokens": 8000, "expected_seconds": 90},
    ]
    out = arbitration.recommend_component(candidates, token_threshold=5_000)
    assert out["component_id"] == "model.qwen" and out["avoided"] is None
    assert arbitration.recommend_component([], token_threshold=5_000)["component_id"] is None


# ------------------------------------------------------------------ PLAN-001: comprehension gap report
def test_comprehension_report_surfaces_an_unaddressed_constraint_and_open_unknown():
    report = product.comprehension_report(
        "Crée un jeu. Le joueur doit récupérer la clé avant d'ouvrir la porte. Sans combat ni violence.",
        spec="Un jeu où le joueur récupère une clé puis ouvre une porte.",
        acceptance=["Le joueur peut ouvrir la porte après avoir la clé"],
        constraints=[],
        unknowns=["la durée de la partie"],
    )
    assert len(report["constraints_detected"]) == 2
    assert "Sans combat ni violence" in report["constraints_missing"]
    assert report["coverage"] == 0.5
    assert report["unknowns"][0]["status"] == "open"


def test_comprehension_report_counts_a_constraint_actually_written_in_the_spec():
    report = product.comprehension_report(
        "Un jeu sans combat.",
        spec="Un jeu de réflexion sans combat.",
        acceptance=["Le jeu n'a aucun combat"],
        constraints=[],
        unknowns=["le style graphique"],
    )
    assert report["constraints_detected"] == ["Un jeu sans combat"]
    assert report["constraints_missing"] == []
    assert report["coverage"] == 1.0
    assert report["unknowns"][0]["status"] == "open"  # "style graphique" not in the spec
