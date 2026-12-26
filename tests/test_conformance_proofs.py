"""PLAN-005 / FIAB-001 — preuve par critère, domaines typés et refus des faux succès.

These tests pin the rule: a blueprint criterion is satisfied only by a real, inspected proof
produced by a succeeded task explicitly linked to it. A model claim, a missing file, a failing
linked test or an uninspected artefact never turns a criterion into a success.
"""

from __future__ import annotations

from types import SimpleNamespace

from usine import conformance, meta, product, review
from usine import production_metrics as PM
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


def _host(app):
    return SimpleNamespace(engine=app.engine, artifacts=app.artifacts, settings=app.settings,
                           registry=app.registry, home=app.settings.home)


def _blueprint():
    return product.normalise_blueprint({
        "intent": "Un petit jeu interactif",
        "criteria": [
            {"criterion_id": "crit_scene", "text": "La scène d'accueil s'affiche avec le phare",
             "kind": "functional", "domain": "Scènes", "verification": "capture navigateur"},
            {"criterion_id": "crit_inv", "text": "La clé ramassée entre dans l'inventaire",
             "kind": "functional", "domain": "inventaire", "verification": "test de l'inventaire"},
        ],
    }, "Un petit jeu interactif", "tkt_jeu")


def _task(tid, capability, status, criteria, artifacts=None):
    return SimpleNamespace(id=tid, capability=capability, status=TaskStatus(status),
                           criterion_ids=list(criteria), artifact_ids=list(artifacts or []))


def _criterion(cid="crit_01", bp="crit_scene", domain="scene", required=True):
    return {"id": cid, "text": "Critère prouvable", "required": required, "type": "functional",
            "blueprint_criterion_id": bp, "domain": domain}


def _art(aid="art_1", task_id="tsk_1", exists=True, state="validated", name="result/scene.json"):
    return {"id": aid, "task_id": task_id, "exists": exists, "control_state": state,
            "name": name, "version": 1}


# ---------------------------------------------------------------- domain vocabulary


def test_blueprint_criteria_carry_a_typed_requirement_domain():
    bp = _blueprint()
    by_id = {c["criterion_id"]: c for c in bp["criteria"]}
    assert by_id["crit_scene"]["domain"] == "scene"
    assert by_id["crit_inv"]["domain"] == "inventory"
    # An unknown but explicit domain is preserved, not flattened silently.
    assert conformance.normalise_domain("Parcours du joueur") == "parcours_du_joueur"
    assert conformance.normalise_domain("") == "other"
    assert conformance.normalise_domain("", "quality") == "quality"


def test_blueprint_brief_shows_domain_and_asks_for_typed_requirements():
    brief = product.blueprint_brief(_blueprint())
    assert "domain=scene" in brief and "domain=inventory" in brief
    assert "scene, transition, movement, interaction, inventory" in brief


# ---------------------------------------------------------------- pure assessment rules


def test_linked_succeeded_task_with_a_real_inspected_proof_satisfies_the_criterion():
    result = conformance.assess(
        [_criterion()], [_task("tsk_1", "media.image", "succeeded", ["crit_scene"])], [_art()],
        general_ok=True, general_reason="archive validée", general_evidence=["art_delivery"],
    )
    row = result["criteria"][0]
    assert row["status"] == "satisfied"
    assert row["evidence_ids"] == ["art_1"] and row["proof_task_ids"] == ["tsk_1"]
    assert row["evidence_rule"] == "criterion" and row["domain"] == "scene"
    assert result["summary"]["satisfied"] == 1 and result["summary"]["required"] == 1
    assert result["summary"]["by_domain"] == [
        {"domain": "scene", "required": 1, "satisfied": 1, "unsatisfied": 0, "rate": 1.0}
    ]


def test_a_model_claim_without_a_linked_task_is_not_a_proof():
    # The ticket is done and the delivery gate is green, but no task proves this criterion.
    result = conformance.assess([_criterion()], [], [], general_ok=True, general_reason="livré")
    row = result["criteria"][0]
    assert row["status"] == "unsatisfied"
    assert "aucune tâche" in row["reason"] and row["evidence_ids"] == []
    assert result["summary"]["unproven"][0]["reason"] == row["reason"]


def test_a_failed_linked_test_refuses_the_claim_even_if_a_sibling_task_succeeded():
    tasks = [
        _task("tsk_1", "media.image", "succeeded", ["crit_scene"]),
        _task("tsk_test", "software.test", "failed", ["crit_scene"]),
    ]
    result = conformance.assess([_criterion()], tasks, [_art()], general_ok=True, general_reason="vert")
    row = result["criteria"][0]
    assert row["status"] == "unsatisfied"
    assert "tsk_test" in row["reason"] and "échec" in row["reason"]
    assert result["summary"]["satisfied"] == 0


def test_a_missing_proof_file_never_satisfies_the_criterion():
    result = conformance.assess(
        [_criterion()], [_task("tsk_1", "media.image", "succeeded", ["crit_scene"])],
        [_art(exists=False)], general_ok=True, general_reason="vert",
    )
    row = result["criteria"][0]
    assert row["status"] == "unsatisfied" and "introuvable" in row["reason"]
    assert row["evidence_ids"] == []


def test_an_uninspected_artefact_is_only_a_claim_not_a_proof():
    result = conformance.assess(
        [_criterion()], [_task("tsk_1", "media.image", "succeeded", ["crit_scene"])],
        [_art(state="uninspected")], general_ok=True, general_reason="vert",
    )
    row = result["criteria"][0]
    assert row["status"] == "unsatisfied" and "inspectée" in row["reason"]


def test_orchestration_tasks_alone_do_not_prove_a_content_criterion():
    result = conformance.assess(
        [_criterion()], [_task("tsk_pkg", "deliver.package", "succeeded", ["crit_scene"])], [],
        general_ok=True, general_reason="vert",
    )
    row = result["criteria"][0]
    assert row["status"] == "unsatisfied" and "orchestration" in row["reason"]


def test_the_global_gate_stays_necessary_even_with_a_valid_proof():
    result = conformance.assess(
        [_criterion()], [_task("tsk_1", "media.image", "succeeded", ["crit_scene"])], [_art()],
        general_ok=False, general_reason="le verdict de revue n'est pas accepté",
    )
    row = result["criteria"][0]
    assert row["status"] == "unsatisfied" and "revue" in row["reason"]


def test_historical_ticket_criteria_keep_the_global_rule():
    legacy = {"id": "crit_01", "text": "La demande est satisfaite", "required": True, "type": "acceptance"}
    ok = conformance.assess([legacy], [], [], general_ok=True, general_reason="livré")["criteria"][0]
    ko = conformance.assess([legacy], [], [], general_ok=False, general_reason="pas livré")["criteria"][0]
    assert ok["status"] == "satisfied" and ok["evidence_rule"] == "global"
    assert ko["status"] == "unsatisfied"
    assert "status" not in legacy  # the input criterion is not mutated


# ---------------------------------------------------------------- integration with the ledger


def test_progress_ledger_is_typed_and_each_blueprint_criterion_needs_its_own_proof(tmp_path, monkeypatch):
    app = build(load(tmp_path / "home"))
    try:
        t = app.engine.create_ticket("Un petit jeu interactif")
        bp = _blueprint()
        app.artifacts.put_json(product.BLUEPRINT_NAME, bp, ticket_id=t.id)
        ledger, _ = meta.ensure_ledger(_host(app), t.id)
        by_bp = {c.get("blueprint_criterion_id"): c for c in ledger["success_criteria"]}
        assert by_bp["crit_scene"]["domain"] == "scene"
        assert by_bp["crit_inv"]["domain"] == "inventory"

        t.status = TicketStatus.DONE
        app.store.put(t)
        app.artifacts.put_bytes("delivery.zip", b"PK-test", ticket_id=t.id,
                                metadata={"control_state": "validated"})
        # One real proof for crit_scene only.
        scene_task = Task(ticket_id=t.id, title="Scène d'accueil", capability="media.image",
                          criterion_ids=["crit_scene"], status=TaskStatus.SUCCEEDED)
        app.store.put(scene_task)
        art = app.artifacts.put_bytes("result/scene.json", b'{"scene": "phare"}', ticket_id=t.id,
                                      task_id=scene_task.id, metadata={"control_state": "validated"})
        scene_task.artifact_ids = [art.id]
        app.store.put(scene_task)

        monkeypatch.setattr(review, "view", lambda store, tid: {
            "verdicts": [{"round": 1, "status": "succeeded", "decision": "accepted", "upheld": []}],
            "opinions": [],
        })
        progress = meta.reconcile_ticket(_host(app), t.id)["progress"]
        rows = {c.get("blueprint_criterion_id"): c for c in progress["criteria"]}

        assert rows["crit_scene"]["status"] == "satisfied" and rows["crit_scene"]["evidence_ids"] == [art.id]
        assert rows["crit_inv"]["status"] == "unsatisfied"
        assert "aucune tâche" in rows["crit_inv"]["reason"]
        assert progress["criteria_all_satisfied"] is False
        assert progress["conformance"]["required"] == 2
        assert progress["conformance"]["satisfied"] == 1
        domains = {d["domain"]: d for d in progress["conformance"]["by_domain"]}
        assert domains["scene"]["satisfied"] == 1 and domains["inventory"]["satisfied"] == 0
        assert len(progress["conformance"]["unproven"]) == 1

        report = PM.collect(app.store)
        grouped = {r["domain"]: r for r in report["requirements_by_domain"]}
        assert grouped["scene"]["satisfied"] == 1
        assert grouped["inventory"]["total"] == 1 and grouped["inventory"]["satisfied"] == 0
        row = next(r for r in report["tickets"] if r["ticket_id"] == t.id)
        assert row["verified_done"] is False
    finally:
        app.close()


def test_cli_conformance_prints_the_per_domain_report(tmp_path, monkeypatch, capsys):
    import json

    from usine.cli import main

    home = tmp_path / "home"
    app = build(load(home))
    try:
        t = app.engine.create_ticket("Un petit jeu interactif")
        app.artifacts.put_json(product.BLUEPRINT_NAME, _blueprint(), ticket_id=t.id)
        ledger, _ = meta.ensure_ledger(_host(app), t.id)
        t.status = TicketStatus.DONE
        app.store.put(t)
        app.artifacts.put_bytes("delivery.zip", b"PK-test", ticket_id=t.id,
                                metadata={"control_state": "validated"})
        scene_task = Task(ticket_id=t.id, title="Scene", capability="media.image",
                          criterion_ids=["crit_scene"], status=TaskStatus.SUCCEEDED)
        app.store.put(scene_task)
        app.artifacts.put_bytes("result/scene.json", b"{}", ticket_id=t.id, task_id=scene_task.id,
                                metadata={"control_state": "validated"})
        monkeypatch.setattr(review, "view", lambda store, tid: {
            "verdicts": [{"round": 1, "status": "succeeded", "decision": "accepted", "upheld": []}],
            "opinions": [],
        })
        meta.reconcile_ticket(_host(app), t.id)
    finally:
        app.close()

    main(["--home", str(home), "conformance", t.id, "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["required"] == 2 and data["satisfied"] == 1
    assert {d["domain"] for d in data["by_domain"]} == {"scene", "inventory"}
    assert data["unproven"][0]["blueprint_criterion_id"] == "crit_inv"

    main(["--home", str(home), "conformance", t.id])
    text = capsys.readouterr().out
    assert "1 / 2" in text and "inventory" in text and "Critères non prouvés" in text
