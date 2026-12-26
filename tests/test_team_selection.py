"""Choix d'équipe selon les capacités réelles, la difficulté et la fiabilité qualitative."""

from __future__ import annotations

import json

import pytest

from usine import agent_profiles, equipe, patterns, team_selection
from usine.adapters import PythonAdapter, register
from usine.cli import main
from usine.config import init_home
from usine.contracts import (
    CapabilitySpec,
    ComponentKind,
    ComponentManifest,
    ExecutionSpec,
    ResourceRequirements,
    Run,
    Task,
    TaskStatus,
    Ticket,
    TicketStatus,
)
from usine.registry import Registry
from usine.store import Store


@pytest.fixture(autouse=True)
def _fresh_signals(monkeypatch):
    monkeypatch.setattr(team_selection, "TEAM_CACHE_SECONDS", 0.0)
    team_selection._TEAM_CACHE.clear()


@pytest.fixture
def home(tmp_path):
    return tmp_path


@pytest.fixture
def store():
    value = Store(":memory:")
    yield value
    value.close()


def _profile(home, agent_id, capabilities, *, title=None, mandate=None):
    return agent_profiles.create_initial(
        home,
        agent_id,
        profession_id=agent_id,
        title=title or agent_id.replace("_", " ").title(),
        mandate=mandate or "Produire des résultats vérifiés.",
        specialties=[agent_id.replace("_", " ")],
        required_capabilities=capabilities,
    )


def _task_for(store, agent_id, capability, *, validated=True, title="Travail"):
    ticket = Ticket(title=title, status=TicketStatus.DONE)
    store.put(ticket)
    task = Task(
        ticket_id=ticket.id,
        title=title,
        capability=capability,
        status=TaskStatus.SUCCEEDED,
        outputs={"verified": True} if validated else {},
        params={"agent_id": agent_id},
    )
    store.put(task)
    return ticket, task


def _give_tasks(store, agent_id, capability, count=3, *, validated=True):
    tasks = []
    for index in range(count):
        _ticket, task = _task_for(
            store, agent_id, capability,
            validated=validated, title=f"{capability} {index}",
        )
        tasks.append(task)
    return tasks


def _manifest(cid, capability, *, quality=0.5, model="modele-a", enabled=True):
    config = {"callable": "qual_good", "model": model}
    return ComponentManifest(
        id=cid,
        name=cid,
        version="1",
        kind=ComponentKind.SCRIPT,
        enabled=enabled,
        capabilities=[CapabilitySpec(name=capability, quality=quality)],
        requirements=ResourceRequirements(),
        execution=ExecutionSpec(adapter="python", config=config),
    )


def _registry_with_adapters(store):
    register("qual_good", lambda ctx: {})
    registry = Registry(store)
    registry.add_adapter(PythonAdapter())
    return registry


def test_estimate_difficulty_simple_vs_multi_families_and_past_failures(home, store):
    simple = team_selection.estimate_difficulty("Écris un court texte de présentation", store)
    assert simple["level"] == "simple"
    assert 0.0 <= simple["score"] < 0.3
    assert simple["factors"]

    multi = team_selection.estimate_difficulty(
        "Crée une image, une vidéo et une musique avec des critères de qualité et deux tests",
        store,
    )
    assert multi["score"] > simple["score"]
    assert multi["level"] in ("moyenne", "difficile")
    assert any("familles" in factor for factor in multi["factors"])

    before = team_selection.estimate_difficulty("Développe un logiciel avec un test", store)
    for index in range(3):
        failed = Ticket(title=f"Logiciel raté {index}", status=TicketStatus.FAILED)
        store.put(failed)
    after = team_selection.estimate_difficulty("Développe un logiciel avec un test", store)
    assert after["score"] > before["score"]
    assert any("missions passées proches" in factor for factor in after["factors"])


def test_estimate_difficulty_uses_past_mission_failure_rate(home, store):
    baseline = team_selection.estimate_difficulty(
        "Une image nette avec des critères de qualité, une vidéo et un logo", store,
    )
    for index in range(4):
        failed = Ticket(title=f"Image et vidéo ratées {index}", status=TicketStatus.FAILED)
        store.put(failed)
    degraded = team_selection.estimate_difficulty(
        "Une image nette avec des critères de qualité, une vidéo et un logo", store,
    )
    assert degraded["score"] > baseline["score"]
    assert any("taux d'échec" in factor for factor in degraded["factors"])


def test_simple_mission_keeps_generalist_and_multi_family_uses_reliable_specialists(home, store):
    _profile(home, "agent_image", ["media.image"], title="Producteur d'images")
    _profile(home, "agent_video", ["media.video"], title="Réalisateur vidéo")
    _give_tasks(store, "agent_image", "media.image", 3)
    _give_tasks(store, "agent_video", "media.video", 3)
    registry = Registry(store)
    registry.register(_manifest("test.image", "media.image"))
    registry.register(_manifest("test.video", "media.video"))

    simple = team_selection.choose_team(
        "Crée une image simple",
        registry=registry, home=home, store=store,
    )
    assert simple["pattern"] == "plan_execute"
    assert simple["fallback"] is False
    assert simple["scores"]["plan_execute"]["score"] > simple["scores"]["supervisor"]["score"]
    assert any(member["agent_id"] == "agent_image" for member in simple["team"])

    reliable = team_selection.agent_reliability(home, store)
    assert reliable["agent_image"] is not None and reliable["agent_image"] >= 0.6
    assert reliable["agent_video"] is not None and reliable["agent_video"] >= 0.6

    multi = team_selection.choose_team(
        "Crée une image et une vidéo pour la même scène",
        registry=registry, home=home, store=store,
    )
    assert multi["pattern"] == "supervisor"
    assert multi["fallback"] is False
    assert multi["scores"]["supervisor"]["score"] > multi["scores"]["plan_execute"]["score"]
    assert {member["agent_id"] for member in multi["team"]} == {"agent_image", "agent_video"}
    assert any(member["role"] == "superviseur" for member in multi["team"])
    assert "équipe" in multi["why"].lower() or "superviseur" in multi["why"].lower()


def test_high_difficulty_and_low_reliability_triggers_parallel_attempts(home, store):
    _profile(home, "agent_image", ["media.image"], title="Producteur d'images")
    _profile(home, "agent_video", ["media.video"], title="Réalisateur vidéo")
    _give_tasks(store, "agent_image", "media.image", 3, validated=False)
    _give_tasks(store, "agent_video", "media.video", 3, validated=False)
    registry = Registry(store)
    registry.register(_manifest("test.image", "media.image"))
    registry.register(_manifest("test.video", "media.video"))
    registry.register(_manifest("test.audio", "audio.music"))

    result = team_selection.choose_team(
        "Crée une image, une vidéo et une musique avec des critères de qualité détaillés et trois tests",
        registry=registry, home=home, store=store,
    )
    # plusieurs familles : une équipe de spécialistes sous superviseur, pas trois fois la même tentative
    assert result["difficulty"]["level"] == "difficile"
    assert result["pattern"] == "supervisor"
    assert result["fallback"] is False

    # les tentatives concurrentes restent réservées aux missions d'une seule famille jugée difficile
    # (ou demandées explicitement) : elles coûtent trois fois le GPU.
    assert result["scores"]["parallel_fan_out"]["score"] < result["scores"]["supervisor"]["score"]


def test_explicit_choice_and_historical_keywords_keep_priority(home, store):
    _profile(home, "agent_image", ["media.image"], title="Producteur d'images")
    _give_tasks(store, "agent_image", "media.image", 3)
    registry = Registry(store)
    registry.register(_manifest("test.image", "media.image"))

    explicit = team_selection.choose_team(
        "Crée une image simple",
        explicit="parallel_fan_out",
        registry=registry, home=home, store=store,
    )
    assert explicit["pattern"] == "parallel_fan_out"
    assert explicit["fallback"] is False
    assert "explicite" in explicit["why"].lower()

    keyword = team_selection.choose_team(
        "passe par un supervisor pour cette image",
        registry=registry, home=home, store=store,
    )
    assert keyword["pattern"] == "supervisor"
    assert keyword["fallback"] is False


def test_safe_fallback_on_unknown_home_or_exception(monkeypatch, home, store):
    unknown = team_selection.choose_team(
        "passe par un supervisor et fais une image",
        explicit="",
        registry=None, home=None, store=store,
    )
    assert unknown["fallback"] is True
    assert unknown["pattern"] == patterns.choose("passe par un supervisor et fais une image")
    assert unknown["team"] == []

    def boom(*args, **kwargs):
        raise RuntimeError("données absentes")

    monkeypatch.setattr(team_selection.equipe, "build_team", boom)
    fallback = team_selection.choose_team(
        "Crée une image et une vidéo",
        registry=None, home=home, store=store,
    )
    assert fallback["fallback"] is True
    assert fallback["pattern"] == patterns.choose("Crée une image et une vidéo")
    assert "repli sûr" in fallback["why"].lower()


def test_simple_generalist_without_specialist_and_capability_gap_is_signalled(home, store):
    registry = _registry_with_adapters(store)
    registry.register(_manifest("test.image", "media.image"))
    available = team_selection.available_capabilities(registry)
    assert "media.image" in available and "audio.music" not in available
    gaps = team_selection.capability_gaps("Crée une image et une musique", registry=registry)
    assert gaps == ["audio"]

    result = team_selection.choose_team(
        "Crée une image et une musique pour une scène",
        registry=registry, home=home, store=store,
    )
    assert result["gaps"] == ["audio"]
    assert "audio" in result["why"]
    assert "recherche_outil" in result["scores"]
    assert result["fallback"] is False


def test_agent_reliability_none_without_proof_and_configurable_threshold(home, store):
    _profile(home, "agent_image", ["media.image"], title="Producteur d'images")
    assert team_selection.agent_reliability(home, store)["agent_image"] is None
    _give_tasks(store, "agent_image", "media.image", 2)
    assert team_selection.agent_reliability(home, store)["agent_image"] is None

    folder = home / "equipe"
    folder.mkdir()
    (folder / "regles.json").write_text(json.dumps({
        "_commentaires": {"selection": "Réglages du choix d'équipe pour le test."},
        "selection": {
            "_commentaires": {"min_tasks": "Deux tâches suffisent dans ce test."},
            "min_tasks": 2,
        },
    }), encoding="utf-8")
    rules = team_selection.selection_rules(home)
    assert rules["min_tasks"] == 2
    reliability = team_selection.agent_reliability(home, store)
    assert reliability["agent_image"] is not None
    assert 0.0 <= reliability["agent_image"] <= 1.0
    team = equipe.build_team(home, store)
    assert team["rules"]["selection"]["min_tasks"] == 2
    assert team["rules"]["selection_comments"]["min_tasks"] == "Deux tâches suffisent dans ce test."

    _give_tasks(store, "agent_image", "media.image", 2)
    no_proof_result = team_selection.choose_team(
        "Crée une image et une vidéo",
        registry=None, home=home, store=store,
    )
    assert no_proof_result["fallback"] is False


def _activate_selection(home):
    folder = home / "equipe"
    folder.mkdir(exist_ok=True)
    (folder / "regles.json").write_text(json.dumps({"selection": {"mode": "active"}}), encoding="utf-8")


def test_recommend_agent_bounded_term_only_with_proof(home, store):
    _activate_selection(home)
    _profile(
        home, "agent_good", ["software.generate"],
        title="Développeur web", mandate="Produire une page web avec un formulaire",
    )
    _profile(
        home, "agent_bad", ["software.generate"],
        title="Développeur web", mandate="Produire une page web avec un formulaire",
    )
    _give_tasks(store, "agent_good", "software.generate", 3, validated=True)
    _give_tasks(store, "agent_bad", "software.generate", 3, validated=False)
    request = "Développe une page web avec un formulaire"
    rows = agent_profiles.recommend_agent(home, request, store=store)
    by_id = {row["agent_id"]: row for row in rows}
    assert rows[0]["agent_id"] == "agent_good"
    assert by_id["agent_good"]["score"] > by_id["agent_bad"]["score"]
    assert "fiabilité qualitative" in by_id["agent_good"]["why"]
    assert "niveau" in by_id["agent_good"]["why"]
    assert by_id["agent_good"]["score"] - by_id["agent_bad"]["score"] <= 2.0

    _profile(
        home, "agent_fresh", ["software.generate"],
        title="Développeur web", mandate="Produire une page web avec un formulaire",
    )
    fresh = next(
        row for row in agent_profiles.recommend_agent(home, request, store=store)
        if row["agent_id"] == "agent_fresh"
    )
    assert isinstance(fresh["score"], int)
    assert "fiabilité qualitative" not in fresh["why"]
    assert fresh["score"] == 5


def test_registry_qualitative_adjustment_is_bounded_and_needs_tasks(home, store, monkeypatch):
    registry = _registry_with_adapters(store)
    monkeypatch.setattr(registry, "_selection_settings", lambda: (3, 0.15))  # mode actif
    registry.register(_manifest("comp.many", "asset.inspect", quality=0.5))
    registry.register(_manifest("comp.few", "asset.inspect", quality=0.5))
    for component_id in ("comp.many", "comp.few"):
        stats = store.get_stats(component_id, "asset.inspect")
        stats.runs = 5
        stats.successes = 4
        store.put_stats(stats)
    for index in range(10):
        ticket = Ticket(title=f"Tâche {index}", status=TicketStatus.DONE)
        store.put(ticket)
        task = Task(
            ticket_id=ticket.id,
            title=f"Contrôle {index}",
            capability="asset.inspect",
            status=TaskStatus.SUCCEEDED,
            outputs={"verified": index < 7},
        )
        store.put(task)
        component_id = "comp.many" if index < 10 else "comp.few"
        store.put(Run(
            ticket_id=ticket.id, task_id=task.id, component_id=component_id,
            model="modele-a",
        ))
    for index in range(2):
        ticket = Ticket(title=f"Peu {index}", status=TicketStatus.DONE)
        store.put(ticket)
        task = Task(
            ticket_id=ticket.id, title=f"Peu {index}",
            capability="asset.inspect", status=TaskStatus.SUCCEEDED,
            outputs={"verified": True},
        )
        store.put(task)
        store.put(Run(
            ticket_id=ticket.id, task_id=task.id, component_id="comp.few",
            model="modele-a",
        ))

    candidates, _why = registry.candidates(Task(
        ticket_id="t", title="inspect", capability="asset.inspect",
    ))
    by_id = {candidate.manifest.id: candidate for candidate in candidates}
    assert "qualité validée 7/10" in by_id["comp.many"].reason
    assert by_id["comp.many"].score == pytest.approx(0.8 + 0.06, abs=0.001)
    assert "qualité validée" not in by_id["comp.few"].reason
    assert by_id["comp.few"].score == pytest.approx(0.8, abs=0.001)
    assert abs(by_id["comp.many"].score - by_id["comp.few"].score) <= 0.15
    stats = store.get_stats("comp.many", "asset.inspect")
    assert stats.runs == 5 and stats.successes == 4


def test_identity_xp_level_and_history_do_not_depend_on_resolved_model(home, store):
    _profile(home, "agent_logiciel", ["software.generate"], title="Développeur logiciel")
    ticket, task = _task_for(store, "agent_logiciel", "software.generate", validated=True)
    _give_tasks(store, "agent_logiciel", "software.generate", 2)
    agent_profiles.record_mission(home, "agent_logiciel", {
        "ticket_id": ticket.id,
        "title": ticket.title,
        "request_id": ticket.request_id,
        "ticket_status": str(ticket.status),
        "criteria": [{"id": "c1", "status": "satisfied", "required": True}],
        "criteria_all_satisfied": True,
        "review_blocks": [],
        "gaps": [],
        "tasks": [{
            "id": task.id, "title": task.title, "capability": task.capability,
            "params": task.params, "status": str(task.status), "skills": [],
        }],
        "evidence_ids": [],
        "artifact_ids": [],
    })
    registry = _registry_with_adapters(store)
    manifest_a = _manifest("comp.code", "software.generate", model="modele-a")
    registry.register(manifest_a)
    run = Run(
        ticket_id=ticket.id, task_id=task.id, component_id="comp.code", model="modele-a",
    )
    store.put(run)
    profile_before = agent_profiles.load_profile(home, "agent_logiciel")
    history_before = agent_profiles.history(home, "agent_logiciel")
    identity_before = agent_profiles.agent_identity(profile_before, home=home)
    agent_before = equipe.agent_detail(home, store, "agent_logiciel")["agent"]
    assert agent_before["xp"] > 0 and agent_before["level"]["number"] >= 2
    assert "modele-a" not in json.dumps(profile_before, ensure_ascii=False)
    assert "model" not in profile_before and "model_id" not in profile_before
    assert history_before[-1]["change"]["kind"] == "mission_recorded"

    manifest_b = _manifest("comp.code", "software.generate", model="modele-b")
    registry.register(manifest_b)
    assert manifest_a.execution.config["model"] == "modele-a"
    assert manifest_b.execution.config["model"] == "modele-b"
    run_changed = run.model_copy(update={"model": "modele-b"})
    store.put(run_changed)

    profile_after = agent_profiles.load_profile(home, "agent_logiciel")
    history_after = agent_profiles.history(home, "agent_logiciel")
    identity_after = agent_profiles.agent_identity(profile_after, home=home)
    agent_after = equipe.agent_detail(home, store, "agent_logiciel")["agent"]
    assert profile_after == profile_before
    assert history_after == history_before
    assert identity_after == identity_before
    assert agent_after["agent_name"] == agent_before["agent_name"]
    assert agent_after["name"] == agent_before["name"]
    assert agent_after["xp"] == agent_before["xp"]
    assert agent_after["level"] == agent_before["level"]
    assert "modele-b" not in json.dumps(profile_after, ensure_ascii=False)


def test_cli_team_choose_is_dry_run_and_shows_before_after(tmp_path, capsys):
    home = tmp_path / "home"
    init_home(str(home))
    main([
        "--home", str(home), "team", "choose",
        "Crée une image et une vidéo", "--explicit", "supervisor",
    ])
    out = capsys.readouterr().out
    assert "stratégie avant (patterns.choose) : plan_execute" in out
    assert "stratégie choisie : supervisor" in out
    assert "difficulté :" in out
    assert "scores :" in out
    assert "pourquoi :" in out
    assert "lacunes de capacité" in out


def test_observe_mode_is_default_and_applies_no_adjustment(home, store):
    assert team_selection.selection_mode(home) == "observe"
    registry = _registry_with_adapters(store)
    assert registry._selection_settings()[1] == 0.0
    _profile(home, "agent_good", ["software.generate"], title="Développeur web",
             mandate="Produire une page web avec un formulaire")
    _give_tasks(store, "agent_good", "software.generate", 3, validated=True)
    rows = agent_profiles.recommend_agent(home, "Développe une page web avec un formulaire", store=store)
    assert isinstance(rows[0]["score"], int)
    assert "fiabilité qualitative" not in rows[0]["why"]
    folder = home / "equipe"
    folder.mkdir()
    (folder / "regles.json").write_text(json.dumps({"selection": {"mode": "n'importe quoi"}}), encoding="utf-8")
    assert team_selection.selection_mode(home) == "observe"


def test_team_payload_is_cached_between_plannings(home, store, monkeypatch):
    calls = []
    monkeypatch.setattr(team_selection, "TEAM_CACHE_SECONDS", 300.0)
    team_selection._TEAM_CACHE.clear()
    monkeypatch.setattr(team_selection.equipe, "build_team", lambda *a, **k: calls.append(1) or {"agents": []})
    team_selection.agent_signals(home, store)
    team_selection.agent_signals(home, store)
    assert len(calls) == 1
