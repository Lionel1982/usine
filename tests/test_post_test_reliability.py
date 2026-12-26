"""Regression tests from the an earlier production production: ledger, review truth, recipe gate."""

from __future__ import annotations

from types import SimpleNamespace

from usine import meta, planning, product
from usine.app import build
from usine.config import load


def _app(tmp_path):
    return build(load(tmp_path / "home"))


def _host(app):
    return SimpleNamespace(engine=app.engine, artifacts=app.artifacts, settings=app.settings, registry=app.registry, home=app.settings.home)


def _blueprint(request="Un jeu interactif"):
    return product.normalise_blueprint({
        "intent": request, "success_criteria": ["Le parcours complet est jouable et vérifié"],
        "criteria": [
            {"criterion_id": "crit_play", "text": "Le parcours complet est jouable et vérifié", "kind": "functional", "verification": "test navigateur"},
            {"criterion_id": "crit_visual", "text": "Les scènes et objets sont visuellement cohérents", "kind": "quality", "verification": "inspection visuelle"},
        ],
    }, request, "tkt_late")


def test_ledger_created_before_blueprint_is_reconciled_without_rewriting_goal(tmp_path):
    app = _app(tmp_path)
    try:
        t = app.engine.create_ticket("Un jeu interactif", goal="Objectif original à préserver")
        ledger, _ = meta.ensure_ledger(_host(app), t.id)
        assert ledger["blueprint_id"] is None and len(ledger["success_criteria"]) == 1
        old_id = ledger["success_criteria"][0]["id"]
        app.artifacts.put_json(product.BLUEPRINT_NAME, _blueprint(), ticket_id=t.id)
        ledger2, event = meta.ensure_ledger(_host(app), t.id)
        assert ledger2["original_goal"] == "Objectif original à préserver"
        assert ledger2["blueprint_id"] == _blueprint()["blueprint_id"]
        assert ledger2["criteria_reconciled"]["added"]
        by_bp = {c.get("blueprint_criterion_id"): c for c in ledger2["success_criteria"]}
        assert "crit_play" in by_bp and "crit_visual" in by_bp
        old = next(c for c in ledger2["success_criteria"] if c["id"] == old_id)
        assert old["required"] is False and old["superseded_by_blueprint_id"] == ledger2["blueprint_id"]
        assert event is not None and event.type == "goal.criteria_reconciled"
        again, created = meta.ensure_ledger(_host(app), t.id)
        assert created is None and again["criteria_reconciled"] == ledger2["criteria_reconciled"]
        observed = meta.reconcile_ticket(_host(app), t.id)
        assert len(observed["progress"]["criteria"]) >= 2
        assert {c.get("blueprint_criterion_id") for c in observed["progress"]["criteria"]} >= {"crit_play", "crit_visual"}
    finally:
        app.close()


def test_progress_blocks_follow_the_latest_judge_upheld_and_not_rejected_expert_blocks(tmp_path, monkeypatch):
    app = _app(tmp_path)
    try:
        import usine.review as review_module

        monkeypatch.setattr(review_module, "view", lambda store, tid: {
            "opinions": [
                {"expert": "Game Designer", "round": 7, "status": "succeeded", "items": [
                    {"kind": "block", "text": "La clé est inutilisée"}, {"kind": "block", "text": "Un bloc rejeté"},
                ]},
            ],
            "verdicts": [{"round": 7, "status": "succeeded", "decision": "reservations", "upheld": [
                {"kind": "block", "text": "La clé est inutilisée", "argument": "raison retenue", "expert": "Game Designer"},
            ], "rejected": [{"kind": "block", "text": "Un bloc rejeté"}]}],
        })
        info = meta._review_info(app.store, "tkt_review", [])
        assert [b["text"] for b in info["blocks"]] == ["La clé est inutilisée"]
        assert info["accepted"] is True and info["round"] == 7
    finally:
        app.close()


def test_recipe_plan_with_blueprint_gets_a_contract_and_passes_the_gate(tmp_path):
    recipe = {
        "id": "demo-recipe", "title": "Petite application", "when": "Quand une application web est demandée",
        "acceptance": ["L'application s'ouvre"],
        "tasks": [
            {"key": "build", "title": "Construire l'application et ses tests", "capability": "software.generate"},
            {"key": "test", "title": "Exécuter les tests de l'application", "capability": "software.test", "depends_on": ["build"]},
        ],
    }
    bp = _blueprint()
    answer = {"tasks": [], "subgoals": [], "recipe": "demo-recipe"}
    planning.apply_recipe_contract(answer, recipe, bp)
    hierarchy, errors, warnings = planning.quality_gate(answer, bp, {"software.generate": {}, "software.test": {}}, "application")
    assert errors == []
    assert hierarchy["coverage"]["uncovered"] == []
    assert all(t["subgoal_id"] == "sg_recipe_demo_recipe" for t in answer["tasks"])
    assert len(hierarchy["subgoals"]) == 1
