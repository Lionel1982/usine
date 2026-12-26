"""Le planner conçoit le produit avant le graphe : entités, ressources, manifeste et écarts."""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from usine import product
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Task

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZK0sAAAAASUVORK5CYII="
)


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def raw_blueprint():
    return {
        "intent": "Créer un petit jeu d'exploration nocturne",
        "description": "Un jeu pixel art avec un veilleur, une balise et un HUD.",
        "domain": "game",
        "functional_scope": ["explorer", "réactiver une balise"],
        "composition": ["une scène", "un HUD"],
        "user_scenarios": ["le joueur explore puis réactive la balise"],
        "success_criteria": ["la balise réagit et le HUD affiche la progression"],
        "criteria": [
            {"criterion_id": "crit_balise", "text": "La balise change d'état quand le joueur interagit avec elle", "kind": "functional", "required": True, "verification": "preuve navigateur et capture avant/après"},
            {"criterion_id": "crit_hud", "text": "Le HUD reflète la progression de la réactivation", "kind": "functional", "required": True, "verification": "lecture du DOM et capture"},
        ],
        "art_direction": {"style": "pixel art", "palette": ["bleu nuit", "or"], "references": [], "rules": []},
        "entities": [
            {"entity_id": "ent_veilleur", "category": "character", "name": "Le veilleur", "description": "Personnage jouable", "role": "héros"},
            {"entity_id": "ent_balise", "category": "object", "name": "La balise", "description": "Installation à réactiver", "role": "objectif"},
            {"entity_id": "ent_hud", "category": "interface", "name": "HUD", "description": "Progression lisible", "role": "affichage"},
        ],
        "assets": [
            {"asset_id": "asset_veilleur_idle", "entity_id": "ent_veilleur", "name": "Veilleur — repos", "type": "sprite", "description": "Une image du même veilleur immobile", "target_path": "assets/veilleur_idle.png", "usage": ["écran de jeu"]},
            {"asset_id": "asset_veilleur_marche", "entity_id": "ent_veilleur", "name": "Veilleur — marche", "type": "sprite_sheet", "description": "Animation de marche du même personnage", "target_path": "assets/veilleur_marche.png", "usage": ["déplacement"], "multiple_in_file": True, "expected_elements": ["marche 1", "marche 2"]},
            {"asset_id": "asset_balise", "entity_id": "ent_balise", "name": "Balise éteinte puis allumée", "type": "sprite", "description": "Deux états visuels de la balise", "target_path": "assets/balise.png", "usage": ["objectif"], "multiple_in_file": True, "expected_elements": ["éteinte", "allumée"]},
            {"asset_id": "asset_hud", "entity_id": "ent_hud", "name": "HUD de progression", "type": "ui", "description": "Compteur et titre", "target_path": "assets/hud.png", "usage": ["interface"], "format": "png"},
        ],
    }


def test_one_logical_character_keeps_its_two_representations_under_one_entity():
    bp = product.normalise_blueprint(raw_blueprint(), "un jeu", "tkt_demo")
    player = next(e for e in bp["entities"] if e["entity_id"] == "ent_veilleur")
    assert [a["asset_id"] for a in bp["assets"] if a["entity_id"] == player["entity_id"]] == ["asset_veilleur_idle", "asset_veilleur_marche"]
    assert set(player["asset_ids"]) == {"asset_veilleur_idle", "asset_veilleur_marche"}
    assert len([e for e in bp["entities"] if e["category"] == "character"]) == 1
    manifest = product.manifest_from_blueprint(bp)
    assert len(manifest["assets"]) == 4
    assert all(a["status"] == "planned" and a["file"] is None for a in manifest["assets"])


def test_bind_tasks_uses_explicit_asset_ids_and_exposes_missing_assets():
    bp = product.normalise_blueprint(raw_blueprint(), "un jeu", "tkt_demo")
    tasks = [
        {"id": "t1", "title": "Dessiner le veilleur", "capability": "media.image", "params": {"prompt": "veilleur pixel art", "asset_ids": ["asset_veilleur_idle", "asset_veilleur_marche"]}},
        {"id": "t2", "title": "Code du jeu", "capability": "software.generate", "params": {"project": "app"}},
    ]
    coverage = product.bind_tasks(tasks, bp)
    assert tasks[0]["params"]["asset_ids"] == ["asset_veilleur_idle", "asset_veilleur_marche"]
    assert set(tasks[1]["params"]["uses_assets"]) == {"asset_veilleur_idle", "asset_veilleur_marche", "asset_balise", "asset_hud"}
    assert coverage["gaps"] == ["asset_balise", "asset_hud"]


def test_planner_persists_blueprint_and_manifest_before_returning_its_graph(u, monkeypatch):
    ticket = u.engine.create_ticket("Un petit jeu")
    task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
    answer = {
        "title": "Le veilleur", "spec": "Un jeu avec une balise et un HUD", "acceptance": ["jouable"], "unknowns": [],
        "recipe": "",
        "blueprint": raw_blueprint(),
        "subgoals": [
            {"subgoal_id": "sg_assets", "title": "Rendre les acteurs et la progression lisibles", "objective": "Produire les tokens visuels nécessaires", "justification": "Sans ces ressources le jeu ne peut pas montrer le veilleur, la balise et le HUD", "criterion_ids": ["crit_balise", "crit_hud"], "success_criteria": ["les trois ressources sont inspectées"], "evidence": ["images finales inspectées"]},
            {"subgoal_id": "sg_game", "title": "Assembler une boucle de jeu vérifiable", "objective": "Intégrer les ressources dans une scène jouable", "justification": "Les images seules ne livrent pas l'expérience demandée", "criterion_ids": ["crit_balise", "crit_hud"], "success_criteria": ["le joueur peut réactiver la balise et voir la progression"], "evidence": ["vérification navigateur"]},
        ],
        "tasks": [
            {"key": "art", "title": "Veilleur immobile et en marche", "capability": "media.image", "params": {"prompt": "veilleur pixel art", "asset_ids": ["asset_veilleur_idle", "asset_veilleur_marche"]}, "subgoal_id": "sg_assets", "justification": "Produire les sprites du personnage jouable", "criterion_ids": ["crit_balise"], "success_criteria": ["les deux sprites sont visibles et cohérents"], "expected_outputs": ["assets/veilleur_idle.png", "assets/veilleur_marche.png"], "evidence": ["inspection visuelle"]},
            {"key": "balise", "title": "Balise éteinte puis allumée", "capability": "media.image", "params": {"prompt": "balise", "asset_ids": ["asset_balise"]}, "subgoal_id": "sg_assets", "justification": "Donner deux états visuels à l'objectif", "criterion_ids": ["crit_balise"], "success_criteria": ["deux états distincts sont produits"], "expected_outputs": ["assets/balise.png"], "evidence": ["inspection visuelle"]},
            {"key": "hud", "title": "HUD de progression", "capability": "media.image", "params": {"prompt": "HUD", "asset_ids": ["asset_hud"]}, "subgoal_id": "sg_assets", "justification": "Afficher la progression lisiblement", "criterion_ids": ["crit_hud"], "success_criteria": ["le HUD est lisible et lié à la progression"], "expected_outputs": ["assets/hud.png"], "evidence": ["inspection visuelle"]},
            {"key": "game", "title": "Écrire le jeu", "capability": "software.generate", "depends_on": ["art", "balise", "hud"], "inputs": {"personnage": {"from": "art"}, "balise": {"from": "balise"}, "hud": {"from": "hud"}}, "params": {"project": "app"}, "subgoal_id": "sg_game", "justification": "Intégrer les ressources dans une boucle jouable", "criterion_ids": ["crit_balise", "crit_hud"], "success_criteria": ["la balise réagit et le HUD se met à jour"], "expected_outputs": ["jeu lançable"], "evidence": ["vérification navigateur"]},
        ],
    }
    prompts: list[str] = []

    def fake(ctx, role, prompt, schema, system="", **kw):
        prompts.append(prompt)
        return answer

    monkeypatch.setattr(planner, "ask_json", fake)
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    saved = []
    ctx = SimpleNamespace(
        inputs={"request": "Crée un petit jeu avec un veilleur, une balise et un HUD.", "project_id": None, "attachments": []},
        params={"replan": "test"}, settings=u.settings, task=task,
        catalogue={"media.image": {}, "software.generate": {}, "software.test": {}, "deliver.package": {}},
        artifacts=SimpleNamespace(store=u.store),
        save_json=lambda name, obj, **kw: saved.append((name, obj)) or u.artifacts.put_json(name, obj, ticket_id=ticket.id, **kw),
    )
    res = planner.plan(ctx)
    assert "PRODUCT-FIRST DESIGN" in prompts[0] and "blueprint" in prompts[0]
    assert res.outputs["blueprint_id"] == "bp_" + ticket.id
    assert res.outputs["product_entities"] == 3 and res.outputs["asset_requirements"] == 4
    assert res.outputs["coverage_gaps"] == []
    assert [n for n, _ in saved] == [
        "planning/staffing.json", product.BLUEPRINT_NAME, product.MANIFEST_NAME, product.AUDIT_NAME,
        "planning/decomposition.json", "planning/quality.json",
    ]
    saved_bp = product.load_json(u.store, u.artifacts, ticket.id, product.BLUEPRINT_NAME)
    saved_manifest = product.load_json(u.store, u.artifacts, ticket.id, product.MANIFEST_NAME)
    assert saved_bp["entities"][0]["entity_id"] == "ent_veilleur"
    assert saved_manifest["coverage"]["producers"]["asset_balise"]
    art = next(t for t in res.new_tasks if t["capability"] == "media.image")
    code = next(t for t in res.new_tasks if t["capability"] == "software.generate")
    assert {"asset_veilleur_idle", "asset_veilleur_marche"} <= set(art["params"]["asset_ids"])
    assert set(code["params"]["uses_assets"]) == {"asset_veilleur_idle", "asset_veilleur_marche", "asset_balise", "asset_hud"}
    assert u.artifacts.latest(ticket.id, product.MANIFEST_NAME) is not None


def test_reconcile_reads_real_image_dimensions_and_audit_reports_missing_and_unlinked(u):
    ticket = u.engine.create_ticket("Audit")
    bp = product.normalise_blueprint(raw_blueprint(), "un jeu", ticket.id)
    manifest = product.manifest_from_blueprint(bp)
    image = u.artifacts.put_bytes(
        "assets/veilleur_idle.png", PNG_1X1, ticket_id=ticket.id, mime="image/png",
        metadata={"asset_ids": ["asset_veilleur_idle"], "provider": "test"},
    )
    stray = u.artifacts.put_bytes("result/inattendue.png", PNG_1X1, ticket_id=ticket.id, mime="image/png")
    manifest = product.reconcile(manifest, bp, u.store, u.artifacts, ticket.id)
    idle = next(a for a in manifest["assets"] if a["asset_id"] == "asset_veilleur_idle")
    assert idle["artifact_id"] == image.id and idle["file"] == "assets/veilleur_idle.png"
    assert idle["dimensions"] == {"width": 1, "height": 1} and idle["format"] == "PNG"
    assert idle["inspection"]["findings"] == [] and idle["inspection"]["state"] == "pending"  # aucune lecture sémantique inventée
    assert manifest["unlinked_artifacts"] == [stray.id]
    # Une planche multi-éléments déclarée imagée par un inspecteur ne doit pas passer pour un sprite isolé.
    # L'inspecteur a réellement observé une planche multi-éléments là où un sprite isolé était attendu.
    product.append_visual_inspection(idle, {"method": "inspection réelle", "findings": ["planche composite de deux éléments"], "uncertainties": []})
    report = product.audit_manifest(bp, manifest, manifest["unlinked_artifacts"])
    codes = {i["code"] for i in report["issues"]}
    assert {"required_asset_missing", "asset_not_isolated", "produced_file_without_asset"} <= codes
    assert report["summary"]["produced"] >= 1


def test_code_task_gets_manifest_with_real_file_path_and_target_path(u):
    ticket = u.engine.create_ticket("Intégration")
    bp = product.normalise_blueprint(raw_blueprint(), "un jeu", ticket.id)
    manifest = product.manifest_from_blueprint(bp)
    image = u.artifacts.put_bytes(
        "assets/veilleur_idle.png", PNG_1X1, ticket_id=ticket.id, mime="image/png",
        metadata={"asset_ids": ["asset_veilleur_idle"]},
    )
    manifest = product.reconcile(manifest, bp, u.store, u.artifacts, ticket.id)
    manifest["assets"][0]["target_path"] = "app/assets/veilleur_idle.png"
    u.artifacts.put_json(product.MANIFEST_NAME, manifest, ticket_id=ticket.id)
    ctx = SimpleNamespace(task=SimpleNamespace(ticket_id=ticket.id), artifacts=u.artifacts)
    text = product.asset_brief_for_code(ctx)
    assert "app/assets/veilleur_idle.png" in text
    assert str(u.artifacts.path(image)).replace("\\", "/") in text.replace("\\", "/")


def test_product_audit_builtin_reconciles_produced_file_and_persists_report(u):
    ticket = u.engine.create_ticket("Audit builtin")
    bp = product.normalise_blueprint(raw_blueprint(), "un jeu", ticket.id)
    manifest = product.manifest_from_blueprint(bp)
    image = u.artifacts.put_bytes(
        "assets/veilleur_idle.png", PNG_1X1, ticket_id=ticket.id, mime="image/png",
        metadata={"asset_ids": ["asset_veilleur_idle"], "provider": "test"},
    )
    u.artifacts.put_json(product.BLUEPRINT_NAME, bp, ticket_id=ticket.id)
    u.artifacts.put_json(product.MANIFEST_NAME, manifest, ticket_id=ticket.id)
    ctx = SimpleNamespace(
        task=SimpleNamespace(ticket_id=ticket.id), artifacts=u.artifacts,
        save_json=lambda name, obj, **kw: u.artifacts.put_json(name, obj, ticket_id=ticket.id, **kw),
    )
    result = product.inspect_task(ctx)
    assert result.outputs["manifest_id"] == manifest["manifest_id"]
    assert result.outputs["coverage"]["produced"] == 1
    assert result.outputs["gaps"] and "asset_veilleur_idle" not in result.outputs["gaps"]
    assert u.artifacts.latest(ticket.id, product.AUDIT_NAME) is not None
    saved = product.load_json(u.store, u.artifacts, ticket.id, product.MANIFEST_NAME)
    idle = next(a for a in saved["assets"] if a["asset_id"] == "asset_veilleur_idle")
    assert idle["artifact_id"] == image.id and idle["dimensions"] == {"width": 1, "height": 1}
