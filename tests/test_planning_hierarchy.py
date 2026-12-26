"""The Planner must decompose product-first plans into linked, verifiable subgoals and tasks."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from usine import meta, planning, product
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Task


def _bp():
    return product.normalise_blueprint({
        "intent": "Un jeu où le joueur réactive une balise",
        "success_criteria": ["la balise réagit", "le HUD suit la progression"],
        "criteria": [
            {"criterion_id": "crit_balise", "text": "La balise réagit à l'interaction", "kind": "functional", "verification": "test navigateur"},
            {"criterion_id": "crit_hud", "text": "Le HUD affiche la progression", "kind": "functional", "verification": "lecture du DOM"},
        ],
    }, "jeu", "tkt_test")


def _good_answer():
    return {
        "title": "Le veilleur", "spec": "Un jeu jouable", "acceptance": ["balise réactive"], "unknowns": [], "recipe": "",
        "blueprint": {
            "intent": "Un jeu où le joueur réactive une balise",
            "success_criteria": ["la balise réagit", "le HUD suit la progression"],
            "criteria": [
                {"criterion_id": "crit_balise", "text": "La balise réagit à l'interaction", "kind": "functional", "verification": "test navigateur"},
                {"criterion_id": "crit_hud", "text": "Le HUD affiche la progression", "kind": "functional", "verification": "lecture du DOM"},
            ],
        },
        "subgoals": [{
            "subgoal_id": "sg_play", "title": "Assembler une boucle de jeu vérifiable",
            "objective": "Produire le jeu et prouver les interactions", "justification": "Le jeu doit être jouable, pas seulement décrit",
            "criterion_ids": ["crit_balise", "crit_hud"], "success_criteria": ["la balise et le HUD réagissent"],
            "expected_outputs": ["jeu exécutable"], "evidence": ["vérification navigateur"],
        }],
        "tasks": [
            {
                "key": "game", "title": "Écrire la scène avec la balise interactive", "capability": "software.generate",
                "subgoal_id": "sg_play", "justification": "La scène porte l'interaction et l'affichage attendus",
                "criterion_ids": ["crit_balise", "crit_hud"], "success_criteria": ["la balise réagit et le HUD suit"],
                "expected_outputs": ["jeu lançable"], "evidence": ["vérification navigateur"],
            },
        ],
    }


def test_quality_gate_rejects_flat_plan_and_accepts_linked_hierarchy():
    bp = _bp()
    flat = {"tasks": [{"key": "game", "title": "Écrire le jeu", "capability": "software.generate"}]}
    hierarchy, errors, warnings = planning.quality_gate(deepcopy(flat), bp, {"software.generate": {}}, "jeu")
    assert hierarchy is not None  # the report is still returned for diagnosis
    assert any("subgoals" in e for e in errors)
    assert any("justification" in w for w in warnings)
    assert any("sous-objectif" in e for e in errors)
    assert planning.quality_gate(deepcopy(_good_answer()), _bp(), {"software.generate": {}}, "jeu")[1] == []


def test_quality_gate_reports_missing_coverage_duplicate_and_unknown_capability():
    answer = _good_answer()
    answer["tasks"][0]["capability"] = "media.invented"
    answer["tasks"].append(deepcopy(answer["tasks"][0]))
    # A second task with the same title/capability and an unknown criterion exercises all guards.
    answer["tasks"][1]["criterion_ids"] = ["crit_inexistant"]
    _, errors, _ = planning.quality_gate(answer, _bp(), {"software.generate": {}}, "jeu")
    joined = "\n".join(errors)
    assert "capacité inconnue" in joined
    assert "redondantes" in joined
    assert "critères inconnus" in joined
    uncovered = _good_answer()
    uncovered["tasks"][0]["criterion_ids"] = ["crit_balise"]
    _, uncovered_errors, _ = planning.quality_gate(uncovered, _bp(), {"software.generate": {}}, "jeu")
    assert "critère requis non couvert" in "\n".join(uncovered_errors)


def test_quality_gate_completes_missing_editorial_fields_with_warnings():
    answer = {
        "subgoals": [{
            "subgoal_id": "sg_01", "title": "Assembler une boucle de jeu vérifiable",
            "objective": "Produire le jeu et prouver les interactions",
        }],
        "tasks": [
            {"key": "task_01", "title": "Écrire la scène avec la balise interactive", "capability": "software.generate", "subgoal_id": "sg_01"},
            {"key": "task_02", "title": "Afficher le HUD de progression", "capability": "software.generate", "subgoal_id": "sg_01"},
        ],
    }
    hierarchy, errors, warnings = planning.quality_gate(answer, _bp(), {"software.generate": {}}, "jeu")
    assert errors == []
    task = answer["tasks"][0]
    assert task["justification"] and task["success_criteria"] and task["expected_outputs"] and task["evidence"]
    assert task["criterion_ids"] and hierarchy["subgoals"][0]["criterion_ids"]
    assert hierarchy["subgoals"][0]["justification"] and hierarchy["subgoals"][0]["success_criteria"]
    assert hierarchy["subgoals"][0]["evidence"] and hierarchy["subgoals"][0]["expected_outputs"]
    assert hierarchy["coverage"]["uncovered"] == []
    joined = "\n".join(warnings)
    assert "tâche task_01 sans justification" in joined
    assert "tâche task_01 sans `success_criteria` vérifiable" in joined
    assert "tâche task_01 sans `expected_outputs` vérifiable" in joined
    assert "tâche task_01 sans `evidence` vérifiable" in joined
    assert "sous-objectif sg_01 ne cite aucun critère vérifiable du blueprint" in joined
    assert "tâche task_01 ne cite aucun critère du blueprint" in joined


def test_quality_gate_refuses_plan_with_no_criterion_mentioned_anywhere():
    answer = {
        "subgoals": [{
            "subgoal_id": "sg_01", "title": "Assembler une boucle de jeu vérifiable",
            "objective": "Produire le jeu et prouver les interactions",
        }],
        "tasks": [
            {"key": "task_01", "title": "Écrire la scène de jeu", "capability": "software.generate", "subgoal_id": "sg_01"},
            {"key": "task_02", "title": "Configurer les contrôles finaux", "capability": "software.generate", "subgoal_id": "sg_01"},
        ],
    }
    _, errors, _ = planning.quality_gate(answer, _bp(), {"software.generate": {}}, "jeu")
    assert errors
    joined = "\n".join(errors)
    assert "sous-objectif sg_01 ne cite aucun critère vérifiable du blueprint" in joined
    assert "tâche task_01 ne cite aucun critère du blueprint" in joined
    assert "tâche task_02 ne cite aucun critère du blueprint" in joined


def test_quality_gate_derives_only_the_criterion_designated_by_the_text():
    answer = {
        "subgoals": [{
            "subgoal_id": "sg_01", "title": "Assembler la boucle de balise",
            "objective": "Produire le jeu et prouver les interactions", "criterion_ids": ["crit_balise"],
        }],
        "tasks": [
            {"key": "task_01", "title": "Écrire la scène avec la balise interactive", "capability": "software.generate", "subgoal_id": "sg_01"},
            {"key": "task_02", "title": "Contrôler les sorties du HUD", "capability": "software.generate", "subgoal_id": "sg_01", "criterion_ids": ["crit_hud"]},
        ],
    }
    hierarchy, errors, warnings = planning.quality_gate(answer, _bp(), {"software.generate": {}}, "jeu")
    assert errors == []
    assert hierarchy["subgoals"][0]["criterion_ids"] == ["crit_balise"]
    assert answer["tasks"][0]["criterion_ids"] == ["crit_balise"]
    assert any("tâche task_01 ne cite aucun critère du blueprint — complété automatiquement : crit_balise" in w for w in warnings)


def test_quality_gate_still_refuses_unknown_capability_unknown_criterion_and_uncovered_criterion():
    unknown_cap = _good_answer()
    unknown_cap["tasks"][0]["capability"] = "media.invented"
    _, cap_errors, _ = planning.quality_gate(unknown_cap, _bp(), {"software.generate": {}}, "jeu")
    assert any("capacité inconnue" in e for e in cap_errors)
    unknown_criterion = _good_answer()
    unknown_criterion["tasks"][0]["criterion_ids"] = ["crit_balise", "crit_inexistant"]
    _, crit_errors, _ = planning.quality_gate(unknown_criterion, _bp(), {"software.generate": {}}, "jeu")
    assert any("critères inconnus" in e for e in crit_errors)
    uncovered = _good_answer()
    uncovered["tasks"][0]["criterion_ids"] = ["crit_balise"]
    _, uncovered_errors, _ = planning.quality_gate(uncovered, _bp(), {"software.generate": {}}, "jeu")
    assert any("critère requis non couvert" in e for e in uncovered_errors)


def test_quality_gate_rebuilds_missing_top_level_subgoals_from_task_links():
    answer = _good_answer()
    answer.pop("subgoals")
    hierarchy, errors, warnings = planning.quality_gate(answer, _bp(), {"software.generate": {}}, "jeu")
    assert errors == []
    assert hierarchy["subgoals"][0]["subgoal_id"] == "sg_play"
    assert answer["subgoals"][0]["subgoal_id"] == "sg_play"
    assert any("reconstitués" in w for w in warnings)


def test_quality_gate_accepts_a_subgoal_map_and_keeps_the_task_links():
    answer = _good_answer()
    subgoals = answer.pop("subgoals")
    answer["subgoals"] = {subgoals[0]["subgoal_id"]: subgoals[0]}
    hierarchy, errors, _ = planning.quality_gate(answer, _bp(), {"software.generate": {}}, "jeu")
    assert errors == [] and hierarchy["subgoals"][0]["subgoal_id"] == "sg_play"


def test_planner_retries_after_decomposition_gate_feedback_and_saves_quality(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Un jeu avec une balise")
        task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
        bad = _good_answer()
        bad.pop("subgoals")
        bad["blueprint"] = _bp()
        for t in bad["tasks"]:
            for key in ("subgoal_id", "justification", "criterion_ids", "success_criteria", "expected_outputs", "evidence"):
                t.pop(key, None)
        good = _good_answer()
        prompts: list[str] = []
        answers = [bad, good]

        def fake(ctx, role, prompt, schema, system="", **kw):
            prompts.append(prompt)
            return deepcopy(answers.pop(0))

        monkeypatch.setattr(planner, "ask_json", fake)
        monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
        saved = []
        ctx = SimpleNamespace(
            inputs={"request": "Crée un jeu avec une balise.", "project_id": None, "attachments": []},
            params={"replan": "test"}, settings=app.settings, task=task,
            catalogue={"software.generate": {}, "software.test": {}, "deliver.package": {}},
            artifacts=SimpleNamespace(store=app.store),
            save_json=lambda name, obj, **kw: saved.append((name, obj)) or app.artifacts.put_json(name, obj, ticket_id=ticket.id, **kw),
        )
        result = planner.plan(ctx)
        assert len(prompts) == 2
        assert "decomposition quality gate" in prompts[1]
        assert result.outputs["plan_quality"] == "pass"
        assert result.outputs["plan_criteria"] == 2
        assert result.outputs["plan_subgoals"] == 1
        assert "planning/decomposition.json" in [n for n, _ in saved]
        assert "planning/quality.json" in [n for n, _ in saved]
        decomposition = next(v for n, v in saved if n == "planning/decomposition.json")
        assert decomposition["root_goal"]["goal_id"].startswith("goal_")
        assert decomposition["coverage"]["uncovered"] == []
        assert all(t["justification"] for t in result.new_tasks)
    finally:
        app.close()


def test_ledger_brief_exposes_observed_criteria_and_gaps_without_rewriting_goal():
    brief = planning.ledger_brief({
        "ledger": {"original_goal": "Faire un jeu", "subgoals": [{"id": "sg_1", "status": "active", "title": "Scènes"}]},
        "progress": {
            "counts": {"criteria_satisfied": 1, "criteria_total": 2},
            "criteria": [{"id": "crit_01", "status": "satisfied", "text": "Scène ouverte", "reason": "preuve navigateur", "blueprint_criterion_id": "crit_flow"}],
            "gaps": [{"key": "gap_inventory", "text": "Inventaire non vérifié"}],
        },
    })
    assert "Faire un jeu" in brief and "crit_flow" in brief and "gap_inventory" in brief
    assert "Reuse validated artifacts" in brief


def test_goal_ledger_keeps_the_blueprint_criterion_link(tmp_path):
    app = build(load(tmp_path / "home"))
    try:
        ticket = app.engine.create_ticket("Un jeu")
        criteria = meta._criteria(ticket, {"success_criteria": [], "criteria": _bp()["criteria"]})
        by_text = {c["text"]: c for c in criteria}
        linked = by_text["La balise réagit à l'interaction"]
        assert linked["blueprint_criterion_id"] == "crit_balise"
        assert linked["verification"] == "test navigateur"
        assert linked["source"] == "blueprint.criteria"
    finally:
        app.close()
