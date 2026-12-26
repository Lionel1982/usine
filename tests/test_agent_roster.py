"""Agents créés et administrés par l'Usine : roster déterministe, contexte par rôle et revue."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from usine import agent_profiles, agent_roster, equipe
from usine.contracts import Task, TaskStatus, Ticket
from usine.registry import Registry
from usine.store import Store

ROOT = Path(__file__).resolve().parent.parent
COMPONENTS = ROOT / "src" / "usine" / "components"


def _registry() -> Registry:
    registry = Registry(Store(":memory:"))
    loaded = registry.load_dir(COMPONENTS)
    assert loaded and "builtin.planner" in loaded and "builtin.software-generator" in loaded
    return registry


def _caps(registry: Registry) -> set[str]:
    out: set[str] = set()
    for manifest in registry.components.values():
        if str(getattr(manifest.kind, "value", manifest.kind)) != "agent":
            continue
        for cap in manifest.capabilities:
            out.add(cap.name)
    return out


def _profile(home, agent_id, profession_id, *, mandate="Mandat de test", capabilities=(), gaps=()):
    return agent_profiles.create_initial(
        home, agent_id, profession_id=profession_id, title=profession_id.replace("-", " ").title(),
        mandate=mandate, specialties=[profession_id], required_capabilities=list(capabilities), gaps=list(gaps),
    )


def _task(store, agent_id, capability, ticket_id, *, status=TaskStatus.SUCCEEDED):
    store.put(Ticket(id=ticket_id, title="Mission " + ticket_id))
    task = Task(
        ticket_id=ticket_id, title="Travail " + capability, capability=capability,
        status=status, params={"agent_id": agent_id},
    )
    store.put(task)
    return task


def test_ensure_roster_creates_one_profile_per_real_metier_without_duplicate(tmp_path):
    registry = _registry()
    homepage = tmp_path / "home"
    existing = _profile(
        homepage, "agent_orchestrateur", "orchestrateur",
        mandate="Mandat existant inchangé", capabilities=["plan.request", "media.image"],
    )
    created = agent_roster.ensure_roster(homepage, registry)
    assert created, "le registre réel contient des composants agent"
    profiles = agent_profiles.list_profiles(homepage)
    profession_ids = [p["profession"]["id"] for p in profiles]
    assert len(profession_ids) == len(set(profession_ids))

    # Chaque capacité réelle d'un composant agent est couverte par une fiche,
    # et aucune fiche n'est créée sans capacité.
    covered = {cap for p in profiles for cap in p.get("required_capabilities") or []}
    assert _caps(registry) <= covered
    for profile in profiles:
        assert profile["required_capabilities"]
        assert profile["methods"] == [] and profile["status"] in ("hypothesis", "retire")
        assert set(profile["required_capabilities"]).isdisjoint(profile["gaps"])

    # L'Orchestrateur existant reste strictement inchangé.
    assert agent_profiles.load_profile(homepage, "agent_orchestrateur") == existing
    assert all(row["agent_id"] != "agent_orchestrateur" for row in created)

    # Idempotence : une seconde passe ne crée rien et ne réécrit aucune fiche.
    before = {p["agent_id"]: p["revision"] for p in profiles}
    assert agent_roster.ensure_roster(homepage, registry) == []
    assert {p["agent_id"]: p["revision"] for p in agent_profiles.list_profiles(homepage)} == before


def test_ensure_roster_reuses_same_profession_and_notes_unavailable_capabilities_as_gaps(tmp_path):
    from usine.contracts import CapabilitySpec, ComponentKind, ComponentManifest, ExecutionSpec

    registry = Registry(Store(":memory:"))
    registry.register(ComponentManifest(
        id="test.enabled", kind=ComponentKind.AGENT, capabilities=[CapabilitySpec(name="software.generate")],
        execution=ExecutionSpec(adapter="python", config={"callable": "x"}),
    ))
    registry.register(ComponentManifest(
        id="test.disabled", kind=ComponentKind.AGENT, enabled=False,
        capabilities=[CapabilitySpec(name="code.simplify")],
        execution=ExecutionSpec(adapter="python", config={"callable": "x"}),
    ))
    # Un composant agent entièrement indisponible ne crée jamais de métier.
    registry.register(ComponentManifest(
        id="test.audio-off", kind=ComponentKind.AGENT, enabled=False,
        capabilities=[CapabilitySpec(name="audio.music")],
        execution=ExecutionSpec(adapter="python", config={"callable": "x"}),
    ))
    home = tmp_path / "home"
    existing = _profile(home, "agent_logiciel_existant", "logiciel", capabilities=["software.generate"])
    created = agent_roster.ensure_roster(home, registry)
    assert created == []  # logiciel existe déjà ; audio n'a aucune capacité disponible
    assert agent_profiles.load_profile(home, "agent_logiciel_existant") == existing

    fresh = tmp_path / "fresh"
    created = agent_roster.ensure_roster(fresh, registry)
    assert len(created) == 1
    row = created[0]
    assert row["profession_id"] == "logiciel"
    profile = agent_profiles.load_profile(fresh, row["agent_id"])
    assert profile["required_capabilities"] == ["software.generate"]
    assert profile["gaps"] == ["code.simplify"]
    assert "audio.music" not in profile["gaps"]  # aucun métier audio créé sans capacité réelle


def test_role_context_contains_only_its_own_role(tmp_path):
    home = tmp_path / "home"
    _profile(
        home, "agent_role_a", "logiciel", mandate="Mandat unique du rôle A",
        capabilities=["software.generate"], gaps=["capacite-manquante-a"],
    )
    _profile(
        home, "agent_role_b", "image", mandate="Mandat unique du rôle B",
        capabilities=["media.image"], gaps=["capacite-manquante-b"],
    )
    agent_profiles.propose_methods(home, "agent_role_a", [{
        "method_id": "lesson-alpha", "title": "Leçon propre au rôle A",
        "summary": "Vérifier la syntaxe avant de conclure côté A.", "conditions": ["rôle A"],
    }], source_ticket_id="tkt_a")
    agent_profiles.propose_methods(home, "agent_role_b", [{
        "method_id": "lesson-beta", "title": "Leçon propre au rôle B",
        "summary": "Regarder l'image avant de conclure côté B.", "conditions": ["rôle B"],
    }], source_ticket_id="tkt_b")
    agent_profiles.record_mission(home, "agent_role_a", {
        "ticket_id": "tkt_ctx_a", "ticket_status": "done", "criteria_all_satisfied": True,
        "criteria": [], "review_blocks": [], "tasks": [], "gaps": [],
    })
    agent_profiles.record_mission(home, "agent_role_b", {
        "ticket_id": "tkt_ctx_b", "ticket_status": "done", "criteria_all_satisfied": True,
        "criteria": [], "review_blocks": [], "tasks": [], "gaps": [],
    })
    context_a = agent_roster.role_context(home, "agent_role_a")
    context_b = agent_roster.role_context(home, "agent_role_b")
    assert "Mandat unique du rôle A" in context_a and "Leçon propre au rôle A" in context_a
    assert "capacite-manquante-a" in context_a
    assert "tkt_ctx_a" in context_a and "tkt_ctx_b" not in context_a
    assert "Mandat unique du rôle B" not in context_a
    assert "Leçon propre au rôle B" not in context_a and "agent_role_b" not in context_a
    assert "Mandat unique du rôle B" in context_b and "Leçon propre au rôle B" in context_b
    assert "tkt_ctx_b" in context_b and "tkt_ctx_a" not in context_b
    assert "Mandat unique du rôle A" not in context_b
    assert "Leçon propre au rôle A" not in context_b and "agent_role_a" not in context_b


def test_review_attribue_une_tache_historique_au_metier_et_non_a_l_orchestrateur(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    _profile(home, "agent_orchestrateur", "orchestration", capabilities=["plan.request", "media.image"])
    _profile(home, "agent_image", "image", capabilities=["media.image"])
    first = _task(store, "agent_orchestrateur", "media.image", "tkt_hist1")
    second = _task(store, "agent_orchestrateur", "media.image", "tkt_hist2")
    now = datetime.now(UTC) + timedelta(seconds=2)

    proposed = agent_roster.review_roster(home, store, now=now)
    by_agent = {row["agent_id"]: row for row in proposed}
    assert set(by_agent) == {"agent_image"}
    decision = by_agent["agent_image"]
    assert decision["action"] == "specialize" and decision["specialties_added"] == ["media.image"]
    assert set(decision["evidence_ticket_ids"]) == {"tkt_hist1", "tkt_hist2"}
    assert set(decision["evidence_task_ids"]) == {first.id, second.id}
    assert decision["evidence"]["ticket_ids"] == sorted(["tkt_hist1", "tkt_hist2"])
    assert set(decision["evidence"]["task_ids"]) == {first.id, second.id}
    assert all(
        "media.image" not in (row.get("specialties_added") or [])
        for row in proposed if row["agent_id"] == "agent_orchestrateur"
    )
    assert agent_profiles.load_profile(home, "agent_orchestrateur")["revision"] == 1

    applied = agent_roster.review_roster(home, store, now=now, apply=True)
    assert len(applied) == 1 and applied[0]["agent_id"] == "agent_image"
    assert applied[0]["applied"] is True
    image_profile = agent_profiles.load_profile(home, "agent_image")
    assert image_profile["specialties"] == ["image", "media.image"]
    assert agent_profiles.load_profile(home, "agent_orchestrateur")["revision"] == 1
    store.close()


def test_review_roster_dry_run_then_apply_specializes_with_versioned_revision(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    _profile(home, "agent_logiciel", "logiciel", capabilities=["software.generate"])
    first = _task(store, "agent_logiciel", "software.generate", "tkt_s1")
    second = _task(store, "agent_logiciel", "software.generate", "tkt_s2")
    now = datetime.now(UTC) + timedelta(seconds=2)

    proposed = agent_roster.review_roster(home, store, now=now)
    assert len(proposed) == 1
    decision = proposed[0]
    assert decision["action"] == "specialize" and decision["applied"] is False
    assert decision["specialties_added"] == ["software.generate"]
    assert set(decision["evidence_ticket_ids"]) == {"tkt_s1", "tkt_s2"}
    assert set(decision["evidence_task_ids"]) == {first.id, second.id}
    unchanged = agent_profiles.load_profile(home, "agent_logiciel")
    assert unchanged["revision"] == 1 and unchanged["specialties"] == ["logiciel"]

    applied = agent_roster.review_roster(home, store, now=now, apply=True)
    assert len(applied) == 1 and applied[0]["applied"] is True and applied[0]["revision"] == 2
    profile = agent_profiles.load_profile(home, "agent_logiciel")
    assert profile["revision"] == 2 and profile["previous_revision"] == 1
    assert profile["specialties"] == ["logiciel", "software.generate"]
    assert profile["methods"] == [] and profile["status"] == "hypothesis"
    assert profile["change"]["kind"] == "specialized"
    assert "tkt_s1" in profile["change"]["reason"] and first.id in profile["change"]["reason"]
    assert [item["revision"] for item in agent_profiles.history(home, "agent_logiciel")] == [1, 2]
    store.close()


def test_review_roster_retires_only_roles_with_evidence_and_keeps_history(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    _profile(home, "agent_audio", "audio", capabilities=["audio.music"])
    _profile(home, "agent_video", "video", capabilities=["media.video"])
    failed = [
        _task(store, "agent_audio", "audio.music", f"tkt_f{i}", status=TaskStatus.FAILED)
        for i in range(1, 4)
    ]
    now = datetime.now(UTC) + timedelta(seconds=2)

    proposed = agent_roster.review_roster(home, store, now=now)
    by_agent = {row["agent_id"]: row for row in proposed}
    assert set(by_agent) == {"agent_audio"}  # le rôle sans preuve ne change pas
    decision = by_agent["agent_audio"]
    assert decision["action"] == "retire" and decision["applied"] is False
    assert set(decision["evidence_ticket_ids"]) == {"tkt_f1", "tkt_f2", "tkt_f3"}
    assert set(decision["evidence_task_ids"]) == {task.id for task in failed}
    assert agent_profiles.load_profile(home, "agent_audio")["status"] == "hypothesis"
    assert agent_profiles.load_profile(home, "agent_video")["revision"] == 1

    applied = agent_roster.review_roster(home, store, now=now, apply=True)
    by_agent = {row["agent_id"]: row for row in applied}
    assert by_agent["agent_audio"]["revision"] == 2
    profile = agent_profiles.load_profile(home, "agent_audio")
    assert profile["status"] == "retire" and profile["revision"] == 2
    assert profile["change"]["kind"] == "retired"
    assert profile["change"]["evidence"]["ticket_ids"] == ["tkt_f1", "tkt_f2", "tkt_f3"]
    assert set(profile["change"]["evidence"]["task_ids"]) == {task.id for task in failed}
    assert [item["revision"] for item in agent_profiles.history(home, "agent_audio")] == [1, 2]
    untouched = agent_profiles.load_profile(home, "agent_video")
    assert untouched["status"] == "hypothesis" and untouched["revision"] == 1
    store.close()


def test_review_ne_retire_jamais_automatiquement_le_generaliste(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    _profile(home, "agent_orchestrateur", "orchestration", capabilities=["deliver.package"])
    for i in range(1, 4):
        _task(store, "agent_orchestrateur", "deliver.package", f"tkt_g{i}", status=TaskStatus.FAILED)
    now = datetime.now(UTC) + timedelta(seconds=2)

    proposed = agent_roster.review_roster(home, store, now=now, apply=True)
    assert all(row["action"] != "retire" for row in proposed)
    assert agent_profiles.load_profile(home, "agent_orchestrateur")["status"] != "retire"
    store.close()


def test_agent_for_capability_prefere_le_metier_actif_et_ignore_retire_ou_inconnu(tmp_path):
    home = tmp_path / "home"
    _profile(home, "agent_orchestrateur", "orchestration", capabilities=["media.image"])
    _profile(home, "agent_image", "image", capabilities=["media.image"])
    _profile(home, "agent_audio", "audio", capabilities=["audio.music"])
    assert agent_roster.agent_for_capability(home, "media.image")["agent_id"] == "agent_image"
    # aucune fiche ne porte la capacité : le généraliste actif prend la tâche (jamais de tâche sans agent)
    assert agent_roster.agent_for_capability(home, "capacite.inconnue")["agent_id"] == "agent_orchestrateur"

    current = agent_profiles.load_profile(home, "agent_audio")
    agent_profiles._next_revision(
        home, "agent_audio", current,
        {"kind": "retired", "summary": "retrait de test", "proposed_by": "test", "decided_by": "owner"},
        status="retire",
    )
    # un métier retiré ne porte plus sa capacité : repli sur le généraliste, jamais sur le rôle retiré
    assert agent_roster.agent_for_capability(home, "audio.music")["agent_id"] == "agent_orchestrateur"


def test_ensure_task_agent_remplit_sans_remplacer_et_sans_bloquer(tmp_path):
    from usine.orchestrator import ensure_task_agent

    home = tmp_path / "home"
    store = Store(":memory:")
    _profile(home, "agent_image", "image", capabilities=["media.image"])
    _profile(home, "agent_audio", "audio", capabilities=["audio.music"])
    current = agent_profiles.load_profile(home, "agent_audio")
    agent_profiles._next_revision(
        home, "agent_audio", current,
        {"kind": "retired", "summary": "retrait de test", "proposed_by": "test", "decided_by": "owner"},
        status="retire",
    )
    ticket = Ticket(title="Mission agent")
    store.put(ticket)

    old = Task(ticket_id=ticket.id, title="Image explicite", capability="media.image",
               params={"agent_id": "agent_existant"})
    store.put(old)
    assert ensure_task_agent(store, home, old).params["agent_id"] == "agent_existant"
    assert store.require(Task, old.id).params["agent_id"] == "agent_existant"

    fresh = Task(ticket_id=ticket.id, title="Image à attribuer", capability="media.image", params={})
    store.put(fresh)
    updated = ensure_task_agent(store, home, fresh)
    assert updated.params["agent_id"] == "agent_image"
    assert store.require(Task, fresh.id).params["agent_id"] == "agent_image"

    retired = Task(ticket_id=ticket.id, title="Son retiré", capability="audio.music", params={})
    store.put(retired)
    assert ensure_task_agent(store, home, retired).params.get("agent_id") is None
    unknown = Task(ticket_id=ticket.id, title="Capacité inconnue", capability="capacite.inconnue", params={})
    store.put(unknown)
    assert ensure_task_agent(store, home, unknown).params.get("agent_id") is None
    store.close()


def test_expert_domain_key_normalises_synonyms_and_empty_labels():
    key = agent_roster.expert_domain_key
    assert key("Expert en conception de personnages") == "conception-de-personnages"
    assert key("Conception de personnages") == key("Expert en conception de personnages")
    assert key("EXPERT(E) EN CONCEPTION DE PERSONNAGES") == "conception-de-personnages"
    assert key("Expert en anatomie") == key("Anatomie") == "anatomie"
    assert key("Spécialiste en anatomie") == "anatomie"
    assert key("Expert d'anatomie") == "anatomie"
    for empty in ("", "   ", "Expert", "Expert en", "Spécialiste"):
        assert key(empty) == ""


def test_ensure_expert_creates_once_distinct_sheets_with_own_context_and_keeps_retired(tmp_path):
    home = tmp_path / "home"
    first = agent_roster.ensure_expert(home, "Expert en conception de personnages", "créer un personnage cohérent")
    again = agent_roster.ensure_expert(home, "Conception de personnages")
    assert first and again and first["agent_id"] == again["agent_id"]
    profile = agent_profiles.load_profile(home, first["agent_id"])
    assert profile["agent_id"].startswith("agent_expert_conception-de-personnages")
    assert len(profile["agent_id"]) <= 60
    assert profile["profession"]["id"] == "expert-conception-de-personnages"
    assert profile["profession"]["title"] == "Expert en conception de personnages"
    assert "créer un personnage cohérent" in profile["profession"]["mandate"]
    assert profile["specialties"] == ["conception-de-personnages"]
    assert profile["required_capabilities"] == ["review.expert"]
    assert profile["gaps"] and "maîtrise" in profile["gaps"][0]
    assert profile["expert_domain"] == "conception-de-personnages"
    assert profile["identity"]["name"] == agent_profiles.agent_identity(profile)["name"]
    assert len(agent_profiles.list_profiles(home)) == 1

    anatomy = agent_roster.ensure_expert(home, "Expert en anatomie", "compter les membres")
    assert anatomy and anatomy["agent_id"] != first["agent_id"]
    assert len(agent_profiles.list_profiles(home)) == 2
    agent_profiles.propose_methods(home, first["agent_id"], [{
        "method_id": "lesson-personnages", "title": "Leçon personnages",
        "summary": "CONTEXTE_PERSONNAGES_UNIQUE", "conditions": ["personnage"],
    }], source_ticket_id="tkt_p")
    agent_profiles.propose_methods(home, anatomy["agent_id"], [{
        "method_id": "lesson-anatomie", "title": "Leçon anatomie",
        "summary": "CONTEXTE_ANATOMIE_UNIQUE", "conditions": ["anatomie"],
    }], source_ticket_id="tkt_a")
    ctx_personnages = agent_roster.role_context(home, first["agent_id"])
    ctx_anatomie = agent_roster.role_context(home, anatomy["agent_id"])
    assert "CONTEXTE_PERSONNAGES_UNIQUE" in ctx_personnages
    assert "CONTEXTE_ANATOMIE_UNIQUE" not in ctx_personnages
    assert "CONTEXTE_ANATOMIE_UNIQUE" in ctx_anatomie
    assert "CONTEXTE_PERSONNAGES_UNIQUE" not in ctx_anatomie

    current = agent_profiles.load_profile(home, first["agent_id"])
    agent_profiles._next_revision(
        home, first["agent_id"], current,
        {"kind": "retired", "summary": "retrait de test", "proposed_by": "test", "decided_by": "owner"},
        status="retire",
    )
    retired_again = agent_roster.ensure_expert(home, "Expert en conception de personnages")
    assert retired_again["agent_id"] == first["agent_id"]
    assert retired_again["status"] == "retire"
    assert len(agent_profiles.list_profiles(home)) == 2


def test_review_expert_task_goes_to_its_domain_expert_and_judge_keeps_panel_and_verdict(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    judge = _profile(
        home, "agent_inspection_visuelle_juge", "inspection-visuelle-juge",
        capabilities=["review.expert", "review.panel", "review.verdict", "review.visual_compare"],
    )
    personnages = agent_roster.ensure_expert(home, "Expert en conception de personnages", "personnage")
    anatomie = agent_roster.ensure_expert(home, "Expert en anatomie", "membres")
    assert agent_roster.agent_for_capability(home, "review.expert")["agent_id"] == judge["agent_id"]
    assert agent_roster.agent_for_capability(home, "review.panel")["agent_id"] == judge["agent_id"]
    assert agent_roster.agent_for_capability(home, "review.verdict")["agent_id"] == judge["agent_id"]

    ticket = Ticket(id="tkt_domaine", title="Mission domaine")
    store.put(ticket)
    old_task = Task(
        ticket_id=ticket.id, title="Avis personnages", capability="review.expert",
        params={"expert": {"name": "Conception de personnages", "focus": "cohérence"}},
    )
    store.put(old_task)
    assert agent_roster.agent_for_task(home, old_task)["agent_id"] == personnages["agent_id"]
    by_agent = agent_roster._tasks_by_agent(store, agent_profiles.list_profiles(home))
    assert old_task.id in [task.id for task in by_agent[personnages["agent_id"]]]
    assert old_task.id not in [task.id for task in by_agent[judge["agent_id"]]]
    assert old_task.id not in [task.id for task in by_agent[anatomie["agent_id"]]]
    assert agent_roster._task_attributed_to(
        old_task, agent_profiles.load_profile(home, personnages["agent_id"]),
        {p["agent_id"]: p for p in agent_profiles.list_profiles(home)},
        {"agent_inspection_visuelle_juge", personnages["agent_id"], anatomie["agent_id"]},
    ) is True

    explicit = Task(
        ticket_id=ticket.id, title="Avis anatomie explicite", capability="review.expert",
        params={"expert": {"name": "Anatomie", "focus": "membres"}, "agent_id": anatomie["agent_id"]},
    )
    assert agent_roster.agent_for_task(home, explicit)["agent_id"] == anatomie["agent_id"]
    plain = Task(ticket_id=ticket.id, title="Avis sans expert nommé", capability="review.expert", params={})
    assert agent_roster.agent_for_task(home, plain)["agent_id"] == judge["agent_id"]

    from usine.orchestrator import ensure_task_agent

    updated = ensure_task_agent(store, home, old_task)
    assert updated.params["agent_id"] == personnages["agent_id"]

    unknown = Task(
        ticket_id=ticket.id, title="Avis inconnu", capability="review.expert",
        params={"expert": {"name": "Expert en histoire de l'art", "focus": "analyse"}},
    )
    assert agent_roster.agent_for_task(home, unknown, create=False) is None
    assert agent_roster.find_expert_profile(home, "Expert en histoire de l'art") is None
    store.close()


def test_review_roster_does_not_retire_a_domain_expert_on_one_failure_and_uses_thresholds(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    _profile(
        home, "agent_inspection_visuelle_juge", "inspection-visuelle-juge",
        capabilities=["review.expert", "review.panel", "review.verdict"],
    )
    expert = agent_roster.ensure_expert(home, "Expert en anatomie", "membres")
    now = datetime.now(UTC) + timedelta(seconds=2)

    def add_failed(index: int) -> Task:
        ticket = Ticket(id=f"tkt_ea{index}", title=f"Mission {index}")
        store.put(ticket)
        task = Task(
            ticket_id=ticket.id, title=f"Avis anatomie {index}", capability="review.expert",
            status=TaskStatus.FAILED,
            params={"expert": {"name": "Anatomie", "focus": "membres"}},
        )
        store.put(task)
        return task

    add_failed(1)
    proposed = agent_roster.review_roster(home, store, now=now)
    assert all(
        not (row["agent_id"] == expert["agent_id"] and row["action"] == "retire")
        for row in proposed
    )
    assert agent_profiles.load_profile(home, expert["agent_id"])["status"] == "hypothesis"
    add_failed(2)
    add_failed(3)
    proposed = agent_roster.review_roster(home, store, now=now)
    row = next(row for row in proposed if row["agent_id"] == expert["agent_id"])
    assert row["action"] == "retire"
    applied = agent_roster.review_roster(home, store, now=now, apply=True)
    assert any(row["agent_id"] == expert["agent_id"] and row["applied"] for row in applied)
    assert agent_profiles.load_profile(home, expert["agent_id"])["status"] == "retire"
    store.close()


def test_opinion_steps_creates_and_attributes_domain_experts_at_planning(tmp_path):
    from usine import review

    home = tmp_path / "home"
    steps = review._opinion_steps(
        "tkt_plan", ["parent"], [{"name": "Expert en conception de personnages", "focus": "cohérence"}], 1,
        home=home,
    )
    experts = [step for step in steps if step["capability"] == review.EXPERT]
    assert len(experts) == 1
    profile = agent_roster.find_expert_profile(home, "Conception de personnages")
    assert profile is not None
    assert experts[0]["params"]["agent_id"] == profile["agent_id"]
    assert steps[-1]["capability"] == review.VERDICT
    assert "agent_id" not in steps[-1]["params"]


def test_review_expert_prompt_contains_only_its_own_domain_context(tmp_path, monkeypatch):
    import json
    import time

    from usine import review
    from usine.adapters.base import RunContext
    from usine.app import build
    from usine.builtins import llm
    from usine.config import load
    from usine.models import ModelAnswer

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        home = u.settings.home
        personnages = agent_roster.ensure_expert(home, "Expert en conception de personnages", "cohérence")
        anatomie = agent_roster.ensure_expert(home, "Expert en anatomie", "membres")
        agent_profiles.propose_methods(home, personnages["agent_id"], [{
            "method_id": "lesson-personnages", "title": "Leçon personnages",
            "summary": "MARQUEUR_PROMPT_PERSONNAGES", "conditions": ["personnage"],
        }], source_ticket_id="tkt_p")
        agent_profiles.propose_methods(home, anatomie["agent_id"], [{
            "method_id": "lesson-anatomie", "title": "Leçon anatomie",
            "summary": "MARQUEUR_PROMPT_ANATOMIE", "conditions": ["anatomie"],
        }], source_ticket_id="tkt_a")
        ticket = u.engine.create_ticket("Contexte propre des experts")
        prompts: list[str] = []

        def fake_call(url, model, prompt, **kw):
            prompts.append(prompt)
            return ModelAnswer(text=json.dumps({"summary": "ok", "items": []}), raw={}, seconds=0)

        monkeypatch.setattr(llm.models, "call", fake_call)
        monkeypatch.setattr(review, "production", lambda ctx: ("WHAT WAS ASKED: test", []))
        monkeypatch.setattr(review, "_file_defects", lambda ctx: [])
        monkeypatch.setattr(review, "_model_defects", lambda ctx: [])
        for index, (expert, marker, other_marker, other) in enumerate((
            (personnages, "MARQUEUR_PROMPT_PERSONNAGES", "MARQUEUR_PROMPT_ANATOMIE", anatomie),
            (anatomie, "MARQUEUR_PROMPT_ANATOMIE", "MARQUEUR_PROMPT_PERSONNAGES", personnages),
        ), start=1):
            task = Task(
                ticket_id=ticket.id, title=f"Avis {index}", capability="review.expert",
                params={"expert": {"name": expert["profession"]["title"], "focus": "x"}},
            )
            ctx = RunContext(
                task=task, inputs={}, run_id=f"run_{index}", workdir=home, artifacts=u.artifacts,
                deadline=time.monotonic() + 60, settings=u.settings,
            )
            review.expert(ctx)
            assert prompts and "ROLE CONTEXT" in prompts[-1]
            assert marker in prompts[-1] and other_marker not in prompts[-1]
            assert expert["agent_id"] in prompts[-1] and other["agent_id"] not in prompts[-1]
    finally:
        u.close()


def test_cli_agents_experts_dry_run_then_apply(tmp_path, capsys):
    from usine.app import build
    from usine.cli import main as cli_main
    from usine.config import init_home, load

    home = tmp_path / "home"
    init_home(str(home))
    u = build(load(str(home)))
    try:
        ticket = u.engine.create_ticket("Avis experts")
        for index in range(3):
            u.store.put(Task(
                ticket_id=ticket.id, title=f"Avis personnages {index}", capability="review.expert",
                params={"expert": {
                    "name": "Expert en conception de personnages" if index < 2 else "Conception de personnages",
                    "focus": "personnage cohérent",
                }},
            ))
        for index in range(2):
            u.store.put(Task(
                ticket_id=ticket.id, title=f"Avis anatomie {index}", capability="review.expert",
                params={"expert": {"name": "Expert en anatomie", "focus": "membres"}},
            ))
        ticket_id = ticket.id
        tasks_before = {task.id: dict(task.params) for task in u.store.find(Task, ticket_id=ticket_id)}
    finally:
        u.close()

    cli_main(["--home", str(home), "agents", "experts"])
    out = capsys.readouterr().out
    assert "conception-de-personnages" in out and "3 tâche" in out
    assert "anatomie" in out and "2 tâche" in out
    assert "dry-run" in out
    assert agent_profiles.list_profiles(home) == []

    cli_main(["--home", str(home), "agents", "experts", "--apply"])
    out = capsys.readouterr().out
    assert "conception-de-personnages" in out
    assert agent_roster.find_expert_profile(home, "Conception de personnages") is not None
    assert agent_roster.find_expert_profile(home, "Anatomie") is None
    assert len(agent_profiles.list_profiles(home)) == 1

    u = build(load(str(home)))
    try:
        assert {task.id: dict(task.params) for task in u.store.find(Task, ticket_id=ticket_id)} == tasks_before
    finally:
        u.close()

    cli_main(["--home", str(home), "agents", "experts", "--min-tasks", "2", "--apply"])
    assert agent_roster.find_expert_profile(home, "Anatomie") is not None
    assert len(agent_profiles.list_profiles(home)) == 2


def _groups_by_label(labels_with_counts, rules):
    groups = agent_roster.group_expert_labels(labels_with_counts, rules)
    return groups, {
        label: index
        for index, group in enumerate(groups)
        for label, _count in group["members"]
    }


def test_group_expert_labels_fusionne_les_synonymes_reels_et_choisit_le_canonique():
    rules = equipe.DEFAULT_RULES
    labels = [
        "Expert en conception de personnages",
        "Expert en design de personnage",
        "Expert Character Design",
        "Artiste Character Design",
        "Concept artiste",
        "Artiste conceptuel",
        "Expert modeleur 3D",
        "Expert en modélisation 3D",
        "Expert 3D Modeler",
        "Expert QA / Testeur",
        "Contrôleur Qualité (QA)",
        "Responsable QA (Assurance Qualité)",
        "Expert en animation 3D",
        "Animateur 3D",
        "Expert en direction artistique",
        "Directeur Artistique",
        "Expert Texturation",
        "Expert en texturing et rendu",
        "Expert Texturing et Shading",
        "Expert Textures et Shaders",
    ]
    _groups, index = _groups_by_label({label: 1 for label in labels}, rules)
    assert len({
        index[label] for label in (
            "Expert en conception de personnages",
            "Expert en design de personnage",
            "Expert Character Design",
            "Artiste Character Design",
        )
    }) == 1
    assert index["Concept artiste"] == index["Artiste conceptuel"]
    assert len({
        index[label] for label in (
            "Expert modeleur 3D",
            "Expert en modélisation 3D",
            "Expert 3D Modeler",
        )
    }) == 1
    assert len({
        index[label] for label in (
            "Expert QA / Testeur",
            "Contrôleur Qualité (QA)",
            "Responsable QA (Assurance Qualité)",
        )
    }) == 1
    assert index["Expert en animation 3D"] == index["Animateur 3D"]
    assert index["Expert en direction artistique"] == index["Directeur Artistique"]
    assert len({
        index[label] for label in (
            "Expert Texturation",
            "Expert en texturing et rendu",
            "Expert Texturing et Shading",
            "Expert Textures et Shaders",
        )
    }) == 1

    groups, _ = _groups_by_label({
        "Expert en conception de personnages": 2,
        "Expert Character Design": 5,
        "Artiste Character Design": 1,
    }, rules)
    character_group = next(group for group in groups if any(
        label == "Expert Character Design" for label, _count in group["members"]
    ))
    assert character_group["canonical_label"] == "Expert Character Design"
    assert character_group["key"] == agent_roster.expert_domain_key("Expert Character Design")
    assert dict(character_group["members"])["Expert Character Design"] == 5
    tie_groups, _ = _groups_by_label({
        "Concept artiste": 1,
        "Artiste conceptuel": 1,
    }, rules)
    assert tie_groups[0]["canonical_label"] == "Artiste conceptuel"  # égalité : le plus long


def test_group_expert_labels_ne_fusionne_pas_les_domaines_distincts():
    rules = equipe.DEFAULT_RULES
    labels = [
        "Concept artiste",
        "Concept artiste manga",
        "Concept artiste BD",
        "Développeur Front-end",
        "Développeur Full-stack",
        "Expert anatomie",
        "Expert modélisation 3D",
        "graphiste",
        "graphiste pixel-art",
    ]
    groups, index = _groups_by_label({label: 1 for label in labels}, rules)
    assert len({
        index["Concept artiste"],
        index["Concept artiste manga"],
        index["Concept artiste BD"],
    }) == 3
    assert index["Développeur Front-end"] != index["Développeur Full-stack"]
    assert index["Expert anatomie"] != index["Expert modélisation 3D"]
    assert index["graphiste"] != index["graphiste pixel-art"]
    assert len(groups) == len(labels)


def test_expert_rules_synonymes_et_seuil_surchargeables_et_invalides_replies(tmp_path):
    home = tmp_path / "home"
    folder = home / "equipe"
    folder.mkdir(parents=True)
    (folder / "regles.json").write_text(json.dumps({
        "experts": {
            "_commentaires": {"synonymes": "Petit dictionnaire de test."},
            "seuil": 0.5,
            "synonymes": [["alpha", "beta"]],
        },
    }), encoding="utf-8")
    rules = equipe.load_rules(home)[0]
    assert rules["experts"]["seuil"] == 0.5
    assert rules["experts"]["synonymes"] == [["alpha", "beta"]]
    assert "_commentaires" not in rules["experts"]
    custom = agent_roster.group_expert_labels({
        "Expert alpha": 1, "Expert beta": 1,
    }, rules)
    assert len(custom) == 1 and len(custom[0]["members"]) == 2
    low_threshold = agent_roster.group_expert_labels({
        "Concept artiste": 1, "Concept artiste manga": 1,
    }, rules)
    assert len(low_threshold) == 1  # seuil 0.5 surchargé
    default_threshold = agent_roster.group_expert_labels({
        "Concept artiste": 1, "Concept artiste manga": 1,
    }, equipe.DEFAULT_RULES)
    assert len(default_threshold) == 2
    # Les synonymes par défaut ne s'appliquent plus quand la règle les remplace.
    replaced = agent_roster.group_expert_labels({
        "Expert character design": 1, "Expert en conception de personnages": 1,
    }, rules)
    assert len(replaced) == 2

    (folder / "regles.json").write_text(json.dumps({
        "experts": {"seuil": "haut", "synonymes": [["seul"], 42, "pas un groupe"]},
    }), encoding="utf-8")
    invalid = equipe.load_rules(home)[0]["experts"]
    assert invalid["seuil"] == equipe.DEFAULT_RULES["experts"]["seuil"]
    assert invalid["synonymes"] == equipe.DEFAULT_RULES["experts"]["synonymes"]
    (folder / "regles.json").write_text(json.dumps({
        "experts": {"seuil": 2, "synonymes": "pas une liste"},
    }), encoding="utf-8")
    invalid = equipe.load_rules(home)[0]["experts"]
    assert invalid["seuil"] == equipe.DEFAULT_RULES["experts"]["seuil"]
    assert invalid["synonymes"] == equipe.DEFAULT_RULES["experts"]["synonymes"]


def test_ensure_expert_avec_alias_et_attribution_ancienne_tache_sans_modifier_params(tmp_path):
    home = tmp_path / "home"
    store = Store(":memory:")
    canonical = agent_roster.ensure_expert(home, "Expert en conception de personnages", "cohérence")
    assert canonical
    assert agent_roster.ensure_expert(home, "Expert en design de personnage")["agent_id"] == canonical["agent_id"]
    updated = agent_profiles.add_aliases(
        home, canonical["agent_id"], ["Expert Character Design"], by="test", reason="alias",
    )
    assert updated["aliases"] == ["Expert Character Design"]
    again = agent_roster.ensure_expert(home, "Expert Character Design", "alias")
    assert again["agent_id"] == canonical["agent_id"]
    assert len(agent_profiles.list_profiles(home)) == 1
    assert agent_roster.expert_domain_key("Expert Character Design", home) == canonical["expert_domain"]

    ticket = Ticket(id="tkt_alias_expert", title="Avis alias")
    store.put(ticket)
    task = Task(
        ticket_id=ticket.id, title="Avis personnages", capability="review.expert",
        params={"expert": {"name": "Artiste Character Design", "focus": "cohérence"}},
    )
    store.put(task)
    before_params = dict(task.params)
    assert agent_roster.agent_for_task(home, task)["agent_id"] == canonical["agent_id"]
    by_agent = agent_roster._tasks_by_agent(store, agent_profiles.list_profiles(home), home=home)
    assert task.id in [item.id for item in by_agent[canonical["agent_id"]]]
    assert store.require(Task, task.id).params == before_params
    store.close()


def test_cli_agents_experts_merge_dry_run_puis_apply_et_statut_par_alias(tmp_path, capsys):
    from usine.app import build
    from usine.cli import main as cli_main
    from usine.config import init_home, load

    home = tmp_path / "home"
    init_home(str(home))

    def make_profile(agent_id, title, domain, created_at):
        profile = agent_profiles.create_initial(
            home, agent_id, profession_id="expert-" + domain, title=title,
            mandate="Donner un avis.", specialties=[domain],
            required_capabilities=["review.expert"], gaps=["aucune maîtrise déclarée"],
            expert_domain=domain,
        )
        path = home / "agent_profiles" / agent_id / "v0001.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["created_at"] = created_at
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        return profile

    canonical = make_profile(
        "agent_expert_conception", "Expert en conception de personnages",
        "conception-de-personnages", "2026-12-01T10:00:00+00:00",
    )
    duplicate = make_profile(
        "agent_expert_character", "Artiste Character Design",
        "artiste-character-design", "2026-12-02T10:00:00+00:00",
    )
    agent_profiles.propose_methods(home, duplicate["agent_id"], [{
        "method_id": "method-alias", "title": "Méthode doublon",
        "summary": "Garder la méthode du doublon dans l'historique.", "conditions": ["alias"],
    }], source_ticket_id="tkt_dup")
    agent_profiles.record_mission(home, duplicate["agent_id"], {
        "ticket_id": "tkt_dup_mission", "ticket_status": "done",
        "criteria_all_satisfied": True, "criteria": [], "review_blocks": [], "tasks": [], "gaps": [],
    })
    duplicate_before = agent_profiles.load_profile(home, duplicate["agent_id"])
    canonical_revision = canonical["revision"]

    cli_main(["--home", str(home), "agents", "experts", "--merge"])
    out = capsys.readouterr().out
    assert "2 fiche(s) avant -> 1 fiche(s) après" in out
    assert canonical["agent_id"] in out and duplicate["agent_id"] in out
    assert "dry-run" in out
    assert agent_profiles.load_profile(home, canonical["agent_id"])["revision"] == canonical_revision
    assert agent_profiles.load_profile(home, duplicate["agent_id"])["status"] != "retire"

    cli_main(["--home", str(home), "agents", "experts", "--merge", "--apply"])
    out = capsys.readouterr().out
    assert "fusion appliquée" in out
    canonical_after = agent_profiles.load_profile(home, canonical["agent_id"])
    assert canonical_after["revision"] == canonical_revision + 1
    assert canonical_after["change"]["kind"] == "alias_added"
    assert "Artiste Character Design" in canonical_after["aliases"]
    duplicate_after = agent_profiles.load_profile(home, duplicate["agent_id"])
    assert duplicate_after["status"] == "retire"
    assert duplicate_after["change"]["kind"] == "merged_into"
    assert canonical["agent_id"] in duplicate_after["change"]["summary"]
    assert "tkt_dup_mission" in duplicate_after["change"]["summary"]
    assert "method-alias" in duplicate_after["change"]["summary"]
    assert duplicate_after["missions"] == duplicate_before["missions"]
    assert duplicate_after["methods"] == duplicate_before["methods"]
    assert [item["revision"] for item in agent_profiles.history(home, duplicate["agent_id"])] == [1, 2, 3, 4]
    assert agent_profiles.history(home, duplicate["agent_id"])[0]["status"] == "hypothesis"
    assert agent_roster.ensure_expert(home, "Artiste Character Design")["agent_id"] == canonical["agent_id"]

    u = build(load(str(home)))
    try:
        ticket = u.engine.create_ticket("Avis experts alias")
        u.store.put(Task(
            ticket_id=ticket.id, title="Avis alias", capability="review.expert",
            params={"expert": {"name": "Artiste Character Design", "focus": "personnages"}},
        ))
    finally:
        u.close()
    cli_main(["--home", str(home), "agents", "experts"])
    out = capsys.readouterr().out
    assert f"fiche {canonical['agent_id']}" in out
    assert "fiche absente" not in out


def test_best_expert_title_prefers_french_expert_en_label():
    labels = ["Expert Character Design", "Expert en design de personnage", "Expert en conception de personnages"]
    assert agent_roster.best_expert_title(labels) == "Expert en conception de personnages"
    assert agent_roster.best_expert_title(["Expert QA / Testeur", "Responsable QA (Assurance Qualité)"]) == ""


def test_retitle_expert_canonical_is_historised_reversible_and_keeps_identity(tmp_path):
    home = tmp_path / "home"
    canonical = agent_roster.ensure_expert(home, "Expert Character Design", "personnages")
    agent_id = canonical["agent_id"]
    agent_profiles.add_aliases(
        home, agent_id, ["Expert en design de personnage", "Expert en conception de personnages"], by="test",
    )
    dry = agent_roster.retitle_expert_canonicals(home)
    assert [row["after"] for row in dry] == ["Expert en conception de personnages"] and not dry[0]["applied"]
    assert agent_profiles.load_profile(home, agent_id)["profession"]["title"] == "Expert Character Design"

    done = agent_roster.retitle_expert_canonicals(home, apply=True)
    assert done[0]["applied"] is True
    after = agent_profiles.load_profile(home, agent_id)
    assert after["profession"]["title"] == "Expert en conception de personnages"
    assert after["change"]["kind"] == "title_changed"
    assert "Expert Character Design" in after["aliases"]
    assert after["profession"]["id"] == canonical["profession"]["id"]
    assert agent_profiles.agent_identity(after, home=home)["role"] == "Expert en conception de personnages"
    assert [item["revision"] for item in agent_profiles.history(home, agent_id)] == [1, 2, 3]
    # idempotent, et les anciens libellés retrouvent toujours le même expert
    assert agent_roster.retitle_expert_canonicals(home, apply=True) == []
    assert agent_roster.ensure_expert(home, "Expert Character Design")["agent_id"] == agent_id
    assert agent_roster.ensure_expert(home, "Expert en conception de personnages")["agent_id"] == agent_id
    # retour arrière : nouvelle révision, historique conservé
    agent_profiles.rollback(home, agent_id, 2, by="test", reason="test")
    assert agent_profiles.load_profile(home, agent_id)["profession"]["title"] == "Expert Character Design"
