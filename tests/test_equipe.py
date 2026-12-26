import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer

import pytest

from usine import agent_profiles, equipe
from usine.app import build
from usine.config import load
from usine.contracts import (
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


def _ticket(store, title, *, success=True, request_id=None):
    ticket = Ticket(
        title=title, request_id=request_id or f"req_{title}",
        status=TicketStatus.DONE if success else TicketStatus.FAILED,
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
    assert agent["xp"] == 3 * (30 + 6 + 15)  # base + un critère + bonus de tous les critères
    assert agent["xp_ledger"][0]["terms"][0] == {"label": "Mission réussie", "points": 30, "fact": "Critères complets, revue sans blocage."}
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
    assert bob_skill["state"] == "en_validation" and bob["mastered_skills"] == 0 and bob["level"]["number"] == 1

    # Un échec n'ajoute aucun XP, reste dans le taux de fiabilité et ne devient pas une maîtrise.
    before = agent["xp"]
    failed = _ticket(store, "Échec", success=False, request_id="req_3")
    _record(store, home, "alice", failed, ["software.generate"], success=False)
    agent = equipe.agent_detail(home, store, "alice", now=now)["agent"]
    assert agent["xp"] == before == 153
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
    assert agent["xp"] == 2 * 16
    assert skill["thresholds"]["min_successes"] == 3 and skill["state"] == "en_apprentissage"
    assert team["rules"]["xp"]["base_success"] == 10
    assert team["rules"]["validation"]["overrides"]["software.generate"]["min_reliability"] == 0.75
    assert team["rules"]["source"].endswith("regles.json")

    third = _ticket(store, "Générer 3", request_id="req_rule_3")
    _record(store, home, "claire", third, ["software.generate"])
    agent = equipe.build_team(home, store, now=now)["agents"][0]
    assert agent["skills"][0]["state"] == "maitrisee" and agent["xp"] == 48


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


def test_the_studio_shell_exposes_the_team_hq_without_replacing_agents_live():
    from pathlib import Path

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
    from pathlib import Path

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
