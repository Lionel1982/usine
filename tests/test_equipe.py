import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from usine import agent_profiles, agent_roster, equipe, meta
from usine.app import build
from usine.config import load
from usine.contracts import (
    Artifact,
    CapabilitySpec,
    ComponentKind,
    ComponentManifest,
    ExecutionSpec,
    ResourceRequirements,
    Task,
    TaskStatus,
    Ticket,
    TicketStatus,
)
from usine.registry import Registry
from usine.store import Store
from usine.web import Api, make_handler


def _profile(home, agent_id, capabilities, *, title=None, created_at=None):
    profile = agent_profiles.create_initial(
        home, agent_id, profession_id=agent_id, title=title or agent_id.replace("_", " ").title(),
        mandate="Produire des résultats vérifiés.", required_capabilities=capabilities,
    )
    if created_at:
        for path in (home / "agent_profiles" / agent_id).glob("v*.json"):
            document = json.loads(path.read_text(encoding="utf-8"))
            document["created_at"] = created_at.isoformat()
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        profile = agent_profiles.load_profile(home, agent_id)
    return profile


def _ticket(store, title, *, success=True, request_id=None, acceptance=None):
    ticket = Ticket(
        title=title, request_id=request_id or f"req_{title}",
        status=TicketStatus.DONE if success else TicketStatus.FAILED,
        acceptance=list(acceptance or []),
    )
    store.put(ticket)
    return ticket


def _record(store, home, agent_id, ticket, capabilities, *, success=True, title=None):
    """Create assigned real tasks then record the mission through the existing agent profile API."""
    tasks = []
    for capability in capabilities:
        task = Task(
            ticket_id=ticket.id, title=title or f"Travail {capability}", capability=capability,
            status=TaskStatus.SUCCEEDED if success else TaskStatus.FAILED,
            outputs={"verified": True} if success else {},
            params={"agent_id": agent_id},
        )
        store.put(task)
        tasks.append({
            "id": task.id, "title": task.title, "capability": capability, "params": task.params,
            "status": str(task.status), "skills": [],
        })
    criteria = [{"id": "c1", "status": "satisfied" if success else "unsatisfied", "required": True}]
    return agent_profiles.record_mission(home, agent_id, {
        "ticket_id": ticket.id, "title": ticket.title, "request_id": ticket.request_id,
        "ticket_status": str(ticket.status),
        "criteria": criteria, "criteria_all_satisfied": success, "review_blocks": [],
        "gaps": [], "tasks": tasks, "evidence_ids": [], "artifact_ids": [],
    })


@pytest.fixture
def home(tmp_path):
    return tmp_path


@pytest.fixture
def store():
    value = Store(":memory:")
    yield value
    value.close()


def test_xp_is_only_earned_by_successful_work_and_mastery_needs_varied_requests(home, store):
    _profile(home, "alice", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    for index, request_id in enumerate(("req_1", "req_1", "req_2"), start=1):
        ticket = _ticket(store, f"Générer {index}", request_id=request_id)
        _record(store, home, "alice", ticket, ["software.generate"])

    team = equipe.build_team(home, store, capability_providers={"software.generate": ["code.agent"]}, now=now)
    agent = team["agents"][0]
    skill = next(item for item in agent["skills"] if item["capability"] == "software.generate")
    assert agent["successful_missions"] == 3
    assert agent["xp"] > 0
    assert agent["xp_legacy_missions"] == 3 * (30 + 6 + 15)  # ancien total par mission conservé pour comparaison
    first_entry = agent["xp_ledger"][0]
    assert first_entry["task_id"] and first_entry["capability"] == "software.generate"
    first_labels = {term["label"] for term in first_entry["terms"]}
    assert "Qualité" in first_labels and "Nouveauté" in first_labels
    assert any(
        label.startswith("Base (difficulté mesurée ") and label.endswith("/100)")
        for label in first_labels
    )
    assert "quete" not in json.dumps(agent["xp_ledger"], ensure_ascii=False).lower()
    assert skill["distinct_requests"] == 2 and skill["state"] == "maitrisee"
    assert agent["level"]["number"] == 2 and agent["level"]["label"] == "Opérationnel"
    assert agent["level"]["next"]["number"] == 3

    # Une deuxième réussite sur la MÊME demande ne suffisait pas : on le vérifie sur une fiche neuve.
    _profile(home, "bob", ["software.generate"])
    for index in range(2):
        ticket = _ticket(store, f"Répétition {index}", request_id="req_bob_same")
        _record(store, home, "bob", ticket, ["software.generate"])
    team = equipe.build_team(home, store, now=now)
    bob = next(item for item in team["agents"] if item["agent_id"] == "bob")
    bob_skill = next(item for item in bob["skills"] if item["capability"] == "software.generate")
    assert bob_skill["successes"] == 2 and bob_skill["distinct_requests"] == 1
    assert bob_skill["state"] == "en_validation" and bob["mastered_skills"] == 0
    assert bob["level"]["number"] == 2  # le niveau dépend des tâches validées et des points, pas de la maîtrise

    # Un échec n'ajoute aucun XP, reste dans le taux de fiabilité et ne devient pas une maîtrise.
    before = agent["xp"]
    failed = _ticket(store, "Échec", success=False, request_id="req_3")
    _record(store, home, "alice", failed, ["software.generate"], success=False)
    agent = equipe.agent_detail(home, store, "alice", now=now)["agent"]
    assert agent["xp"] == before
    assert agent["failed_missions"] == 1 and agent["reliability"] == 0.75
    assert agent["xp_ledger"][-1]["xp"] == 0
    assert "Aucun XP attribué" in agent["xp_ledger"][-1]["terms"][0]["fact"]


def test_relations_separate_frequency_from_quality_and_expose_common_missions(home, store):
    _profile(home, "alice", ["software.generate", "software.test"])
    _profile(home, "bob", ["software.generate", "review.visual"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    tickets = []
    for index, request_id in enumerate(("req_a", "req_b"), start=1):
        ticket = _ticket(store, f"Mission commune {index}", request_id=request_id)
        _record(store, home, "alice", ticket, ["software.generate", "software.test"])
        _record(store, home, "bob", ticket, ["software.generate", "review.visual"])
        tickets.append(ticket)

    team = equipe.build_team(home, store, now=now)
    relation = next(item for item in team["relations"] if {item["a"], item["b"]} == {"alice", "bob"})
    assert relation["shared_count"] == 2 and relation["success_count"] == 2 and relation["quality"] == 1.0
    assert {"collaboration", "affinite", "complementarite", "recente"} <= set(relation["types"])
    assert relation["a_mastered_only"] and relation["b_mastered_only"]  # capacités différentes déjà maîtrisées
    detail = equipe.relation_detail(home, store, "bob", "alice", now=now)
    assert len(detail["missions"]) == 2 and detail["missions"][0]["title"].startswith("Mission commune")
    assert detail["missions"][0]["capabilities"]

    # Deux échecs communs de plus : la fréquence monte, la qualité baisse, l'affinité disparaît.
    for index in range(2):
        ticket = _ticket(store, f"Échec commun {index}", success=False, request_id=f"req_fail_{index}")
        _record(store, home, "alice", ticket, ["software.generate", "software.test"], success=False)
        _record(store, home, "bob", ticket, ["software.generate", "review.visual"], success=False)
    team = equipe.build_team(home, store, now=now)
    relation = next(item for item in team["relations"] if {item["a"], item["b"]} == {"alice", "bob"})
    assert relation["shared_count"] == 4 and relation["success_count"] == 2
    assert relation["quality"] == 0.5 and "affinite" not in relation["types"] and "collaboration" in relation["types"]


def test_declared_prerequisite_locks_mastery_until_the_parent_is_validated(home, store):
    _profile(home, "claire", ["software.base", "software.test"])
    folder = home / "equipe"
    folder.mkdir()
    (folder / "parcours.json").write_text(json.dumps({
        "parcours": {"claire": {"software.test": ["software.base"]}},
    }), encoding="utf-8")
    now = datetime.now(UTC) + timedelta(seconds=2)
    one = _ticket(store, "Base 1", request_id="req_base_1")
    _record(store, home, "claire", one, ["software.base"])
    for index in (1, 2):
        ticket = _ticket(store, f"Test {index}", request_id=f"req_test_{index}")
        _record(store, home, "claire", ticket, ["software.test"])
    team = equipe.build_team(home, store, now=now)
    skills = {item["capability"]: item for item in team["agents"][0]["skills"]}
    assert skills["software.base"]["state"] == "en_apprentissage"
    assert skills["software.test"]["state"] == "verrouillee"
    assert skills["software.test"]["missing_prerequisites"] == ["software.base"]
    assert skills["software.test"]["successes"] == 2 and skills["software.test"]["evidence"]["successes"]
    assert team["agents"][0]["mastered_skills"] == 0

    second = _ticket(store, "Base 2", request_id="req_base_2")
    _record(store, home, "claire", second, ["software.base"])
    team = equipe.build_team(home, store, now=now)
    skills = {item["capability"]: item for item in team["agents"][0]["skills"]}
    assert skills["software.base"]["state"] == "maitrisee"
    assert skills["software.test"]["state"] == "maitrisee"
    assert team["agents"][0]["mastered_skills"] == 2
    assert {"from": "software.base", "to": "software.test", "kind": "prerequis"} in team["agents"][0]["skill_tree"]["edges"]


def test_rules_file_can_override_xp_and_a_capability_validation_threshold(home, store):
    _profile(home, "claire", ["software.generate"])
    folder = home / "equipe"
    folder.mkdir()
    (folder / "regles.json").write_text(json.dumps({
        "xp": {"base_success": 10, "per_criterion": 6, "per_method": 0, "all_criteria_bonus": 0},
        "validation": {"overrides": {
            "software.generate": {"min_successes": 3, "min_distinct_requests": 3, "min_reliability": 0.75},
        }},
    }), encoding="utf-8")
    now = datetime.now(UTC) + timedelta(seconds=2)
    for index in (1, 2):
        ticket = _ticket(store, f"Générer {index}", request_id=f"req_rule_{index}")
        _record(store, home, "claire", ticket, ["software.generate"])
    team = equipe.build_team(home, store, now=now)
    agent = team["agents"][0]
    skill = agent["skills"][0]
    assert agent["xp"] > 0
    assert agent["xp_legacy_missions"] == 2 * 16
    assert skill["thresholds"]["min_successes"] == 3 and skill["state"] == "en_apprentissage"
    assert team["rules"]["xp"]["base_success"] == 10
    assert team["rules"]["validation"]["overrides"]["software.generate"]["min_reliability"] == 0.75
    assert team["rules"]["source"].endswith("regles.json")

    third = _ticket(store, "Générer 3", request_id="req_rule_3")
    _record(store, home, "claire", third, ["software.generate"])
    agent = equipe.build_team(home, store, now=now)["agents"][0]
    assert agent["skills"][0]["state"] == "maitrisee" and agent["xp_legacy_missions"] == 48


def test_quests_only_count_new_evidence_and_an_external_import_is_structured(home, store):
    _profile(home, "alice", ["software.generate", "software.test"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    for index in (1, 2):
        ticket = _ticket(store, f"Avant mission {index}", request_id=f"req_old_{index}")
        _record(store, home, "alice", ticket, ["software.generate"])
    created = equipe.create_quest(
        home, store, "alice", "software.generate",
        targets={"target_successes": 1, "target_distinct_requests": 1, "min_reliability": 0.1}, now=now,
    )
    quest = created["quest"]
    assert created["created"] is True
    assert quest["progress"]["successes"] == 0 and quest["progress"]["distinct_requests"] == 0
    assert quest["progress"]["targets"]["successes"] == 2  # jamais sous le seuil de validation
    assert equipe.create_quest(home, store, "alice", "software.generate", now=now)["created"] is False  # pas de doublon actif

    _ticket_one = _ticket(store, "Pendant mission 1", request_id="req_new_1")
    _record(store, home, "alice", _ticket_one, ["software.generate"])
    team = equipe.build_team(home, store, now=now)
    quest = next(item for item in team["quests"] if item["id"] == quest["id"])
    assert quest["progress"]["successes"] == 1 and quest["status"] == "en_cours"
    _ticket_two = _ticket(store, "Pendant mission 2", request_id="req_new_2")
    _record(store, home, "alice", _ticket_two, ["software.generate"])
    team = equipe.build_team(home, store, now=now)
    quest = next(item for item in team["quests"] if item["id"] == quest["id"])
    assert quest["status"] == "terminee" and quest["progress"]["percent"] == 100

    imported = equipe.import_quests(home, store, "alice", {
        "quetes": [
            {"title": "Vérifier sur un nouveau cas", "capability": "software.test"},
            {"title": "Capacité inventée", "capability": "imaginary.skill"},
        ],
    }, now=now)
    assert len(imported["created"]) == 1 and imported["created"][0]["source"] == "import_ia"
    assert imported["skipped"][0]["reason"].startswith("capacité inconnue")
    exported = equipe.export_agent(home, store, "alice", now=now)
    assert exported["schema"] == "usine.equipe_export@1"
    assert {"quetes", "instruction"} <= set(exported["external_ai_request"])
    assert exported["agent"]["skills"] and exported["quest_import_contract"]["body"]["agent_id"] == "alice"


def test_underused_agent_and_new_agent_grace_are_explainable(home, store):
    old = datetime(2026, 1, 1, tzinfo=UTC)
    _profile(home, "ancien", ["software.generate"], created_at=old)
    now = datetime(2026, 2, 15, tzinfo=UTC)
    team = equipe.build_team(home, store, now=now)
    agent = team["agents"][0]
    assert agent["team_status"] == "sous_utilise" and agent["state"] == "inactif"
    assert "Aucune mission observée" in agent["status_reason"] and "45 j" in agent["status_reason"]
    assert any(event["type"] == "sous_utilisation" for event in team["events"])

    _profile(home, "nouveau", ["software.generate"], created_at=datetime(2026, 2, 12, tzinfo=UTC))
    team = equipe.build_team(home, store, now=now)
    new = next(item for item in team["agents"] if item["agent_id"] == "nouveau")
    assert new["team_status"] == "disponible" and new["state"] == "disponible"
    assert new["xp"] == 0 and new["level"]["number"] == 1
    # Même sans mission commune ni complémentarité, l'inspecteur reçoit une relation vide explicite.
    empty = equipe.relation_detail(home, store, "ancien", "nouveau", now=now)
    assert empty["shared_count"] == 0 and empty["types"] == [] and empty["missions"] == []


def test_web_routes_expose_team_quests_relations_and_export(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None):
        request = urllib.request.Request(
            base + path, data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read())

    try:
        _profile(u.settings.home, "alice", ["software.generate"])
        _profile(u.settings.home, "bob", ["software.generate", "review.visual"])
        for index in (1, 2):
            ticket = _ticket(u.store, f"Mission web {index}", request_id=f"req_web_{index}")
            _record(u.store, u.settings.home, "alice", ticket, ["software.generate"])
            _record(u.store, u.settings.home, "bob", ticket, ["software.generate", "review.visual"])
        team = call("/api/equipe")
        assert team["summary"]["agent_count"] == 2 and team["summary"]["relations"] == 1
        detail = call("/api/equipe/agents/alice")
        assert detail["agent"]["agent_id"] == "alice" and detail["agent"]["xp"] > 0
        assert detail["profile"]["agent_id"] == "alice" and len(detail["history"]) >= 1
        relation = call("/api/equipe/relations/bob/alice")
        assert relation["shared_count"] == 2 and len(relation["missions"]) == 2
        created = call("/api/equipe/quetes", {"agent_id": "alice", "capability": "software.generate", "title": "Continuer"})
        assert created["created"] is True and created["quest"]["status"] == "en_cours"
        quest_id = created["quest"]["id"]
        abandoned = call(f"/api/equipe/quetes/{quest_id}", {"action": "abandon"})
        assert abandoned["quest"]["status"] == "abandonnee"
        exported = call("/api/equipe/export/alice")
        assert exported["agent"]["agent_id"] == "alice" and exported["schema"] == "usine.equipe_export@1"
    finally:
        server.shutdown()
        u.close()


def _strings_of(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        out = []
        for key, item in value.items():
            out.extend(_strings_of(key))
            out.extend(_strings_of(item))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_strings_of(item))
        return out
    return []


def _assert_howto(howto):
    assert isinstance(howto, dict)
    assert howto["steps"] and all(isinstance(step, str) and step.strip() for step in howto["steps"])
    primary = howto["primary"]
    assert primary["label"] and primary["kind"] in {"choose", "prefill", "open", "link"}
    assert isinstance(howto["validation"], str) and howto["validation"].strip()
    assert howto["current_step"] is None or isinstance(howto["current_step"], int)
    if howto["blocked"] is not None:
        assert howto["blocked"]["reason"].strip() and howto["blocked"]["unblock"].strip()
    for text in _strings_of(howto):
        assert "quete" not in text.lower() and "quête" not in text.lower()


def test_agent_howtos_cover_recommendations_opened_missions_and_real_blocking(home, store):
    _profile(home, "alice", ["software.generate", "audio.sfx"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    providers = {"software.generate": ["code.agent"]}
    team = equipe.build_team(home, store, capability_providers=providers, now=now)
    agent = team["agents"][0]
    programs = agent["advisor"]["programs"]
    assert programs
    for program in programs:
        _assert_howto(program["howto"])
        if program.get("mission"):
            _assert_howto(program["mission"]["howto"])
    missing = next(program for program in programs if program["capability"] == "audio.sfx")
    assert missing["howto"]["blocked"] is not None
    assert "fournisseur" in missing["howto"]["blocked"]["reason"].lower()
    assert missing["howto"]["blocked"]["href"] == "#/components"
    recommendations = team["game_master"]["recommendations"]
    assert recommendations and all(rec.get("howto") for rec in recommendations)
    for rec in recommendations:
        _assert_howto(rec["howto"])

    created = equipe.create_quest(
        home, store, "alice", "software.generate",
        capability_providers=providers, now=now,
    )
    quest = created["quest"]
    _assert_howto(quest["howto"])
    assert quest["howto"]["primary"]["kind"] == "prefill"
    assert quest["howto"]["primary"]["capability"] == "software.generate"
    assert "table de multiplication" in quest["howto"]["primary"]["prompt"]
    assert "nouvelles preuves" in quest["howto"]["validation"].lower()
    # Une mission ouverte est retrouvée avec le même bloc dans la lecture d'équipe.
    refreshed = equipe.build_team(home, store, capability_providers=providers, now=now)
    opened = next(item for item in refreshed["quests"] if item["id"] == quest["id"])
    _assert_howto(opened["howto"])


def test_agent_howto_uses_a_generic_title_when_capability_is_outside_the_parcours(home, store):
    _profile(home, "bob", ["review.visual"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    team = equipe.build_team(home, store, capability_providers={"review.visual": ["vision.tool"]}, now=now)
    program = team["agents"][0]["advisor"]["programs"][0]
    _assert_howto(program["howto"])
    assert program["howto"]["primary"]["kind"] == "prefill"
    assert "review · visual" in program["howto"]["primary"]["prompt"]


def test_the_studio_shell_exposes_the_team_hq_without_replacing_agents_live():
    pass

    static = Path(__file__).resolve().parent.parent / "src" / "usine" / "static"
    index = (static / "index.html").read_text(encoding="utf-8")
    ux = (static / "ux.js").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    team = (static / "equipe.js").read_text(encoding="utf-8")
    css = (static / "equipe.css").read_text(encoding="utf-8")
    assert "/static/equipe.js?v=" in index and "/static/equipe.css?v=" in index
    assert '["equipe", "Équipe"], ["relations", "Relations"]' in ux
    assert "UsineEquipe.hqHtml" in ux and "UsineEquipe.relationsHtml" in ux
    assert "UsineEquipe?.agentDetail" in app
    assert "window.UsineEquipe" in team and "#/agents?tab=equipe" in team
    assert "#team-relations-body .team-relations-head { display: none; }" in css


def test_image_analysis_waits_for_hands_then_fingers_and_fingers_stay_locked_until_hands(home, store):
    # Cas obligatoire : analyse d'image -> mains puis doigts ; les doigts restent verrouillés
    # tant que les mains ne sont pas maîtrisées. Les dépendances sont déclarées par le registre.
    providers = {
        "review.visual_compare": ["vision.tool"],
        "review.hands": ["hands.tool"],
        "review.fingers": ["fingers.tool"],
    }
    dependencies = {
        "review.visual_compare": ["review.hands", "review.fingers"],
        "review.fingers": ["review.hands"],
    }
    _profile(home, "vision", ["review.visual_compare"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    team = equipe.build_team(
        home, store, capability_providers=providers,
        capability_dependencies=dependencies, now=now,
    )
    vision = team["agents"][0]
    skills = {item["capability"]: item for item in vision["skills"]}
    assert "Analyse d’image" in skills["review.visual_compare"]["title"]
    assert skills["review.hands"]["state"] == "accessible"
    assert skills["review.fingers"]["state"] == "verrouillee"
    assert skills["review.fingers"]["missing_prerequisites"] == ["review.hands"]
    assert skills["review.visual_compare"]["state"] == "verrouillee"
    assert set(skills["review.visual_compare"]["prerequisites"]) == {"review.hands", "review.fingers"}
    assert set(skills["review.visual_compare"]["missing_prerequisites"]) == {"review.hands", "review.fingers"}
    edges = {(edge["from"], edge["to"]) for edge in vision["skill_tree"]["edges"]}
    assert {
        ("review.hands", "review.fingers"),
        ("review.hands", "review.visual_compare"),
        ("review.fingers", "review.visual_compare"),
    } <= edges

    # Des preuves sur les doigts ne débloquent rien tant que les mains ne sont pas maîtrisées.
    for index in range(2):
        ticket = _ticket(store, f"Doigt {index}", request_id=f"req_finger_{index}")
        _record(store, home, "vision", ticket, ["review.fingers"])
    team = equipe.build_team(
        home, store, capability_providers=providers,
        capability_dependencies=dependencies, now=now,
    )
    vision = team["agents"][0]
    skills = {item["capability"]: item for item in vision["skills"]}
    assert skills["review.hands"]["state"] == "accessible"
    assert skills["review.fingers"]["state"] == "verrouillee"
    assert skills["review.fingers"]["missing_prerequisites"] == ["review.hands"]
    assert skills["review.fingers"]["successes"] == 2
    assert skills["review.visual_compare"]["state"] == "verrouillee"
    assert vision["mastered_skills"] == 0

    # Maîtriser les mains débloque les doigts (leurs preuves existent déjà), pas encore l'analyse.
    for index in range(2):
        ticket = _ticket(store, f"Main {index}", request_id=f"req_hand_{index}")
        _record(store, home, "vision", ticket, ["review.hands"])
    team = equipe.build_team(
        home, store, capability_providers=providers,
        capability_dependencies=dependencies, now=now,
    )
    vision = team["agents"][0]
    skills = {item["capability"]: item for item in vision["skills"]}
    assert skills["review.hands"]["state"] == "maitrisee"
    assert skills["review.fingers"]["state"] == "maitrisee"
    assert skills["review.visual_compare"]["state"] == "accessible"
    assert skills["review.visual_compare"]["missing_prerequisites"] == []

    for index in range(2):
        ticket = _ticket(store, f"Analyse {index}", request_id=f"req_analysis_{index}")
        _record(store, home, "vision", ticket, ["review.visual_compare"])
    team = equipe.build_team(
        home, store, capability_providers=providers,
        capability_dependencies=dependencies, now=now,
    )
    vision = team["agents"][0]
    skills = {item["capability"]: item for item in vision["skills"]}
    assert skills["review.visual_compare"]["state"] == "maitrisee"


def _manifest_with_dependencies(cid, specs):
    return ComponentManifest(
        id=cid, name=cid, version="1", kind=ComponentKind.SCRIPT,
        capabilities=[CapabilitySpec(name=name, dependencies=list(deps)) for name, deps in specs],
        requirements=ResourceRequirements(),
        execution=ExecutionSpec(adapter="python", config={"callable": cid}),
    )


def test_default_prerequisites_follow_registry_dependency_metadata_only(home, store):
    registry = Registry(store)
    registry.register(_manifest_with_dependencies("test.hands", [("review.hands", [])]))
    registry.register(_manifest_with_dependencies(
        "test.fingers", [("review.fingers", ["review.hands", "absent.capability"])],
    ))
    registry.register(_manifest_with_dependencies(
        "test.vision", [("review.visual_compare", ["review.fingers"])],
    ))
    expected = {
        "review.fingers": ["review.hands"],
        "review.visual_compare": ["review.fingers"],
    }
    assert equipe.default_prerequisites(registry) == expected
    _profile(home, "vision", ["review.visual_compare"])
    team = equipe.build_team(
        home, store, capability_providers=registry,
        now=datetime.now(UTC) + timedelta(seconds=2),
    )
    assert team["rules"]["default_prerequisites"] == expected
    vision = team["agents"][0]
    skills = {item["capability"]: item for item in vision["skills"]}
    assert skills["review.hands"]["state"] == "accessible"
    assert skills["review.fingers"]["state"] == "verrouillee"
    assert skills["review.fingers"]["missing_prerequisites"] == ["review.hands"]
    assert skills["review.visual_compare"]["state"] == "verrouillee"


def test_default_prerequisites_never_invent_a_list_without_registry_dependencies():
    providers = {
        "analyse.image": ["vision.tool"],
        "analyse.mains": ["hands.tool"],
        "analyse.doigts": ["fingers.tool"],
    }
    dependencies = {
        "analyse.image": ["analyse.mains", "analyse.absent"],
        "analyse.mains": ["analyse.absent"],
        "analyse.fantome": ["analyse.mains"],
    }
    assert equipe.default_prerequisites(providers, dependencies) == {
        "analyse.image": ["analyse.mains"],
    }
    assert equipe.default_prerequisites(providers) == {}
    assert equipe.default_prerequisites({}) == {}


def test_fallback_prerequisites_are_filtered_and_marked_as_fallback(home, store):
    providers = {
        "review.visual_compare": ["vision.tool"],
        "media.image": ["image.tool"],
        "photo.scene": ["scene.tool"],
        "software.test": ["test.tool"],
        "software.generate": ["code.tool"],
        "audio.voice": ["voice.tool"],  # audio.sfx absent : le repli est filtré, rien n'est promis
    }
    defaults, sources = equipe.default_prerequisites_with_sources(providers)
    assert defaults["review.visual_compare"] == ["media.image", "photo.scene"]
    assert defaults["software.test"] == ["software.generate"]
    assert "audio.voice" not in defaults
    assert sources["review.visual_compare"] == "repli"
    assert sources["software.test"] == "repli"
    assert all(name in providers for deps in defaults.values() for name in deps)

    declared, declared_sources = equipe.default_prerequisites_with_sources(
        providers, {"software.test": ["photo.scene"]},
    )
    assert declared["software.test"] == ["photo.scene"]
    assert declared_sources["software.test"] == "declare par le registre"

    _profile(home, "vision", ["review.visual_compare"])
    team = equipe.build_team(
        home, store, capability_providers=providers,
        now=datetime.now(UTC) + timedelta(seconds=2),
    )
    assert team["rules"]["default_prerequisites"]["review.visual_compare"] == ["media.image", "photo.scene"]
    assert team["rules"]["default_prerequisites_sources"]["review.visual_compare"] == "repli"
    skill = next(item for item in team["agents"][0]["skills"] if item["capability"] == "review.visual_compare")
    assert skill["state"] == "verrouillee"
    assert skill["prerequisites_source"] == "repli"


def test_real_builtin_registry_declares_prerequisites_and_locks_visual_compare(home, store):
    pass

    registry = Registry(store)
    components = Path(__file__).resolve().parent.parent / "src" / "usine" / "components"
    loaded = registry.load_dir(components)
    assert loaded and "builtin.visual-inspector" in loaded
    defaults, sources = equipe.default_prerequisites_with_sources(registry)
    assert defaults, "les prérequis par défaut du registre réel ne doivent pas être vides"
    assert defaults["review.visual_compare"] == ["media.image", "photo.scene"]
    assert sources["review.visual_compare"] == "declare par le registre"
    present = set(registry.capabilities())
    assert all(capability in present and all(dep in present for dep in deps) for capability, deps in defaults.items())

    _profile(home, "vision", ["review.visual_compare"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    team = equipe.build_team(home, store, capability_providers=registry, now=now)
    assert team["rules"]["default_prerequisites"] == defaults
    assert team["rules"]["default_prerequisites_sources"]["review.visual_compare"] == "declare par le registre"
    vision = team["agents"][0]
    skills = {item["capability"]: item for item in vision["skills"]}
    assert skills["media.image"]["state"] == "accessible"
    assert skills["photo.scene"]["state"] == "accessible"
    assert skills["review.visual_compare"]["state"] == "verrouillee"
    assert set(skills["review.visual_compare"]["missing_prerequisites"]) == {"media.image", "photo.scene"}
    assert skills["review.visual_compare"]["prerequisites_source"] == "declare par le registre"

    for index in range(2):
        ticket = _ticket(store, f"Image {index}", request_id=f"req_real_image_{index}")
        _record(store, home, "vision", ticket, ["media.image"])
    team = equipe.build_team(home, store, capability_providers=registry, now=now)
    skills = {item["capability"]: item for item in team["agents"][0]["skills"]}
    assert skills["media.image"]["state"] == "maitrisee"
    assert skills["review.visual_compare"]["state"] == "verrouillee"
    assert skills["review.visual_compare"]["missing_prerequisites"] == ["photo.scene"]

    for index in range(2):
        ticket = _ticket(store, f"Scène {index}", request_id=f"req_real_scene_{index}")
        _record(store, home, "vision", ticket, ["photo.scene"])
    team = equipe.build_team(home, store, capability_providers=registry, now=now)
    skills = {item["capability"]: item for item in team["agents"][0]["skills"]}
    assert skills["photo.scene"]["state"] == "maitrisee"
    assert skills["review.visual_compare"]["state"] == "accessible"
    assert skills["review.visual_compare"]["missing_prerequisites"] == []


def test_web_team_reads_prerequisites_from_registered_dependency_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        u.registry.register(_manifest_with_dependencies(
            "test.locked.chain",
            [
                ("review.hands", []),
                ("review.fingers", ["review.hands"]),
            ],
        ))
        _profile(u.settings.home, "vision", ["review.fingers"])
        detail = Api(u).equipe_agent("vision")
        skills = {item["capability"]: item for item in detail["agent"]["skills"]}
        assert detail["rules"]["default_prerequisites"]["review.fingers"] == ["review.hands"]
        assert detail["rules"]["default_prerequisites_sources"]["review.fingers"] == "declare par le registre"
        assert detail["rules"]["default_prerequisites"]["review.visual_compare"] == ["media.image", "photo.scene"]
        assert skills["review.fingers"]["state"] == "verrouillee"
        assert skills["review.fingers"]["missing_prerequisites"] == ["review.hands"]
    finally:
        u.close()


def _task(store, ticket, capability, *, status=TaskStatus.SUCCEEDED, outputs=None, params=None,
          title=None, attempts=0, created_at=None):
    task = Task(
        ticket_id=ticket.id, title=title or f"Tâche {capability}", capability=capability,
        status=status, outputs=outputs or {}, params=params or {}, attempts=attempts,
        **({"created_at": created_at} if created_at is not None else {}),
    )
    store.put(task)
    return task


def _artifact(store, ticket, task, name, control_state):
    artifact = Artifact(
        ticket_id=ticket.id, task_id=task.id, name=name,
        metadata={"control_state": control_state},
    )
    store.put(artifact)
    return artifact


def _mark_mission_succeeded(store, ticket, criteria=1):
    """Donne au ticket un outcome réellement `succeeded` (livrable vérifié, critères prouvés, revue acceptée)."""
    artifact = Artifact(
        ticket_id=ticket.id, name="livrable.txt", path=f"{ticket.id}/livrable.txt",
        size_bytes=12, metadata={"control_state": "validated"},
    )
    store.put(artifact)
    rows = [
        {"id": f"crit{i}", "required": True, "status": "satisfied", "evidence_ids": [artifact.id]}
        for i in range(1, criteria + 1)
    ]
    store.meta_set(meta.GOAL_KEY.format(tid=ticket.id), {
        "schema": meta.SCHEMA_GOAL, "ticket_id": ticket.id, "blueprint_id": None, "success_criteria": [],
    })
    store.meta_set(meta.PROGRESS_KEY.format(tid=ticket.id), {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": ticket.id, "criteria": rows,
        "criteria_all_satisfied": True, "review": {"blocks": []},
    })
    store.put(Task(
        ticket_id=ticket.id, title="Juge de la mission", capability="review.verdict",
        status=TaskStatus.SUCCEEDED, outputs={"decision": "accepted", "upheld": [], "round": 1},
        params={"round": 1},
    ))
    return artifact


def test_task_xp_attributed_by_capability_goes_to_metier_not_orchestrator(home, store):
    _profile(home, "agent_image", ["media.image"])
    _profile(home, "agent_orchestrateur", ["media.image"])
    ticket = _ticket(store, "Image d’un renard")
    task = _task(store, ticket, "media.image", outputs={"verified": True}, title="Produire l’image")

    team = equipe.build_team(home, store, now=datetime.now(UTC) + timedelta(seconds=2))
    image = next(agent for agent in team["agents"] if agent["agent_id"] == "agent_image")
    orchestrator = next(agent for agent in team["agents"] if agent["agent_id"] == "agent_orchestrateur")
    assert image["xp"] > 0 and orchestrator["xp"] == 0
    assert image["xp_ledger"][0]["task_id"] == task.id
    assert image["xp_ledger"][0]["capability"] == "media.image"
    assert image["xp_ledger"][0]["verified"] is True


def test_failed_or_refused_task_gives_zero_xp(home, store):
    _profile(home, "agent_image", ["media.image"])
    failed_ticket = _ticket(store, "Échec", success=False)
    failed_task = _task(
        store, failed_ticket, "media.image", status=TaskStatus.FAILED,
        params={"agent_id": "agent_image"},
    )
    refused_ticket = _ticket(store, "Refus")
    refused_task = _task(
        store, refused_ticket, "media.image", outputs={"verified": False},
        params={"agent_id": "agent_image"},
    )
    rejected_ticket = _ticket(store, "Rejet")
    rejected_task = _task(
        store, rejected_ticket, "media.image", params={"agent_id": "agent_image"},
    )
    _artifact(store, rejected_ticket, rejected_task, "image.png", "rejected")

    agent = equipe.build_team(
        home, store, now=datetime.now(UTC) + timedelta(seconds=2),
    )["agents"][0]
    assert agent["xp"] == 0
    ledger = {entry["task_id"]: entry for entry in agent["xp_ledger"]}
    for task in (failed_task, refused_task, rejected_task):
        assert ledger[task.id]["xp"] == 0 and ledger[task.id]["points"] == 0
    assert "Aucun XP attribué" in ledger[failed_task.id]["terms"][0]["fact"]
    assert ledger[refused_task.id]["refused"] is True
    assert ledger[rejected_task.id]["refused"] is True


def test_identical_case_decays_and_novelty_is_per_capability(home, store):
    _profile(home, "agent_image", ["media.image", "photo.scene"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    base_time = now - timedelta(seconds=20)
    first_ticket = _ticket(store, "Même demande")
    first_task = _task(
        store, first_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, created_at=base_time,
    )
    second_ticket = _ticket(store, "Même demande")
    second_task = _task(
        store, second_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, created_at=base_time + timedelta(seconds=1),
    )
    new_ticket = _ticket(store, "Nouvelle demande")
    new_task = _task(
        store, new_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, created_at=base_time + timedelta(seconds=2),
    )
    other_capability_ticket = _ticket(store, "Autre capacité")
    other_capability_task = _task(
        store, other_capability_ticket, "photo.scene", outputs={"verified": True},
        params={"agent_id": "agent_image"}, created_at=base_time + timedelta(seconds=3),
    )
    agent = equipe.build_team(home, store, now=now)["agents"][0]
    ledger = {entry["task_id"]: entry for entry in agent["xp_ledger"]}
    first = ledger[first_task.id]
    second = ledger[second_task.id]
    new = ledger[new_task.id]
    other = ledger[other_capability_task.id]
    assert first["points"] > second["points"]
    first_novelty = next(term for term in first["terms"] if "nouveauté" in term["label"].lower())
    assert first_novelty["points"] == 5
    assert any("répétition" in term["label"].lower() and term["points"] < 0 for term in second["terms"])
    second_novelty = next(term for term in second["terms"] if "nouveauté" in term["label"].lower())
    new_novelty = next(term for term in new["terms"] if "nouveauté" in term["label"].lower())
    other_novelty = next(term for term in other["terms"] if "nouveauté" in term["label"].lower())
    assert second_novelty["points"] == 0
    assert new_novelty["points"] == 0  # nouveau cas mais capacité déjà créditée par cet agent
    assert other_novelty["points"] == 5  # première réussite vérifiée de cette autre capacité
    assert new["points"] > second["points"]
    assert other["points"] > 0


def test_task_counts_once_by_id_and_multiple_runs_only_raise_difficulty(home, store, monkeypatch):
    _profile(home, "agent_image", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    repeated_ticket = _ticket(store, "Cas relancé")
    repeated_task = _task(
        store, repeated_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, title="Tâche relancée", attempts=4,
    )
    simple_ticket = _ticket(store, "Cas simple")
    simple_task = _task(
        store, simple_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, title="Tâche simple", attempts=1,
    )

    original = equipe.agent_roster._tasks_by_agent

    def duplicated(store_arg, profiles, **kwargs):
        result = original(store_arg, profiles, **kwargs)
        return {agent_id: [*tasks, *tasks] for agent_id, tasks in result.items()}

    monkeypatch.setattr(equipe.agent_roster, "_tasks_by_agent", duplicated)
    agent = equipe.build_team(home, store, now=now)["agents"][0]
    repeated_entries = [entry for entry in agent["xp_ledger"] if entry.get("task_id") == repeated_task.id]
    simple_entries = [entry for entry in agent["xp_ledger"] if entry.get("task_id") == simple_task.id]
    assert len(repeated_entries) == 1 and len(simple_entries) == 1  # dédoublonné par task.id
    assert repeated_entries[0]["runs"] == 4 and repeated_entries[0]["repeat_count"] == 0
    repeated_difficulty = next(
        term for term in repeated_entries[0]["terms"] if "difficult" in term["label"].lower()
    )
    simple_difficulty = next(
        term for term in simple_entries[0]["terms"] if "difficult" in term["label"].lower()
    )
    assert "4 exécution(s)" in repeated_difficulty["fact"]
    assert repeated_difficulty["points"] > simple_difficulty["points"]  # la relance augmente la difficulté
    assert agent["xp"] == pytest.approx(
        sum(entry["points"] for entry in agent["xp_ledger"])
    )


def test_failed_ticket_credits_each_successful_task_without_mission_bonus(home, store):
    _profile(home, "agent_image", ["media.image"])
    _profile(home, "agent_code", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Ticket échoué", success=False, request_id="req_fail_tasks")
    image_task = _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, title="Produire l’image",
    )
    code_task = _task(
        store, ticket, "software.generate", outputs={"verified": True},
        title="Écrire le code",  # attribuée par la capacité au rôle porteur
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    image, code = by_id["agent_image"], by_id["agent_code"]
    for agent, task, capability in (
        (image, image_task, "media.image"),
        (code, code_task, "software.generate"),
    ):
        assert agent["xp"] > 0
        entries = [entry for entry in agent["xp_ledger"] if entry.get("task_id") == task.id]
        assert len(entries) == 1
        assert entries[0]["points"] > 0 and entries[0]["capability"] == capability
        assert entries[0]["refused"] is False
        assert not any(entry.get("kind") == "mission_bonus" for entry in agent["xp_ledger"])
        assert agent["xp"] == pytest.approx(entries[0]["points"])


def test_successful_mission_adds_task_xp_and_one_mission_bonus_per_participant(home, store):
    _profile(home, "alice", ["media.image", "software.generate"])
    _profile(home, "bob", ["media.image"])
    _profile(home, "charlie", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(
        store, "Mission réussie", request_id="req_mission_ok", acceptance=["c1", "c2", "c3"],
    )
    _mark_mission_succeeded(store, ticket, criteria=3)
    _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "alice"}, title="Image Alice",
    )
    _task(
        store, ticket, "software.generate", outputs={"verified": True},
        params={"agent_id": "alice"}, title="Code Alice",
    )
    _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "bob"}, title="Image Bob",
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    expected_bonus = 100
    for agent_id, task_count in (("alice", 2), ("bob", 1)):
        agent = by_id[agent_id]
        task_entries = [entry for entry in agent["xp_ledger"] if entry.get("kind") == "task"]
        bonuses = [entry for entry in agent["xp_ledger"] if entry.get("kind") == "mission_bonus"]
        assert len(task_entries) == task_count
        assert len(bonuses) == 1  # une seule fois par agent, même avec deux tâches dans le ticket
        assert bonuses[0]["ticket_id"] == ticket.id and bonuses[0]["ticket"] == ticket.id
        assert bonuses[0]["points"] == expected_bonus
        assert sum(term["points"] for term in bonuses[0]["terms"]) == expected_bonus
        assert any("mission" in term["label"].lower() for term in bonuses[0]["terms"])
        assert agent["xp"] == pytest.approx(sum(entry["points"] for entry in agent["xp_ledger"]))
    charlie = by_id["charlie"]
    assert charlie["xp"] == 0 and charlie["xp_ledger"] == []


def test_refused_or_rejected_task_is_zero_even_when_mission_succeeds(home, store):
    _profile(home, "agent_ok", ["media.image"])
    _profile(home, "agent_refused", ["media.image"])
    _profile(home, "agent_rejected", ["media.image"])
    _profile(home, "agent_mixed", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Mission réussie malgré un refus", request_id="req_refus", acceptance=["c1"])
    _mark_mission_succeeded(store, ticket, criteria=1)
    _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_ok"}, title="Image acceptée",
    )
    _task(
        store, ticket, "media.image", outputs={"verified": False},
        params={"agent_id": "agent_refused"}, title="Image refusée",
    )
    rejected_task = _task(
        store, ticket, "media.image", params={"agent_id": "agent_rejected"}, title="Image rejetée",
    )
    _artifact(store, ticket, rejected_task, "product/rejet-interne.txt", "rejected")
    _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_mixed"}, title="Image mixte acceptée",
    )
    _task(
        store, ticket, "media.image", outputs={"accepted": False},
        params={"agent_id": "agent_mixed"}, title="Image mixte refusée",
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    ok = by_id["agent_ok"]
    assert ok["xp"] == pytest.approx(
        sum(entry["points"] for entry in ok["xp_ledger"])
    )
    assert sum(1 for entry in ok["xp_ledger"] if entry.get("kind") == "mission_bonus") == 1

    for agent_id, signal in (("agent_refused", "verified=false"), ("agent_rejected", "artefact")):
        agent = by_id[agent_id]
        assert agent["xp"] == 0
        assert not any(entry.get("kind") == "mission_bonus" for entry in agent["xp_ledger"])
        entries = [entry for entry in agent["xp_ledger"] if entry.get("kind") == "task"]
        assert len(entries) == 1 and entries[0]["points"] == 0 and entries[0]["xp"] == 0
        assert entries[0]["refused"] is True
        assert "refusée par sa vérification" in entries[0]["terms"][0]["fact"].lower()
        assert signal in entries[0]["terms"][0]["fact"].lower()

    mixed = by_id["agent_mixed"]
    mixed_refused = [entry for entry in mixed["xp_ledger"] if "mixte refusée" in entry["task_title"]]
    mixed_ok = [entry for entry in mixed["xp_ledger"] if "mixte acceptée" in entry["task_title"]]
    assert len(mixed_refused) == 1 and mixed_refused[0]["points"] == 0 and mixed_refused[0]["refused"] is True
    assert len(mixed_ok) == 1 and mixed_ok[0]["points"] > 0
    assert sum(1 for entry in mixed["xp_ledger"] if entry.get("kind") == "mission_bonus") == 1
    assert mixed["xp"] == pytest.approx(sum(entry["points"] for entry in mixed["xp_ledger"]))


def test_artefact_inspected_ou_produit_est_non_validee_sans_refusee_et_reste_zero(home, store):
    _profile(home, "agent_inspected", ["media.image"])
    _profile(home, "agent_produced", ["media.image"])
    _profile(home, "agent_rejected", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Artefacts non acceptés et refusés", success=False, request_id="req_art_states")
    inspected_task = _task(
        store, ticket, "media.image",
        params={"agent_id": "agent_inspected"}, title="Image inspectée",
    )
    _artifact(store, ticket, inspected_task, "image-inspected.png", "inspected")
    produced_task = _task(
        store, ticket, "media.image",
        params={"agent_id": "agent_produced"}, title="Image produite",
    )
    _artifact(store, ticket, produced_task, "image-produced.png", "produced")
    rejected_task = _task(
        store, ticket, "media.image",
        params={"agent_id": "agent_rejected"}, title="Image rejetée",
    )
    _artifact(store, ticket, rejected_task, "image-rejected.png", "rejected")

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    for agent_id, task, expected_state, forbidden in (
        ("agent_inspected", inspected_task, "inspected", "refusée"),
        ("agent_produced", produced_task, "produced", "refusée"),
    ):
        agent = by_id[agent_id]
        assert agent["xp"] == 0 and agent["tasks_validated"] == 0 and agent["level"]["number"] == 1
        entry = next(item for item in agent["xp_ledger"] if item.get("task_id") == task.id)
        expected = (
            "non validée : l'artefact n'a pas atteint l'état accepté "
            f"(état : {expected_state})"
        )
        assert entry["xp"] == 0 and entry["counted"] is False and entry["validated"] is False
        assert entry["refused"] is False
        assert entry["reason"] == expected
        assert forbidden not in entry["terms"][0]["fact"].lower()
        assert expected in entry["terms"][0]["fact"].lower()

    rejected_agent = by_id["agent_rejected"]
    rejected_entry = next(
        item for item in rejected_agent["xp_ledger"] if item.get("task_id") == rejected_task.id
    )
    assert rejected_agent["xp"] == 0 and rejected_entry["refused"] is True
    assert "refusée par sa vérification" in rejected_entry["terms"][0]["fact"].lower()
    assert "refusée" not in rejected_entry["terms"][0]["fact"].lower().replace(
        "refusée par sa vérification", "",
    )

    view = equipe.ticket_task_agents(home, store, ticket.id)
    inspected_view = view["task_agents"][inspected_task.id]
    assert inspected_view["xp"] == 0 and inspected_view["counted"] is False
    assert inspected_view["refused"] is False
    assert inspected_view["reason"] == (
        "non validée : l'artefact n'a pas atteint l'état accepté (état : inspected)"
    )
    assert "refusée" not in inspected_view["reason"].lower()
    rejected_view = view["task_agents"][rejected_task.id]
    assert rejected_view["refused"] is True and rejected_view["xp"] == 0
    assert "refusée par sa vérification" in rejected_view["reason"]
    assert "rejected" in rejected_view["reason"]


def test_validated_task_counts_for_xp_and_level_but_not_profile_missions(home, store):
    _profile(home, "bob", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    for index in (1, 2):
        ticket = _ticket(store, f"Générer {index}", request_id=f"req_niveau_{index}")
        _record(store, home, "bob", ticket, ["software.generate"])
    before = equipe.build_team(home, store, now=now)["agents"][0]
    assert before["level"]["number"] == 2 and before["mission_count"] == 2
    assert before["tasks_validated"] == 2
    unvalidated_ticket = _ticket(store, "Tâche non validée hors fiche")
    _task(
        store, unvalidated_ticket, "software.generate", outputs={},
        params={"agent_id": "bob"},
    )
    unvalidated = equipe.build_team(home, store, now=now)["agents"][0]
    assert unvalidated["xp"] == before["xp"]
    assert unvalidated["tasks_validated"] == before["tasks_validated"] == 2
    assert unvalidated["level"] == before["level"]
    assert unvalidated["mission_count"] == before["mission_count"] == 2
    extra_ticket = _ticket(store, "Tâche validée hors fiche")
    _task(
        store, extra_ticket, "software.generate", outputs={"verified": True},
        params={"agent_id": "bob"},
    )
    after = equipe.build_team(home, store, now=now)["agents"][0]
    assert after["xp"] > before["xp"]
    assert after["tasks_validated"] == 3
    assert after["mission_count"] == before["mission_count"] == 2
    assert after["successful_missions"] == before["successful_missions"] == 2

    # La liste des missions de la fiche vient des MÊMES tâches que l'XP : elle voit aussi
    # les missions absentes de profile.missions et ses compteurs concordent avec le niveau.
    rows = {row["ticket_id"]: row for row in after["participations"]}
    assert extra_ticket.id in rows and unvalidated_ticket.id in rows
    assert rows[extra_ticket.id]["tasks_succeeded_validated"] == 1 and rows[extra_ticket.id]["tasks_requested"] == 1
    assert rows[extra_ticket.id]["xp"] > 0
    assert rows[unvalidated_ticket.id]["tasks_succeeded_validated"] == 0
    assert rows[unvalidated_ticket.id]["tasks_unvalidated"] == 1 and rows[unvalidated_ticket.id]["xp"] == 0
    assert rows[extra_ticket.id]["status"] == "failed" and rows[extra_ticket.id]["status_label"] == "non réussie"
    totals = after["participation_totals"]
    assert totals["listed"] == len(after["participations"]) == 4
    assert totals["tasks_validated_listed"] + totals["tasks_validated_without_mission"] == after["tasks_validated"] == 3
    assert sum(row["xp"] for row in after["participations"]) == after["xp"]


def test_rules_file_overrides_base_range_and_ignores_comments_and_retired_keys(home, store):
    _profile(home, "agent_image", ["media.image", "software.generate", "photo.scene"])
    folder = home / "equipe"
    folder.mkdir()
    (folder / "regles.json").write_text(json.dumps({
        "xp": {
            "_commentaires": {"base_max": "Base maximale de test."},
            "base_min": 5,
            "base_max": 10,
            "novelty_bonus": 0,
            "max_task_xp_per_ticket": 25,
            "difficulty_run_weight": 1.0,
            "difficulty_criterion_weight": 0,
            "difficulty_capability_weight": 0,
            "max_difficulty_bonus": 1.0,
            "partial_ticket_factor": 0.3,
            "unverified_factor": 0.1,
            "mission_bonus_per_criterion": 7,
            "repeat_decay": "invalide",
            "repeat_floor": 5,
            "cle_inconnue": 999,
        },
        "_commentaires": ["Note libre ignorée."],
    }), encoding="utf-8")
    now = datetime.now(UTC) + timedelta(seconds=2)
    verified_ticket = _ticket(store, "Demande vérifiée")
    _task(
        store, verified_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"},
    )
    unverified_ticket = _ticket(store, "Demande sans preuve")
    _task(
        store, unverified_ticket, "media.image",
        params={"agent_id": "agent_image"},
    )
    capped_ticket = _ticket(store, "Demande plafonnée")
    for capability in ("media.image", "software.generate", "photo.scene"):
        _task(
            store, capped_ticket, capability, outputs={"verified": True},
            params={"agent_id": "agent_image"}, title=f"Travail {capability}",
        )
    team = equipe.build_team(home, store, now=now)
    rules = team["rules"]["xp"]
    assert rules["base_min"] == 5 and rules["base_max"] == 10
    assert rules["max_task_xp_per_ticket"] == 25
    assert rules["novelty_bonus"] == 0
    assert "partial_ticket_factor" not in rules  # clé retirée, ignorée sans erreur
    assert "unverified_factor" not in rules  # clé retirée, ignorée sans erreur
    assert "mission_bonus_per_criterion" not in rules
    assert "cle_inconnue" not in rules
    assert "_commentaires" not in rules
    assert team["rules"]["xp_comments"]["base_max"] == "Base maximale de test."
    assert rules["repeat_decay"] == 0.7  # valeur invalide remplacée par le défaut
    assert rules["repeat_floor"] == 0.25
    agent = team["agents"][0]
    ledger = {
        entry["ticket_id"]: entry for entry in agent["xp_ledger"] if entry.get("kind") == "task"
    }
    assert ledger[verified_ticket.id]["points"] == 10  # base_max surcharge, difficulté au maximum
    assert ledger[unverified_ticket.id]["points"] == 0  # aucun validateur observable : pas de récompense
    assert ledger[unverified_ticket.id]["validated"] is False
    assert ledger[unverified_ticket.id]["counted"] is False
    capped_entries = [
        entry for entry in agent["xp_ledger"]
        if entry.get("kind") == "task" and entry.get("ticket_id") == capped_ticket.id
    ]
    assert len(capped_entries) == 3
    assert sum(entry["points"] for entry in capped_entries) == 25  # plafond surchargé
    assert any(
        term["label"] == "Plafond par mission atteint" and term["points"] < 0
        for entry in capped_entries for term in entry["terms"]
    )
    assert any(
        term["label"] == "Non validée"
        and "non validée : aucun validateur observé" in term["fact"].lower()
        for term in ledger[unverified_ticket.id]["terms"]
    )


def test_rules_file_overrides_mission_bonus_and_ignores_per_criterion(home, store):
    _profile(home, "alice", ["media.image"])
    folder = home / "equipe"
    folder.mkdir()
    (folder / "regles.json").write_text(json.dumps({
        "xp": {
            "mission_bonus": 50,
            "mission_bonus_per_criterion": 7,
            "max_criteria_counted": 2,
            "partial_ticket_factor": 0.1,  # ignorée sans erreur
        },
    }), encoding="utf-8")
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Mission réglée", request_id="req_bonus_rule", acceptance=["c1", "c2", "c3"])
    _mark_mission_succeeded(store, ticket, criteria=3)
    _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "alice"}, title="Image réglée",
    )
    team = equipe.build_team(home, store, now=now)
    rules = team["rules"]["xp"]
    assert rules["mission_bonus"] == 50
    assert "mission_bonus_per_criterion" not in rules  # clé retirée, ignorée sans erreur
    assert rules["max_criteria_counted"] == 2
    assert "partial_ticket_factor" not in rules
    agent = team["agents"][0]
    bonuses = [entry for entry in agent["xp_ledger"] if entry.get("kind") == "mission_bonus"]
    assert len(bonuses) == 1
    assert bonuses[0]["points"] == 50  # bonus fixe, aucun bonus par critère
    assert agent["xp"] == sum(entry["points"] for entry in agent["xp_ledger"])


def test_xp_detail_lists_terms_without_quest_word(home, store):
    _profile(home, "agent_image", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    scored_ticket = _ticket(store, "Cas noté", acceptance=["c1"])
    _mark_mission_succeeded(store, scored_ticket, criteria=1)
    _task(
        store, scored_ticket, "media.image", outputs={"verified": True, "score": 8},
        params={"agent_id": "agent_image"}, title="Cas noté",
    )
    repeated_ticket = _ticket(store, "Cas noté")
    _task(
        store, repeated_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, title="Cas noté",
    )
    refused_ticket = _ticket(store, "Cas refusé")
    _task(
        store, refused_ticket, "media.image", outputs={"verified": False},
        params={"agent_id": "agent_image"}, title="Cas refusé",
    )
    unverified_ticket = _ticket(store, "Cas sans contrôle")
    _task(
        store, unverified_ticket, "media.image",
        params={"agent_id": "agent_image"}, title="Cas sans contrôle",
    )
    team = equipe.build_team(home, store, now=now)
    agent = team["agents"][0]
    detail = json.dumps({
        "xp_ledger": agent["xp_ledger"],
        "xp_explanation": team["rules"]["explanation"]["xp"],
    }, ensure_ascii=False, indent=2)
    assert "quete" not in detail.lower() and "quête" not in detail.lower()
    assert isinstance(agent["xp"], int) and not isinstance(agent["xp"], bool)
    assert agent["xp"] == sum(entry["points"] for entry in agent["xp_ledger"])
    assert team["summary"]["xp_total"] == agent["xp"]
    assert any(entry.get("kind") == "mission_bonus" for entry in agent["xp_ledger"])
    all_labels = []
    for entry in agent["xp_ledger"]:
        assert {"kind", "ticket_id", "task_id", "capability", "points", "xp", "terms", "title", "recorded_at"} <= set(entry)
        assert all(isinstance(value, int) and not isinstance(value, bool) for value in (entry["xp"], entry["points"]))
        assert all(isinstance(term["points"], int) and not isinstance(term["points"], bool) for term in entry["terms"])
        assert entry["xp"] == entry["points"] == sum(term["points"] for term in entry["terms"])
        assert all({"label", "points", "fact"} <= set(term) for term in entry["terms"])
        all_labels.extend(term["label"].lower() for term in entry["terms"])
    joined = " ".join(all_labels)
    for fragment in ("base", "difficult", "qualit", "répétition", "nouveauté", "vérif", "refus", "bonus"):
        assert fragment in joined
    assert "mission" in team["rules"]["explanation"]["xp"].lower()


def test_ticket_task_agents_maps_success_failure_pending_and_old_tasks(home, store):
    _profile(home, "agent_image", ["media.image"])
    _profile(home, "agent_code", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Ticket en échec", success=False, request_id="req_tasks_map")
    ok_task = _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, title="Image réussie",
    )
    failed_task = _task(
        store, ticket, "media.image", status=TaskStatus.FAILED,
        params={"agent_id": "agent_image"}, title="Image échouée",
    )
    failed_task = failed_task.model_copy(update={"status_reason": "panne courte"})
    store.put(failed_task)
    refused_task = _task(
        store, ticket, "media.image", outputs={"verified": False},
        params={"agent_id": "agent_image"}, title="Image refusée",
    )
    old_task = _task(
        store, ticket, "software.generate", outputs={"verified": True},
        title="Code ancien sans agent_id",
    )
    pending_task = _task(
        store, ticket, "software.generate", status=TaskStatus.READY,
        title="Code à venir sans agent_id",
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    image_ledger = {entry["task_id"]: entry for entry in by_id["agent_image"]["xp_ledger"] if entry.get("kind") == "task"}
    code_ledger = {entry["task_id"]: entry for entry in by_id["agent_code"]["xp_ledger"] if entry.get("kind") == "task"}
    view = equipe.ticket_task_agents(home, store, ticket.id)
    tasks = view["task_agents"]

    ok = tasks[ok_task.id]
    assert ok["agent_id"] == "agent_image" and ok["agent_title"] == "Agent Image"
    image_identity = agent_profiles.agent_identity(agent_profiles.load_profile(home, "agent_image"))
    assert ok["agent_name"] == image_identity["name"] and ok["agent_role"] == "Agent Image"
    assert ok["profession_id"] in ("agent_image", "agent-image") and ok["attribution"] == "explicite"
    assert ok["status"] == "succeeded" and ok["xp"] == image_ledger[ok_task.id]["xp"] > 0
    assert ok["reward"]["points"] == ok["xp"] and ok["reward"]["terms"] == image_ledger[ok_task.id]["terms"]
    assert ok["reason"] is None and ok["mission_bonus"] is None

    failed = tasks[failed_task.id]
    assert failed["agent_id"] == "agent_image" and failed["status"] == "failed"
    assert failed["xp"] == 0 and failed["reward"] is None and failed["reason"] == "panne courte"

    refused = tasks[refused_task.id]
    assert refused["status"] == "succeeded" and refused["xp"] == 0 and refused["reward"] is None
    assert "refusée par sa vérification" in refused["reason"] and "verified=false" in refused["reason"]

    old = tasks[old_task.id]
    assert old["agent_id"] == "agent_code" and old["attribution"] == "par_capacite"
    assert old["status"] == "succeeded" and old["xp"] == code_ledger[old_task.id]["xp"] > 0
    assert old["reward"]["points"] == old["xp"]

    pending = tasks[pending_task.id]
    assert pending["agent_id"] == "agent_code" and pending["attribution"] == "par_capacite"
    assert pending["status"] == "ready" and pending["xp"] is None
    assert pending["reward"] is None and pending["reason"] is None
    assert view["bonus_by_agent"] == {}

    participants = {row["agent_id"]: row for row in view["participants"]}
    task_xp_total = sum(
        entry["xp"] for entry in tasks.values()
        if entry["agent_id"] == "agent_image" and entry["xp"] is not None
    )
    assert participants["agent_image"]["task_xp_total"] == task_xp_total
    assert participants["agent_image"]["total"] == by_id["agent_image"]["xp"]


def test_review_expert_tasks_go_to_their_domain_expert_for_xp_and_level_not_judge(home, store):
    _profile(
        home, "agent_inspection_visuelle_juge",
        ["review.expert", "review.panel", "review.verdict", "review.visual_compare"],
    )
    personnages = agent_roster.ensure_expert(home, "Expert en conception de personnages", "cohérence")
    anatomie = agent_roster.ensure_expert(home, "Expert en anatomie", "membres")
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Mission experts", success=False, request_id="req_experts_domaine")
    old_task = _task(
        store, ticket, "review.expert",
        outputs={"summary": "ok", "items": [], "approved": True},
        params={"expert": {"name": "Conception de personnages", "focus": "cohérence"}},
        title="Avis personnages",
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    expert = by_id[personnages["agent_id"]]
    judge = by_id["agent_inspection_visuelle_juge"]
    assert expert["agent_name"] == agent_profiles.agent_identity(personnages)["name"]
    assert expert["agent_role"] == "Expert en conception de personnages"
    assert expert["xp"] > 0 and expert["tasks_validated"] == 1
    assert expert["level"]["number"] >= 2
    assert judge["xp"] == 0 and judge["tasks_validated"] == 0
    assert by_id[anatomie["agent_id"]]["xp"] == 0

    view = equipe.ticket_task_agents(home, store, ticket.id)
    entry = view["task_agents"][old_task.id]
    assert entry["agent_id"] == personnages["agent_id"]
    assert entry["agent_name"] == expert["agent_name"]
    assert entry["agent_role"] == "Expert en conception de personnages"
    assert entry["attribution"] == "par_domaine"
    assert entry["xp"] > 0
    assert all(row["agent_id"] != "agent_inspection_visuelle_juge" for row in view["participants"])


def test_fusion_experts_credite_les_taches_des_alias_au_canonique_sans_modifier_params(home, store):
    canonical = agent_roster.ensure_expert(home, "Expert en conception de personnages", "cohérence")
    duplicate = agent_profiles.create_initial(
        home, "agent_expert_character", profession_id="expert-artiste-character-design",
        title="Artiste Character Design", mandate="Donner un avis.",
        specialties=["artiste-character-design"], required_capabilities=["review.expert"],
        gaps=["aucune maîtrise déclarée"], expert_domain="artiste-character-design",
    )
    for path in (home / "agent_profiles" / duplicate["agent_id"]).glob("v*.json"):
        document = json.loads(path.read_text(encoding="utf-8"))
        document["created_at"] = "2030-01-01T00:00:00+00:00"
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    merges = agent_roster.merge_expert_profiles(home, apply=True)
    assert len(merges) == 1
    assert merges[0]["canonical_id"] == canonical["agent_id"]
    canonical_after = agent_profiles.load_profile(home, canonical["agent_id"])
    assert "Artiste Character Design" in canonical_after["aliases"]
    duplicate_after = agent_profiles.load_profile(home, duplicate["agent_id"])
    assert duplicate_after["status"] == "retire"
    assert duplicate_after["change"]["kind"] == "merged_into"

    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Mission alias experts", success=False, request_id="req_alias_xp")
    alias_task = _task(
        store, ticket, "review.expert",
        outputs={"summary": "ok", "items": [], "approved": True},
        params={"expert": {"name": "Artiste Character Design", "focus": "cohérence"}},
        title="Avis ancien alias",
    )
    explicit_task = _task(
        store, ticket, "review.expert",
        outputs={"summary": "ok", "items": [], "approved": True},
        params={
            "agent_id": duplicate["agent_id"],
            "expert": {"name": "Artiste Character Design", "focus": "cohérence"},
        },
        title="Avis explicitement doublon",
    )
    params_before = {
        task.id: dict(task.params) for task in store.find(Task, ticket_id=ticket.id)
    }
    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    assert duplicate["agent_id"] not in by_id
    expert = by_id[canonical["agent_id"]]
    assert expert["xp"] > 0 and expert["tasks_validated"] == 2
    expert_task_ids = {
        entry.get("task_id") for entry in expert["xp_ledger"] if entry.get("kind") == "task"
    }
    assert {alias_task.id, explicit_task.id} <= expert_task_ids
    assert {
        task.id: dict(task.params) for task in store.find(Task, ticket_id=ticket.id)
    } == params_before
    view = equipe.ticket_task_agents(home, store, ticket.id)
    for task in (alias_task, explicit_task):
        entry = view["task_agents"][task.id]
        assert entry["agent_id"] == canonical["agent_id"]
        assert entry["xp"] > 0
    assert view["task_agents"][alias_task.id]["attribution"] == "par_domaine"
    assert all(row["agent_id"] != duplicate["agent_id"] for row in view["participants"])


def test_old_review_expert_without_sheet_states_role_and_to_create_without_inventing_agent(home, store):
    _profile(
        home, "agent_inspection_visuelle_juge",
        ["review.expert", "review.panel", "review.verdict"],
    )
    ticket = _ticket(store, "Mission sans fiche expert", success=False, request_id="req_no_expert_sheet")
    old_task = _task(
        store, ticket, "review.expert",
        outputs={"summary": "ok", "items": []},
        params={"expert": {"name": "Expert en histoire de l'art", "focus": "analyse"}},
        title="Avis histoire de l'art",
    )
    before = {profile["agent_id"] for profile in agent_profiles.list_profiles(home)}
    view = equipe.ticket_task_agents(home, store, ticket.id)
    entry = view["task_agents"][old_task.id]
    assert entry["agent_id"] is None
    assert entry["expert_profile_missing"] is True
    assert entry["agent_role"] == "Expert en histoire de l'art"
    assert entry["agent_note"] == "fiche d'expert à créer"
    assert entry["attribution"] == "aucun"
    assert {profile["agent_id"] for profile in agent_profiles.list_profiles(home)} == before
    assert view["participants"] == []


def test_ticket_task_agents_sum_with_mission_bonus_equals_agent_ledger(home, store):
    _profile(home, "alice", ["media.image", "software.generate"])
    _profile(home, "bob", ["media.image"])
    _profile(home, "charlie", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(
        store, "Mission réussie récompensée", request_id="req_ticket_agents_bonus",
        acceptance=["c1", "c2", "c3"],
    )
    _mark_mission_succeeded(store, ticket, criteria=3)
    alice_image = _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "alice"}, title="Image Alice",
    )
    alice_code = _task(
        store, ticket, "software.generate", outputs={"verified": True},
        params={"agent_id": "alice"}, title="Code Alice",
    )
    bob_image = _task(
        store, ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "bob"}, title="Image Bob",
    )
    alice_image = alice_image.model_copy(update={"created_at": now - timedelta(seconds=5)})
    alice_code = alice_code.model_copy(update={"created_at": now - timedelta(seconds=4)})
    store.put(alice_image)
    store.put(alice_code)

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}
    view = equipe.ticket_task_agents(home, store, ticket.id)
    expected_bonus = 100
    assert view["bonus_by_agent"]["alice"]["points"] == expected_bonus
    assert view["bonus_by_agent"]["bob"]["points"] == expected_bonus
    assert "charlie" not in view["bonus_by_agent"]

    assert view["task_agents"][alice_image.id]["mission_bonus"] is None
    assert view["task_agents"][alice_code.id]["mission_bonus"]["points"] == expected_bonus
    assert view["task_agents"][bob_image.id]["mission_bonus"]["points"] == expected_bonus

    participants = {row["agent_id"]: row for row in view["participants"]}
    assert set(participants) == {"alice", "bob"}
    for agent_id, own_tasks in (("alice", [alice_image, alice_code]), ("bob", [bob_image])):
        row = participants[agent_id]
        task_total = sum(view["task_agents"][task.id]["xp"] for task in own_tasks)
        assert row["task_xp_total"] == task_total
        assert row["mission_bonus"] == expected_bonus
        assert row["total"] == task_total + expected_bonus
        ledger = by_id[agent_id]["xp_ledger"]
        ledger_ticket_total = sum(
            entry["points"] for entry in ledger if entry["ticket_id"] == ticket.id
        )
        assert row["total"] == ledger_ticket_total
        assert row["total"] == by_id[agent_id]["xp"]


def test_xp_new_scale_is_integer_with_bounded_base_and_term_sum(home, store):
    _profile(home, "agent_image", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    simple_ticket = _ticket(store, "Tâche simple notée")
    simple_task = _task(
        store, simple_ticket, "media.image", outputs={"verified": True, "score": 80},
        params={"agent_id": "agent_image"}, title="Image simple",
    )
    hard_ticket = _ticket(store, "Tâche difficile")
    hard_task = _task(
        store, hard_ticket, "media.image", outputs={"verified": True},
        params={"agent_id": "agent_image"}, title="Image difficile", attempts=8,
    )
    team = equipe.build_team(home, store, now=now)
    agent = team["agents"][0]
    ledger = {entry["task_id"]: entry for entry in agent["xp_ledger"]}
    simple, hard = ledger[simple_task.id], ledger[hard_task.id]
    for entry in (simple, hard):
        assert isinstance(entry["points"], int) and isinstance(entry["xp"], int)
        assert all(isinstance(term["points"], int) for term in entry["terms"])
        assert entry["points"] == entry["xp"] == sum(term["points"] for term in entry["terms"])
        base_term = next(
            term for term in entry["terms"] if term["label"].startswith("Base (difficulté mesurée ")
        )
        assert 5 <= base_term["points"] <= 20
    simple_base = next(term for term in simple["terms"] if term["label"].startswith("Base "))
    hard_base = next(term for term in hard["terms"] if term["label"].startswith("Base "))
    assert hard_base["points"] > simple_base["points"]
    quality = next(term for term in simple["terms"] if term["label"] == "Qualité")
    assert quality["points"] < 0  # score 80 -> facteur 0.90, affiché en entier
    assert isinstance(agent["xp"], int) and agent["xp"] == sum(entry["points"] for entry in agent["xp_ledger"])
    assert isinstance(team["summary"]["xp_total"], int) and team["summary"]["xp_total"] == agent["xp"]
    view = equipe.ticket_task_agents(home, store, simple_ticket.id)
    participant = view["participants"][0]
    assert isinstance(participant["task_xp_total"], int)
    assert isinstance(participant["mission_bonus"], int)
    assert isinstance(participant["total"], int)
    assert isinstance(view["task_agents"][simple_task.id]["xp"], int)


def test_xp_repeat_floor_never_drops_a_verified_task_below_one(home, store):
    _profile(home, "agent_image", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    base_time = now - timedelta(seconds=60)
    tasks = []
    for _index in range(16):
        ticket = _ticket(store, "Cas répété")
        tasks.append(_task(
            store, ticket, "media.image", outputs={"verified": True, "score": 0},
            params={"agent_id": "agent_image"}, title="Cas répété",
            created_at=base_time + timedelta(seconds=_index),
        ))
    agent = equipe.build_team(home, store, now=now)["agents"][0]
    ledger = {entry["task_id"]: entry for entry in agent["xp_ledger"]}
    repeated = ledger[tasks[-1].id]
    assert repeated["repeat_count"] >= 10
    assert repeated["points"] >= 1 and repeated["points"] == repeated["xp"]
    for task in tasks:
        entry = ledger[task.id]
        assert entry["points"] >= 1 and entry["points"] == entry["xp"]
        assert entry["points"] == sum(term["points"] for term in entry["terms"])
    repeat_terms = [term for term in repeated["terms"] if term["label"] == "Répétition"]
    assert repeat_terms and repeat_terms[0]["points"] <= 0
    assert isinstance(agent["xp"], int) and agent["xp"] == sum(entry["points"] for entry in agent["xp_ledger"])


def test_xp_ticket_cap_credits_partially_then_zero_and_mission_bonus_stays_outside(home, store):
    _profile(home, "agent_image", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    ticket = _ticket(store, "Mission plafonnée", request_id="req_cap_ticket", acceptance=["c1"])
    base_time = now - timedelta(seconds=60)
    for index in range(30):
        _task(
            store, ticket, "media.image",
            outputs={"verified": True, "score": 80} if index == 0 else {"verified": True},
            params={"agent_id": "agent_image"}, title=f"Image plafonnée {index}",
            created_at=base_time + timedelta(seconds=index),
        )
    _mark_mission_succeeded(store, ticket, criteria=1)
    team = equipe.build_team(home, store, now=now)
    agent = team["agents"][0]
    task_entries = [
        entry for entry in agent["xp_ledger"]
        if entry.get("kind") == "task" and entry.get("ticket_id") == ticket.id
    ]
    assert len(task_entries) == 30
    assert sum(entry["points"] for entry in task_entries) == 60
    for entry in task_entries:
        assert isinstance(entry["points"], int) and entry["points"] == entry["xp"]
        assert entry["points"] == sum(term["points"] for term in entry["terms"])
        assert all(term["label"] != "Plafond par mission atteint" or term["points"] <= 0 for term in entry["terms"])
    capped = [entry for entry in task_entries if any(
        term["label"] == "Plafond par mission atteint" for term in entry["terms"]
    )]
    zero_entries = [entry for entry in task_entries if entry["points"] == 0]
    assert capped and zero_entries
    assert any(0 < entry["points"] < 8 for entry in capped)
    assert all(
        any(term["label"] == "Plafond par mission atteint" and term["points"] < 0 for term in entry["terms"])
        for entry in zero_entries
    )
    assert all(entry.get("reason") for entry in capped)
    bonuses = [entry for entry in agent["xp_ledger"] if entry.get("kind") == "mission_bonus"]
    assert len(bonuses) == 1 and bonuses[0]["points"] == 100
    assert isinstance(agent["xp"], int) and agent["xp"] == 60 + 100
    view = equipe.ticket_task_agents(home, store, ticket.id)
    participant = next(row for row in view["participants"] if row["agent_id"] == "agent_image")
    assert participant["task_xp_total"] == 60
    assert participant["mission_bonus"] == 100
    assert participant["total"] == 160
    assert isinstance(participant["task_xp_total"], int)
    assert isinstance(participant["mission_bonus"], int)
    assert isinstance(participant["total"], int)


def test_task_requires_an_observable_validator_for_xp_and_level(home, store):
    _profile(home, "a_unvalidated", ["media.image"])
    _profile(home, "a_validated", ["media.image"])
    _profile(home, "a_refused", ["media.image"])
    _profile(home, "a_review", ["review.verdict"])
    _profile(home, "a_delivery", ["deliver.package"])
    _profile(home, "a_artifact", ["media.image"])
    _profile(home, "a_sibling", ["media.image", "software.test"])
    now = datetime.now(UTC) + timedelta(seconds=2)

    t_unvalidated = _ticket(store, "Sans validateur")
    task_unvalidated = _task(
        store, t_unvalidated, "media.image", outputs={},
        params={"agent_id": "a_unvalidated"}, title="Image sans contrôle",
    )
    t_validated = _ticket(store, "Avec validateur")
    task_validated = _task(
        store, t_validated, "media.image", outputs={"verified": True},
        params={"agent_id": "a_validated"}, title="Image validée",
    )
    t_refused = _ticket(store, "Refusée")
    task_refused = _task(
        store, t_refused, "media.image", outputs={"verified": False},
        params={"agent_id": "a_refused"}, title="Image refusée",
    )
    t_review = _ticket(store, "Jugement")
    task_review = _task(
        store, t_review, "review.verdict",
        outputs={"decision": "accepted", "upheld": [], "round": 1},
        params={"agent_id": "a_review"}, title="Juge la tâche",
    )
    t_delivery = _ticket(store, "Livraison")
    task_delivery = _task(
        store, t_delivery, "deliver.package", outputs={},
        params={"agent_id": "a_delivery"}, title="Paquet livré",
    )
    t_artifact = _ticket(store, "Artefact validé")
    task_artifact = _task(
        store, t_artifact, "media.image", outputs={},
        params={"agent_id": "a_artifact"}, title="Image avec artefact validé",
    )
    _artifact(store, t_artifact, task_artifact, "image.png", "validated")
    t_sibling = _ticket(store, "Test du travail")
    task_sibling_image = _task(
        store, t_sibling, "media.image", outputs={},
        params={"agent_id": "a_sibling"}, title="Image testée par un test",
    )
    task_sibling_test = _task(
        store, t_sibling, "software.test", outputs={"passed": True},
        params={"agent_id": "a_sibling"}, title="Lancer les tests",
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}

    def ledger(agent_id):
        return {
            entry["task_id"]: entry for entry in by_id[agent_id]["xp_ledger"]
            if entry.get("kind") == "task"
        }

    unvalidated_agent = by_id["a_unvalidated"]
    entry = ledger("a_unvalidated")[task_unvalidated.id]
    assert unvalidated_agent["xp"] == 0
    assert unvalidated_agent["tasks_validated"] == 0 and unvalidated_agent["level"]["number"] == 1
    assert entry["validated"] is False and entry["counted"] is False
    assert "aucun validateur observé" in entry["validator"]
    assert entry["points"] == 0
    assert any(
        "non validée : aucun validateur observé" in term["fact"].lower()
        for term in entry["terms"]
    )

    validated_agent = by_id["a_validated"]
    entry = ledger("a_validated")[task_validated.id]
    assert validated_agent["xp"] > 0 and validated_agent["tasks_validated"] == 1
    assert validated_agent["level"]["number"] == 2
    assert entry["validated"] is True and entry["counted"] is True and entry["points"] > 0
    assert "verified=true" in entry["validator"]

    refused_agent = by_id["a_refused"]
    entry = ledger("a_refused")[task_refused.id]
    assert refused_agent["xp"] == 0 and refused_agent["tasks_validated"] == 0
    assert refused_agent["level"]["number"] == 1
    assert entry["refused"] is True and entry["validated"] is False and entry["counted"] is False
    assert "refusée" in entry["validator"]
    assert "refusée par sa vérification" in entry["terms"][0]["fact"].lower()

    review_entry = ledger("a_review")[task_review.id]
    assert by_id["a_review"]["xp"] > 0 and by_id["a_review"]["tasks_validated"] == 1
    assert review_entry["validated"] is True and review_entry["counted"] is True
    assert "review.verdict" in review_entry["validator"] and "validatrice" in review_entry["validator"]

    delivery_entry = ledger("a_delivery")[task_delivery.id]
    assert by_id["a_delivery"]["xp"] > 0
    assert delivery_entry["validated"] is True and delivery_entry["counted"] is True
    assert "deliver.package" in delivery_entry["validator"]

    artifact_entry = ledger("a_artifact")[task_artifact.id]
    assert by_id["a_artifact"]["xp"] > 0
    assert artifact_entry["validated"] is True and artifact_entry["counted"] is True
    assert "artefact" in artifact_entry["validator"] and "validated" in artifact_entry["validator"]

    sibling_entries = ledger("a_sibling")
    assert by_id["a_sibling"]["xp"] > 0 and by_id["a_sibling"]["tasks_validated"] == 2
    assert sibling_entries[task_sibling_image.id]["validated"] is True
    assert "test ou vérification" in sibling_entries[task_sibling_image.id]["validator"]
    assert sibling_entries[task_sibling_test.id]["validated"] is True


def _level_tasks(store, agent_id, count, *, acceptance=4, outputs=None, prefix="Tâche"):
    base_time = datetime.now(UTC) - timedelta(seconds=120)
    tickets = []
    tasks = []
    for index in range(count):
        title = f"{prefix} {agent_id} {index}"
        ticket = _ticket(
            store, title, request_id=f"req_{agent_id}_{prefix}_{index}",
            acceptance=[f"c{position}" for position in range(acceptance)],
        )
        task = _task(
            store, ticket, "media.image",
            outputs=outputs if outputs is not None else {"verified": True},
            params={"agent_id": agent_id}, title=title,
            created_at=base_time + timedelta(seconds=len(tasks)),
        )
        tickets.append(ticket)
        tasks.append(task)
    return tickets, tasks


def test_levels_require_validated_tasks_points_and_successful_missions(home, store):
    old_created = datetime(2025, 1, 1, tzinfo=UTC)
    _profile(home, "un", ["media.image"], created_at=old_created)
    _profile(home, "cinq", ["media.image"])
    _profile(home, "dix", ["media.image"])
    _profile(home, "vingt_sans_mission", ["media.image"])
    _profile(home, "vingt_avec_mission", ["media.image"])
    _profile(home, "mission_sans_tache", ["media.image"])
    _profile(home, "points_insuffisants", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)

    _level_tasks(store, "un", 1)
    _level_tasks(store, "cinq", 5)
    _level_tasks(store, "dix", 10)
    _level_tasks(store, "vingt_sans_mission", 20, acceptance=6)
    tickets_avec_mission, _tasks = _level_tasks(store, "vingt_avec_mission", 20, acceptance=6)
    _mark_mission_succeeded(store, tickets_avec_mission[0], criteria=6)

    # Une mission réussie suppose un verdict accepté qui valide ses tâches : « mission réussie sans tâche validée »
    # n'existe donc pas. Ici : une tâche réussie sans aucun validateur, dans une mission non réussie.
    mission_ticket = _ticket(store, "Tâche sans validateur", request_id="req_mission_sans_tache_err")
    _task(
        store, mission_ticket, "media.image", outputs={},
        params={"agent_id": "mission_sans_tache"}, title="Tâche non validée",
    )

    _level_tasks(
        store, "points_insuffisants", 5, acceptance=0,
        outputs={"verified": True, "score": 0}, prefix="Tâche faible",
    )

    team = equipe.build_team(home, store, now=now)
    by_id = {agent["agent_id"]: agent for agent in team["agents"]}

    un = by_id["un"]
    assert un["level"]["number"] == 2 and un["level"]["label"] == "Opérationnel"
    assert un["team_status"] == "sous_utilise"  # le niveau ne dépend pas du statut d'équipe
    assert un["level"]["next"]["number"] == 3
    requirements = {item["key"]: item for item in un["level"]["next"]["requirements"]}
    assert set(requirements) == {"min_tasks", "min_points", "min_missions"}
    assert requirements["min_tasks"]["value"] == 1 and requirements["min_tasks"]["threshold"] == 5
    assert requirements["min_points"]["value"] == un["xp"]
    assert requirements["min_points"]["threshold"] == 40
    assert requirements["min_missions"]["value"] == 0 and requirements["min_missions"]["threshold"] == 0

    cinq = by_id["cinq"]
    assert cinq["tasks_validated"] == 5 and cinq["level"]["number"] == 3

    dix = by_id["dix"]
    assert dix["tasks_validated"] == 10 and dix["xp"] >= 100 and dix["level"]["number"] == 4

    vingt = by_id["vingt_sans_mission"]
    assert vingt["tasks_validated"] == 20 and vingt["xp"] >= 250
    assert vingt["missions_participated"] == 0 and vingt["level"]["number"] == 4
    assert vingt["level"]["next"]["number"] == 5
    vingt_reqs = {item["key"]: item for item in vingt["level"]["next"]["requirements"]}
    assert vingt_reqs["min_tasks"]["met"] is True
    assert vingt_reqs["min_points"]["met"] is True
    assert vingt_reqs["min_missions"]["met"] is False
    assert vingt_reqs["min_missions"]["missing"] == 1

    avec_mission = by_id["vingt_avec_mission"]
    assert avec_mission["tasks_validated"] == 20 and avec_mission["missions_participated"] == 1
    assert avec_mission["xp"] >= 250 and avec_mission["level"]["number"] == 5

    sans_tache = by_id["mission_sans_tache"]
    assert sans_tache["xp"] == 0 and sans_tache["tasks_validated"] == 0
    assert sans_tache["missions_participated"] == 0 and sans_tache["level"]["number"] == 1
    assert not any(
        entry.get("kind") == "mission_bonus" for entry in sans_tache["xp_ledger"]
    )

    faible = by_id["points_insuffisants"]
    assert faible["tasks_validated"] == 5 and faible["xp"] < 40
    assert faible["level"]["number"] == 2
    faible_reqs = {item["key"]: item for item in faible["level"]["next"]["requirements"]}
    assert faible_reqs["min_tasks"]["met"] is True
    assert faible_reqs["min_points"]["met"] is False and faible_reqs["min_points"]["missing"] > 0

    maturity = dix["level"]["maturity"]
    assert maturity["information_seule"] is True
    assert maturity["mastered_skills"] == dix["mastered_skills"]
    assert maturity["successful_missions"] == dix["successful_missions"]
    assert "reliability" in maturity and "basis" in maturity
    assert any(item["label"] == "Compétences maîtrisées" for item in dix["level"]["basis"])


def test_rules_file_overrides_levels_and_invalid_values_fall_back(home, store):
    _profile(home, "alice", ["media.image"])
    folder = home / "equipe"
    folder.mkdir()
    (folder / "regles.json").write_text(json.dumps({
        "_commentaires": {"levels": "Paliers surchargés pour le test."},
        "levels": [
            {"level": 1, "label": "Départ", "min_tasks": 0, "min_points": 0, "min_missions": 0},
            {"level": 2, "label": "Test", "min_tasks": 2, "min_points": 10, "min_missions": 0},
            {"level": 3, "label": "Haut", "min_tasks": 4, "min_points": 1000, "min_missions": 0},
        ],
    }), encoding="utf-8")
    now = datetime.now(UTC) + timedelta(seconds=2)
    _level_tasks(store, "alice", 1, acceptance=4)
    team = equipe.build_team(home, store, now=now)
    assert team["agents"][0]["level"]["number"] == 1
    assert team["rules"]["levels"][1]["label"] == "Test"
    assert team["rules"]["levels"][1]["min_tasks"] == 2
    assert team["rules"]["xp_comments"]["levels"] == "Paliers surchargés pour le test."
    _level_tasks(store, "alice", 1, acceptance=4, prefix="Deuxième")
    team = equipe.build_team(home, store, now=now)
    assert team["agents"][0]["level"]["number"] == 2
    assert team["agents"][0]["level"]["label"] == "Test"
    assert team["rules"]["levels"][2]["min_points"] == 1000

    (folder / "regles.json").write_text(json.dumps({
        "levels": [
            {"level": 1, "label": "Départ", "min_tasks": 0, "min_points": 0, "min_missions": 0},
            {"level": 2, "label": "", "min_tasks": -3, "min_points": "abc", "min_missions": -1},
        ],
    }), encoding="utf-8")
    rules = equipe.build_team(home, store, now=now)["rules"]["levels"]
    assert rules[1]["label"] == "Opérationnel"
    assert rules[1]["min_tasks"] == 1 and rules[1]["min_points"] == 5 and rules[1]["min_missions"] == 0

    (folder / "regles.json").write_text(json.dumps({"levels": ["invalide"]}), encoding="utf-8")
    fallback = equipe.build_team(home, store, now=now)["rules"]["levels"]
    assert len(fallback) == 10 and fallback[-1]["label"] == "Émérite"


def _record_existing_tasks(home, agent_id, ticket, tasks, success):
    criteria = [{"id": "c1", "status": "satisfied" if success else "unsatisfied", "required": True}]
    return agent_profiles.record_mission(home, agent_id, {
        "ticket_id": ticket.id, "title": ticket.title, "request_id": ticket.request_id,
        "ticket_status": str(ticket.status),
        "criteria": criteria, "criteria_all_satisfied": success, "review_blocks": [],
        "gaps": [], "tasks": [
            {
                "id": task.id, "title": task.title, "capability": task.capability,
                "params": task.params, "status": str(task.status), "skills": [],
            }
            for task in tasks
        ],
        "evidence_ids": [], "artifact_ids": [],
    })


def test_agent_missions_expose_validated_over_requested_tasks(home, store):
    pass

    _profile(home, "alice", ["media.image"])
    now = datetime.now(UTC) + timedelta(seconds=2)

    failed_ticket = _ticket(store, "Mission ratée", success=False, request_id="req_mission_ratee")
    failed_tasks = []
    for index in range(3):
        failed_tasks.append(_task(
            store, failed_ticket, "media.image", outputs={"verified": True},
            params={"agent_id": "alice"}, title=f"Image validée {index}",
        ))
    failed_tasks.append(_task(
        store, failed_ticket, "media.image", outputs={},
        params={"agent_id": "alice"}, title="Image réussie non validée",
    ))
    failed_tasks.append(_task(
        store, failed_ticket, "media.image", status=TaskStatus.FAILED,
        params={"agent_id": "alice"}, title="Image échouée",
    ))
    _record_existing_tasks(home, "alice", failed_ticket, failed_tasks, False)

    success_ticket = _ticket(
        store, "Mission réussie", request_id="req_mission_reussie", acceptance=["c1"],
    )
    success_tasks = [
        _task(
            store, success_ticket, "media.image", outputs={"verified": True},
            params={"agent_id": "alice"}, title=f"Image finale {index}",
        )
        for index in range(5)
    ]
    _mark_mission_succeeded(store, success_ticket, criteria=1)
    _record_existing_tasks(home, "alice", success_ticket, success_tasks, True)

    agent = equipe.agent_detail(home, store, "alice", now=now)["agent"]
    missions = {mission["ticket_id"]: mission for mission in agent["missions"]}
    failed_mission = missions[failed_ticket.id]
    assert failed_mission["success"] is False  # la mission ratée reste listée telle quelle
    assert failed_mission["tasks_requested"] == 5
    assert failed_mission["tasks_succeeded_validated"] == 3
    assert failed_mission["tasks_unvalidated"] == 1
    success_mission = missions[success_ticket.id]
    assert success_mission["success"] is True
    assert success_mission["tasks_requested"] == 5
    assert success_mission["tasks_succeeded_validated"] == 5
    assert success_mission["tasks_unvalidated"] == 0

    team_js = (
        Path(__file__).resolve().parent.parent / "src" / "usine" / "static" / "equipe.js"
    ).read_text(encoding="utf-8")
    assert "Tâches réussies / demandées" in team_js
    assert "tasks_succeeded_validated" in team_js and "tasks_requested" in team_js
    assert "tâche(s) réussie(s) mais non validée(s) : non comptée(s)" in team_js


def test_validator_coverage_classifies_registry_capabilities_and_counts_real_tasks(home, store):
    registry = Registry(store)
    registry.register(_manifest_with_dependencies("test.image", [("media.image", [])]))
    registry.register(_manifest_with_dependencies("test.scene", [("photo.scene", [])]))
    registry.register(_manifest_with_dependencies("test.tester", [("software.test", [])]))
    registry.register(_manifest_with_dependencies("test.judge", [("review.verdict", [])]))
    registry.register(_manifest_with_dependencies("test.packager", [("deliver.package", [])]))

    t_validated = _ticket(store, "Image validée")
    _task(store, t_validated, "media.image", outputs={"verified": True})
    t_unvalidated = _ticket(store, "Image non validée")
    _task(store, t_unvalidated, "media.image", outputs={})
    t_test = _ticket(store, "Test")
    _task(store, t_test, "software.test", outputs={"passed": True})
    t_review = _ticket(store, "Jugement")
    _task(
        store, t_review, "review.verdict",
        outputs={"decision": "accepted", "upheld": [], "round": 1},
    )
    t_deliver = _ticket(store, "Livraison")
    _task(store, t_deliver, "deliver.package", outputs={})

    rows = equipe.validator_coverage(home, store, registry=registry)
    assert isinstance(rows, list)
    by_capability = {row["capability"]: row for row in rows}
    assert set(by_capability) == {
        "media.image", "photo.scene", "software.test", "review.verdict", "deliver.package",
    }
    assert by_capability["review.verdict"]["classification"] == "revue_juge"
    assert by_capability["software.test"]["classification"] == "test_ou_controle_integre"
    assert by_capability["deliver.package"]["classification"] == "verification_de_livraison"
    assert by_capability["media.image"]["classification"] == "aucun_validateur"
    assert by_capability["photo.scene"]["classification"] == "aucun_validateur"
    assert by_capability["media.image"]["tasks_succeeded"] == 2
    assert by_capability["media.image"]["tasks_validated"] == 1
    assert by_capability["media.image"]["tasks_unvalidated"] == 1
    assert by_capability["photo.scene"]["tasks_succeeded"] == 0
    assert by_capability["photo.scene"]["tasks_validated"] == 0
    assert by_capability["photo.scene"]["tasks_unvalidated"] == 0
    for capability in ("software.test", "review.verdict", "deliver.package"):
        assert by_capability[capability]["tasks_succeeded"] == 1
        assert by_capability[capability]["tasks_validated"] == 1
        assert by_capability[capability]["tasks_unvalidated"] == 0


def test_activity_state_comes_from_real_task_status_not_from_planned_tasks(home, store):
    _profile(home, "bob", ["software.generate"])
    now = datetime.now(UTC) + timedelta(seconds=2)
    # une mission active avec seulement des tâches à venir : en attente, jamais « au travail »
    queued = Ticket(title="Mission future", status=TicketStatus.ACTIVE)
    store.put(queued)
    _task(store, queued, "software.generate", status=TaskStatus.READY, params={"agent_id": "bob"}, title="Écrire")
    waiting = equipe.build_team(home, store, now=now)["agents"][0]
    assert waiting["team_status"] == "en_attente" and waiting["state"] == "en_attente"
    assert waiting["current_mission"] is None
    assert waiting["next_mission"]["title"] == "Mission future" and waiting["next_mission"]["task_title"] == "Écrire"
    assert "En attente" in waiting["status_reason"] and "au travail" not in waiting["status_reason"].lower()

    # une mission en pause ne met personne en attente
    paused = Ticket(title="Mission en pause", status=TicketStatus.PAUSED)
    store.put(paused)
    store.put(Task(ticket_id=queued.id, title="x", capability="software.generate", status=TaskStatus.SUCCEEDED))
    other = _profile(home, "alice", ["software.generate"])
    _task(store, paused, "software.generate", status=TaskStatus.PENDING, params={"agent_id": "alice"})
    alice = next(a for a in equipe.build_team(home, store, now=now)["agents"] if a["agent_id"] == "alice")
    assert alice["team_status"] != "en_attente" and alice["next_mission"] is None and other

    # une tâche réellement running : au travail, avec la tâche citée
    live = Ticket(title="Mission en production", status=TicketStatus.ACTIVE)
    store.put(live)
    _task(store, live, "software.generate", status=TaskStatus.RUNNING, params={"agent_id": "bob"}, title="Planche turnaround")
    team = equipe.build_team(home, store, now=now)
    bob = next(a for a in team["agents"] if a["agent_id"] == "bob")
    assert bob["team_status"] == "actif" and bob["state"] == "en_mission" and bob["state_label"] == "Au travail"
    assert bob["current_mission"]["task_title"] == "Planche turnaround" and bob["current_mission"]["title"] == "Mission en production"
    assert team["summary"]["active"] == 1 and team["summary"]["waiting"] == 0


def test_failed_last_mission_is_not_an_activity_state_but_its_reason_is_exposed(home, store):
    _profile(home, "bob", ["software.generate"])
    ticket = _ticket(store, "Mission ratée", success=False, request_id="req_ratee")
    _record(store, home, "bob", ticket, ["software.generate"], success=False)
    agent = equipe.build_team(home, store, now=datetime.now(UTC) + timedelta(seconds=2))["agents"][0]
    assert agent["state"] != "en_difficulte" and agent["state_label"] != "En difficulté"
    assert agent["team_status"] in ("disponible", "sous_utilise")
    issue = agent["last_mission_issue"]
    assert issue["ticket_id"] == ticket.id and "non réussie" in issue["text"] and "Mission ratée" in issue["text"]


def test_cached_team_is_served_immediately_then_refreshed_without_changing_the_result(home, store, monkeypatch):
    _profile(home, "bob", ["software.generate"])
    calls = {"n": 0}
    real = equipe._build_all

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(equipe, "_build_all", counting)
    equipe.invalidate_cache()
    first = equipe.build_all_cached(home, store, ttl=60)
    second = equipe.build_all_cached(home, store, ttl=60)
    assert calls["n"] == 1 and second["cache"]["stale"] is False
    assert {k: v for k, v in first.items() if k != "cache"} == {k: v for k, v in second.items() if k != "cache"}
    # périmée mais récente : servie tout de suite (le recalcul part en arrière-plan)
    stale = equipe.build_all_cached(home, store, ttl=0, stale_max=600)
    assert stale["cache"]["stale"] is True and stale["agents"]
    for _ in range(100):
        if calls["n"] >= 2 and not equipe._ALL_REFRESHING:
            break
        import time as _t
        _t.sleep(0.05)
    assert calls["n"] == 2
    equipe.invalidate_cache()
    assert equipe.build_all_cached(home, store, ttl=60)["cache"]["age_seconds"] == 0
    assert calls["n"] == 3


def test_missions_table_is_sortable_filterable_and_the_xp_detail_counts_validated_tasks():
    js = (Path(__file__).resolve().parent.parent / "src" / "usine" / "static" / "equipe.js").read_text(encoding="utf-8")
    for needle in ("data-mis-sort", "data-mis-wins", "data-mis-best", "▲", "seulement les missions où il a réussi des tâches",
                   "data-profile-edit", "data-method-withdraw", "Retirer", "Rétablir", "Que veut dire « hypothèse »",
                   "tâche(s) validée(s) = ", "examinée(s)"):
        assert needle in js, needle
