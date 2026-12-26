"""Boucle méta-planner : ledger original, progrès factuel, sous-objectifs, budgets et livraison."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from usine import improvements, meta, product, review
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus
from usine.web import Api


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def host_for(u):
    return SimpleNamespace(engine=u.engine, artifacts=u.artifacts, settings=u.settings, registry=u.registry, home=u.settings.home)


def waiting_ticket(u, goal="Objectif original à préserver", acceptance=("Le produit est livré et vérifié",)):
    t = u.engine.create_ticket("Le produit", goal=goal, acceptance=list(acceptance))
    u.engine.activate(t.id)
    return u.store.require(Ticket, t.id)


def with_missing_asset(u, ticket, asset_id="asset_balise"):
    raw = {
        "description": "Un petit produit avec une balise isolée",
        "entities": [{"entity_id": "ent_balise", "category": "object", "name": "La balise", "description": "Une installation", "role": "objectif"}],
        "assets": [{"asset_id": asset_id, "entity_id": "ent_balise", "name": "Balise isolée", "type": "sprite", "description": "Une seule balise isolée", "target_path": "assets/balise.png"}],
        "art_direction": {"style": "pixel art", "palette": ["bleu", "or"], "references": [], "rules": []},
    }
    bp = product.normalise_blueprint(raw, ticket.goal, ticket.id, title=ticket.title, tasks=[])
    u.artifacts.put_json(product.BLUEPRINT_NAME, bp, ticket_id=ticket.id)
    u.artifacts.put_json(product.MANIFEST_NAME, product.manifest_from_blueprint(bp), ticket_id=ticket.id)
    return bp


def goal_events(u, tid):
    return [e for e in u.store.events(ticket_id=tid) if e.type.startswith(("goal.", "branch.", "improvement.", "delivery.version."))]


def test_goal_ledger_keeps_the_original_goal_even_if_ticket_goal_changes(u):
    t = waiting_ticket(u, "Objectif initial mot pour mot", ("Critère A",))
    ledger, ev = meta.ensure_ledger(host_for(u), t.id)
    assert ledger["original_goal"] == "Objectif initial mot pour mot"
    assert ledger["original_goal_sha256"] and ledger["success_criteria"][0]["text"] == "Critère A"
    assert ev.type == "goal.created"
    u.engine.revise_ticket(t.id, goal="Interprétation différente du Planner")
    again, created = meta.ensure_ledger(host_for(u), t.id)
    assert created is None and again["original_goal"] == "Objectif initial mot pour mot"
    assert again["goal_drift"]["ticket_goal_now"] == "Interprétation différente du Planner"
    assert len([e for e in goal_events(u, t.id) if e.type == "goal.created"]) == 1


def test_progress_uses_files_and_control_states_not_declared_task_success(u):
    t = waiting_ticket(u, acceptance=("Un fichier vérifié",))
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    task = Task(ticket_id=t.id, title="Déclarée finie", capability="media.image", status=TaskStatus.SUCCEEDED)
    u.store.put(task)
    p = meta.observe(host_for(u), t.id, ledger)
    assert task.id in p["tasks"]["done_ids"]
    assert p["artifacts"]["produced"] == 0 and p["artifacts"]["validated"] == 0
    assert p["criteria"][0]["status"] == "unsatisfied"
    art = u.artifacts.put_bytes("result/preuve.txt", b"preuve", ticket_id=t.id, metadata={"control_state": "validated"})
    p = meta.observe(host_for(u), t.id, ledger)
    assert p["artifacts"]["produced"] == 1 and p["artifacts"]["validated"] == 1
    assert p["criteria"][0]["status"] == "unsatisfied"  # pas de livraison validée pour autant
    assert art.id in [x["id"] for x in p["artifacts"]["items"]]


def test_evidence_gap_creates_a_justified_proposal_not_a_task(u):
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    out = meta.evaluate(host_for(u), t.id)
    assert out["decision"] == "proposed"
    p = out["new_proposal"]
    ledger = meta.load_goal(u.store, t.id)
    assert p["gap_key"] == "asset_missing:asset_balise" and p["status"] == "proposed"
    assert p["justification"] and p["expected_value"] and p["expected_evidence"] and p["success_condition"]
    assert p["required"] is True and p["criticality"] == "bloquante"
    assert p["task"]["capability"] == "media.image" and p["task"]["params"]["asset_ids"] == ["asset_balise"]
    assert "UNE SEULE occurrence isolée" in p["task"]["params"]["prompt"]
    # No production task and no modification of the candidate before the Judge arbitrates.
    assert u.store.find(Task, ticket_id=t.id) == [] and ledger["subgoals"] == []
    kinds = [e.type for e in goal_events(u, t.id)]
    assert {"goal.created", "goal.evaluated", "improvement.proposed"} <= set(kinds)
    assert "goal.spawned" not in kinds and "branch.created" not in kinds
    assert improvements.load(u.store, t.id)[0]["id"] == p["id"]


def test_active_proposal_is_not_duplicated_by_the_next_evaluation(u):
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    first = meta.evaluate(host, t.id)
    second = meta.evaluate(host, t.id)
    ledger = meta.load_goal(u.store, t.id)
    same_gap = [p for p in improvements.load(u.store, t.id) if p["gap_key"] == "asset_missing:asset_balise"]
    assert len(same_gap) == 1
    assert ledger["subgoals"] == [] and u.store.find(Task, ticket_id=t.id) == []
    assert first["new_proposal"]["id"] == same_gap[0]["id"]
    assert second["new_tasks"] == []
    assert second["new_proposal"] is None or second["new_proposal"]["gap_key"] != "asset_missing:asset_balise"


def test_budget_stop_produces_an_explicit_state_and_no_infinite_tasks(u):
    u.settings.meta.max_subgoals = 1
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    meta.evaluate(host, t.id)
    meta.evaluate(host, t.id)
    ledger = meta.load_goal(u.store, t.id)
    assert ledger["status"] in ("blocked", "partial")
    assert "budget" in ledger["blocked_reason"].lower() or "nombre maximal" in ledger["blocked_reason"]
    blocked = [e for e in goal_events(u, t.id) if e.type == "goal.blocked"]
    assert blocked and blocked[-1].data["justification"] == ledger["blocked_reason"]
    assert blocked[-1].data["budget_remaining"]["subgoals"] == 0
    assert len(improvements.load(u.store, t.id)) == 1
    assert not [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "media.image"]


def test_repetition_limit_stops_a_loop_that_never_reduces_the_gap(u):
    u.settings.meta.repetition_limit = 2
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    for _ in range(8):
        for p in improvements.pending(u.store, t.id):
            improvements.arbitrate(u.store, t.id, [{"id": p["id"], "accepted": False, "reason": "hors sujet"}])
        meta.evaluate(host, t.id)
    ledger = meta.load_goal(u.store, t.id)
    proposals = [p for p in improvements.load(u.store, t.id) if p["gap_key"] == "asset_missing:asset_balise"]
    assert proposals and len(proposals) <= 2
    assert ledger["status"] in ("blocked", "partial")
    assert any(e.type == "goal.blocked" for e in goal_events(u, t.id))


def test_delivery_triggers_without_optional_work_and_completes_the_goal(u):
    t = waiting_ticket(u, acceptance=("Le fichier est vérifié",))
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    u.store.put(t.model_copy(update={"status": TicketStatus.DONE}))
    u.artifacts.put_bytes("delivery.zip", b"PK-test", ticket_id=t.id, mime="application/zip", metadata={"control_state": "validated"})
    # Une amélioration facultative d'un avis ne crée pas de travail ni de blocage.
    review_task = Task(ticket_id=t.id, title="Relecture", capability="review.expert", status=TaskStatus.SUCCEEDED,
                       outputs={"items": [{"kind": "improve", "text": "Ajouter une animation plus fluide"}], "summary": "facultatif"}, params={"round": 1})
    u.store.put(review_task)
    out = meta.evaluate(host_for(u), t.id)
    ledger = meta.load_goal(u.store, t.id)
    assert ledger["status"] == "delivered" and ledger["delivery"]["delivered"] is True
    assert ledger["delivery"]["artifact_id"]
    assert out["new_subgoal"] is None and out["new_tasks"] == []
    kinds = [e.type for e in goal_events(u, t.id)]
    assert "goal.delivery_ready" in kinds and "goal.completed" in kinds
    assert ledger["budget_usage"]["subgoals"] == 0


def test_goal_ledger_and_events_survive_a_restart(tmp_path):
    home = tmp_path / "persisted"
    u1 = build(load(home))
    t = u1.engine.create_ticket("Persistance", goal="Objectif conservé", acceptance=["Critère"])
    u1.engine.activate(t.id)
    u1.store.put(u1.store.require(Ticket, t.id).model_copy(update={"acceptance": ["Critère"]}))
    ledger, _ = meta.ensure_ledger(host_for(u1), t.id)
    u1.close()
    u2 = build(load(home))
    try:
        again = meta.load_goal(u2.store, t.id)
        assert again["original_goal"] == "Objectif conservé" and again["goal_id"] == ledger["goal_id"]
        assert any(e.type == "goal.created" for e in u2.store.events(ticket_id=t.id))
    finally:
        u2.close()


def test_research_capability_keeps_evidence_and_explicit_limits(u):
    t = waiting_ticket(u)
    saved = []
    ctx = SimpleNamespace(
        task=SimpleNamespace(ticket_id=t.id, title="Recherche"),
        params={"question": "Quelles capacités images existent ?", "operations": ["skills_inventory", "mcp_inventory"], "keywords": ["image"], "gap_key": "asset_missing:asset_x"},
        catalogue={"media.image": "Produce images", "mcp.demo.list": "List demo tools", "software.change": "Change code"},
        artifacts=u.artifacts,
        save_json=lambda name, obj, **kw: saved.append((name, obj)) or u.artifacts.put_json(name, obj, ticket_id=t.id),
    )
    result = meta.research_task(ctx)
    assert result.outputs["useful"] is True and result.outputs["verified"] is False
    assert "media.image" in result.outputs["candidates"]
    assert result.outputs["evidence_artifact"] and saved and saved[0][0].startswith("research/")
    assert "sources" in result.outputs and result.outputs["sources"]
    assert any("sans installation" not in x.lower() for x in result.outputs["uncertainties"]) is False or result.outputs["uncertainties"] == []


def test_after_wave_ignores_ordinary_tickets_and_evaluates_product_tickets_with_new_evidence(u):
    plain = waiting_ticket(u, goal="ordinaire")
    u.engine.bus.emit("run.succeeded", "faux run", ticket_id=plain.id)
    assert meta.after_wave(host_for(u)) == []
    plain_ledger = meta.load_goal(u.store, plain.id)
    assert plain_ledger and plain_ledger["original_goal"] == "ordinaire"
    assert plain_ledger["evaluation_count"] == 0 and plain_ledger["subgoals"] == []
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    u.engine.bus.emit("run.succeeded", "vraie vague", ticket_id=t.id)
    results = meta.after_wave(host_for(u))
    assert any(x["ledger"]["ticket_id"] == t.id for x in results)
    assert meta.load_goal(u.store, t.id)["evaluation_count"] >= 1


def test_ticket_api_exposes_goal_and_progress_ledgers(u):
    t = waiting_ticket(u)
    meta.ensure_ledger(host_for(u), t.id)
    data = Api(u).ticket(t.id)
    assert data["goals"]["ledger"]["original_goal"] == "Objectif original à préserver"
    assert Api(u).goals(t.id)["ledger"]["ticket_id"] == t.id


def test_orchestrator_tick_calls_the_meta_loop_between_waves(u, monkeypatch):
    calls = []
    monkeypatch.setattr(meta, "after_wave", lambda host: calls.append(host) or [])
    u.orchestrator.tick()
    assert len(calls) == 1 and calls[0] is u.orchestrator


def _glb_with_triangles(triangles: int) -> bytes:
    """A minimal glTF binary whose only mesh has exactly `triangles` triangles (readable by modeler.glb_facts)."""
    import json as _json
    import struct as _struct

    indices = list(range(triangles * 3))
    positions = [float(i % 11) for i in range(triangles * 3 * 3)]
    pos_bytes = _struct.pack(f"<{len(positions)}f", *positions)
    idx_bytes = _struct.pack(f"<{len(indices)}I", *indices)
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(pos_bytes) + len(idx_bytes)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_bytes)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": triangles * 3, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5125, "count": triangles * 3, "type": "SCALAR"},
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
    }
    body = _json.dumps(doc).encode()
    body += b" " * (-len(body) % 4)
    binary = pos_bytes + idx_bytes
    chunks = _struct.pack("<I", len(body)) + b"JSON" + body + _struct.pack("<I", len(binary)) + b"BIN\0" + binary
    return b"glTF" + _struct.pack("<II", 2, 12 + len(chunks)) + chunks


def test_criterion_verdict_only_claims_file_facts():
    assert meta._criterion_verdict({"text": "Le nombre de triangles est <= 5000."}, {"triangles": 30}, "m.glb", set()) == (
        "satisfied", "le maillage compte 30 triangles (au plus 5000)",
    )
    assert meta._criterion_verdict({"text": "Le nombre de triangles est <= 5000."}, {}, None, set()) == (
        "unsatisfied", "aucun maillage .glb lisible pour compter les triangles",
    )
    # BANC-CONF-001: file format and rigging are checked against the produced files
    assert meta._criterion_verdict({"text": "Le livrable est une page HTML autonome."}, {}, None, {".html"})[0] == "satisfied"
    assert meta._criterion_verdict({"text": "Le livrable est une page HTML autonome."}, {}, None, {".mp4"})[0] == "unsatisfied"
    assert meta._criterion_verdict({"text": "Le modèle est riggé (squelette présent)."}, {"rigged": True}, "m.glb", set())[0] == "satisfied"
    assert meta._criterion_verdict({"text": "Le modèle est riggé (squelette présent)."}, {"rigged": False}, "m.glb", set())[0] == "unsatisfied"
    # a style-only or compound criterion is never reduced to a single file fact
    assert meta._criterion_verdict({"text": "Le modèle possède un style low-poly."}, {"triangles": 30}, "m.glb", set()) is None
    assert meta._criterion_verdict({"text": "Le modèle respecte la contrainte de 5000 triangles et le style demandé."}, {"triangles": 30}, "m.glb", set()) is None
    assert meta._criterion_verdict({"text": "Le robot est riggé animé (clip marche)."}, {"rigged": False}, "m.glb", set()) is None


def test_triangle_and_glb_criteria_are_evaluated_from_the_file(u):
    t = waiting_ticket(u, acceptance=("Le nombre de triangles est inférieur ou égal à 5000.", "Le fichier est livré au format .glb."))
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    u.artifacts.put_bytes("result/model.glb", _glb_with_triangles(30), ticket_id=t.id, filename="model.glb")
    p = meta.observe(host_for(u), t.id, ledger)
    by_text = {c["text"]: c for c in p["criteria"]}
    tri = by_text["Le nombre de triangles est inférieur ou égal à 5000."]
    assert tri["status"] == "satisfied" and "30 triangles" in tri["reason"] and "au plus 5000" in tri["reason"]
    fmt = by_text["Le fichier est livré au format .glb."]
    assert fmt["status"] == "satisfied" and "glb" in fmt["reason"]


def test_triangle_criterion_over_the_limit_is_refused_with_the_real_count(u):
    t = waiting_ticket(u, acceptance=("Le nombre de triangles est inférieur ou égal à 5000.",))
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    u.artifacts.put_bytes("result/model.glb", _glb_with_triangles(9999), ticket_id=t.id, filename="model.glb")
    p = meta.observe(host_for(u), t.id, ledger)
    c = p["criteria"][0]
    assert c["status"] == "unsatisfied" and "9999 triangles" in c["reason"] and "au plus 5000" in c["reason"]


def test_triangle_and_glb_criteria_without_a_glb_report_the_missing_file(u):
    t = waiting_ticket(u, acceptance=("Le nombre de triangles est inférieur ou égal à 5000.", "Le fichier est livré au format .glb."))
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    p = meta.observe(host_for(u), t.id, ledger)
    by_text = {c["text"]: c for c in p["criteria"]}
    assert "aucun maillage" in by_text["Le nombre de triangles est inférieur ou égal à 5000."]["reason"]
    assert "glb" in by_text["Le fichier est livré au format .glb."]["reason"]


def test_a_compound_triangle_style_criterion_keeps_the_general_verdict(u):
    t = waiting_ticket(u, acceptance=("Le modèle respecte la contrainte de 5000 triangles et le style demandé.",))
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    u.artifacts.put_bytes("result/model.glb", _glb_with_triangles(30), ticket_id=t.id, filename="model.glb")
    p = meta.observe(host_for(u), t.id, ledger)
    c = p["criteria"][0]
    assert c["status"] == "unsatisfied" and "pas terminé" in c["reason"] and "triangles" not in c["reason"]


def test_a_missing_video_asset_gets_a_video_prompt_not_the_isolated_sprite_text(u):
    """Combat Épique: Final Combat Video was proposed with « UNE SEULE occurrence isolée… fond uni » and format=portrait."""
    t = waiting_ticket(u)
    gap = {
        "code": "asset_missing", "key": "asset_missing:asset_final_video", "title": "Produire la ressource manquante",
        "asset_id": "asset_final_video",
        "data": {"asset": {
            "asset_id": "asset_final_video", "entity_id": "ent_hero", "name": "Final Combat Video", "type": "video",
            "format": "mp4", "description": "Vidéo finale du combat épique.", "target_path": "output/combat_video.mp4",
            "usages": ["final_deliverable"],
        }},
    }
    action = meta._asset_action(
        host_for(u), {"ticket_id": t.id, "blueprint_id": None}, gap, {}, {"media.video": "builtin.video-comfy"}, 1
    )
    task = action["task"]
    assert task.capability == "media.video" and task.title.startswith("Produire la vidéo")
    assert "Vidéo finale demandée" in task.params["prompt"]
    assert "UNE SEULE occurrence isolée" not in task.params["prompt"]
    assert "réutilisable comme sprite ou écran" not in task.params["prompt"]
    assert "format" not in task.params and "count" not in task.params


def test_a_failed_meta_delivery_is_not_respawned_without_a_new_accepted_review(u):
    from datetime import UTC, datetime, timedelta

    t = waiting_ticket(u)
    host = host_for(u)
    gap = {"key": "delivery:missing", "code": "delivery_missing", "title": "Livrer", "detail": "", "data": {}}
    progress = {"delivery": {"state": "missing"}}
    available = {"deliver.package": "builtin.packager"}
    first = meta._delivery_action(host, {"ticket_id": t.id}, gap, progress, available, 1)
    assert first and first["task"].capability == "deliver.package"
    past = datetime.now(UTC) - timedelta(minutes=5)
    u.store.put(Task(
        ticket_id=t.id, title="Livrer le résultat vérifié", capability="deliver.package", status=TaskStatus.FAILED,
        updated_at=past,
    ))
    assert meta._delivery_action(host, {"ticket_id": t.id}, gap, progress, available, 2) is None
    u.store.put(Task(
        ticket_id=t.id, title="Verdict", capability="review.verdict", status=TaskStatus.SUCCEEDED,
        outputs={"decision": "accepted"},
    ))
    assert meta._delivery_action(host, {"ticket_id": t.id}, gap, progress, available, 3) is not None


# --- budget temps : temps actif, pas de boucle goal.blocked, remise à zéro au retry humain ---------------------------


def _fake_run(u, t, seconds):
    from usine.contracts import Run, RunStatus
    task = u.store.find(Task, ticket_id=t.id)[0] if u.store.find(Task, ticket_id=t.id) else None
    u.store.put(Run(id=f"run_{t.id}_{seconds}", task_id=task.id if task else "x", ticket_id=t.id, component_id="c",
                    status=RunStatus.SUCCEEDED, metrics={"duration_s": float(seconds)}))


def test_elapsed_budget_counts_active_run_time_not_wall_clock(u):
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    meta.evaluate(host, t.id)
    ledger = meta.load_goal(u.store, t.id)
    ledger["created_at"] = "2020-01-01T00:00:00+00:00"  # created years ago, but nothing ran
    meta._save_goal(u.store, ledger)
    meta.evaluate(host, t.id)
    assert meta.load_goal(u.store, t.id)["budget_usage"]["elapsed_seconds"] == 0.0


def test_time_budget_stop_is_emitted_once_even_when_the_numbers_move(u):
    u.settings.meta.max_seconds = 100.0
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    u.settings.meta.repetition_limit = 50
    _fake_run(u, t, 500)
    meta.evaluate(host, t.id)
    _fake_run(u, t, 700)
    meta.evaluate(host, t.id)
    meta.evaluate(host, t.id)
    blocked = [e for e in goal_events(u, t.id) if e.type == "goal.blocked"]
    assert len(blocked) == 1
    assert meta.load_goal(u.store, t.id)["blocked_kind"] == "budget_time"


def test_after_wave_skips_a_ticket_stopped_on_its_budget(u):
    u.settings.meta.max_seconds = 100.0
    u.settings.meta.repetition_limit = 50
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    _fake_run(u, t, 500)
    meta.evaluate(host, t.id)
    n = len([e for e in u.store.events(ticket_id=t.id) if e.type == "goal.evaluated"])
    out = meta.after_wave(host)
    assert not out
    assert len([e for e in u.store.events(ticket_id=t.id) if e.type == "goal.evaluated"]) == n


def test_reset_time_budget_lifts_a_time_stop_and_restarts_the_count(u):
    u.settings.meta.max_seconds = 100.0
    u.settings.meta.repetition_limit = 50
    t = waiting_ticket(u)
    with_missing_asset(u, t)
    host = host_for(u)
    _fake_run(u, t, 500)
    meta.evaluate(host, t.id)
    assert meta.load_goal(u.store, t.id)["status"] in ("blocked", "partial")
    assert meta.reset_time_budget(host, t.id)
    ledger = meta.load_goal(u.store, t.id)
    assert ledger["status"] == "active" and ledger["budget_usage"]["elapsed_seconds"] == 0.0
    meta.evaluate(host, t.id)
    assert meta.load_goal(u.store, t.id)["budget_usage"]["elapsed_seconds"] == 0.0


def _review_gaps(u, texts, monkeypatch):
    t = waiting_ticket(u)
    ledger, _ = meta.ensure_ledger(host_for(u), t.id)
    monkeypatch.setattr(review, "view", lambda store, tid: {
        "opinions": [],
        "verdicts": [{"round": 1, "status": "succeeded", "decision": "reservations",
                      "upheld": [{"kind": "block", "text": text, "argument": "motif retenu", "expert": "Juge"} for text in texts]}],
    })
    progress = meta.observe(host_for(u), t.id, ledger)
    return [gap for gap in progress["gaps"] if gap["code"] == "review_block"]


def test_review_blocks_on_the_same_artifact_are_grouped_into_one_gap(u, monkeypatch):
    motifs = [
        "result/figurine.glb : plus d'une tête",
        "result/figurine.glb : plus de 2 bras",
        "result/figurine.glb : plus de 2 jambes",
        "result/figurine.glb : plus de 2 chaussures",
        "result/figurine.glb : plus de 2 mains",
    ]
    gaps = _review_gaps(u, motifs, monkeypatch)
    assert len(gaps) == 1
    gap = gaps[0]
    assert gap["key"].startswith("review_block:") and gap["code"] == "review_block"
    assert gap["data"]["artifact"] == "result/figurine.glb"
    assert gap["data"]["texts"] == motifs
    assert gap["data"]["text"] == " ; ".join(motifs)
    for motif in motifs:
        assert motif in gap["title"]


def test_two_formulations_of_the_same_missing_file_make_one_gap(u, monkeypatch):
    motifs = [
        "Le fichier result/figurine.glb n'existe pas",
        "Le fichier 3D requis (figurine.glb) n'existe pas ou n'est pas livré",
    ]
    gaps = _review_gaps(u, motifs, monkeypatch)
    assert len(gaps) == 1
    assert gaps[0]["data"]["artifact"] == "result/figurine.glb"
    assert gaps[0]["data"]["texts"] == motifs


def test_review_blocks_on_different_artifacts_stay_two_gaps(u, monkeypatch):
    gaps = _review_gaps(u, [
        "result/figurine.glb : the figure has more than 1 heads",
        "result/planche.png : la planche est floue",
    ], monkeypatch)
    assert len(gaps) == 2
    assert {gap["data"]["artifact"] for gap in gaps} == {"result/figurine.glb", "result/planche.png"}
    assert len({gap["key"] for gap in gaps}) == 2
