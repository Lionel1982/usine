"""EPIC-L minimal: evidence-based agent profile, status ladder, rollback and Planner prompt."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from usine import agent_profiles, meta
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus
from usine.web import Api


def _observation(
    ticket_id: str, *, method: str | None = None, success: bool = True, agent_id: str = "agent_example",
    request_id: str = "", other_agents: tuple[str, ...] = (), method_status: str | None = None,
) -> dict:
    status = "done" if success else "failed"
    tasks = [{
        "id": "tsk_" + ticket_id, "title": "Implémenter la mission", "capability": "software.generate",
        "status": method_status or ("succeeded" if success else "failed"),
        "params": {"agent_id": agent_id, "agent_methods": [method] if method else [], "skills": []},
        "skills": [], "agent_methods": [method] if method else [],
    }]
    for other in other_agents:
        tasks.append({
            "id": "tsk_other_" + ticket_id, "title": "Tâche d'un autre agent", "capability": "software.generate",
            "status": "succeeded" if success else "failed",
            "params": {"agent_id": other, "agent_methods": [], "skills": []},
        })
    return {
        "ticket_id": ticket_id, "request_id": request_id or ("req_" + ticket_id), "title": "Mission " + ticket_id,
        "ticket_status": status,
        "criteria": [{"id": "crit_01", "text": "Le résultat est vérifié", "status": "satisfied" if success else "unsatisfied", "required": True, "evidence_ids": ["art_" + ticket_id]}],
        "criteria_all_satisfied": success, "review_blocks": [], "evidence_ids": ["art_" + ticket_id],
        "artifact_ids": ["art_" + ticket_id], "tasks": tasks, "gaps": [],
    }


def _method() -> dict:
    return {
        "method_id": "method-core", "title": "Parcours interactif vérifié",
        "summary": "Décrire les scènes, hotspots, inventaire, dialogues et la condition de résolution avant de coder.",
        "conditions": ["jeu interactif", "critères de résolution présents"],
        "status": "validated", "evidence": [{"ticket_id": "inventé"}],
    }


def _write_plain_profile(
    home, agent_id: str, created_at: str = "2026-01-01T00:00:00+00:00", *, identity: dict | None = None,
) -> None:
    profile = {
        "schema": agent_profiles.SCHEMA, "agent_id": agent_id, "revision": 1,
        "created_at": created_at, "updated_at": created_at,
        "profession": {"id": "test", "title": "Test", "mandate": "Tester"},
    }
    if identity is not None:
        profile["identity"] = identity
    path = home / "agent_profiles" / agent_id / "v0001.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile), encoding="utf-8")


def test_initial_profile_declares_no_mastery_and_cannot_be_overwritten(tmp_path):
    p = agent_profiles.create_initial(
        tmp_path, "agent_example", profession_id="example_game",
        title="Concepteur de jeux interactifs", mandate="Produire un jeu jouable et vérifiable",
        specialties=["interactive"], required_capabilities=["software.generate", "media.image"],
    )
    assert p["revision"] == 1 and p["status"] == "hypothesis" and p["methods"] == []
    assert agent_profiles.load_profile(tmp_path, "agent_example") == p
    assert [x["agent_id"] for x in agent_profiles.list_profiles(tmp_path)] == ["agent_example"]
    with pytest.raises(ValueError):
        agent_profiles.create_initial(tmp_path, "agent_example", profession_id="x", title="x", mandate="x")


def test_agent_identity_is_deterministic_stored_or_computed(tmp_path):
    same_id = agent_profiles.agent_identity("agent_example")
    assert same_id["name"] == agent_profiles.agent_identity("agent_example")["name"]
    assert same_id["name"] in agent_profiles._IDENTITY_NAMES
    names = {agent_profiles.agent_identity(f"agent_{i}")["name"] for i in range(12)}
    assert len(names) > 3 and names <= set(agent_profiles._IDENTITY_NAMES)

    profile = agent_profiles.create_initial(
        tmp_path, "agent_example", profession_id="example_game",
        title="Concepteur de jeux interactifs", mandate="Produire un jeu jouable",
    )
    assert profile["identity"]["origin"] == agent_profiles.IDENTITY_ORIGIN
    assert profile["identity"]["name"] in agent_profiles._IDENTITY_NAMES
    assert profile["identity"]["name"] == agent_profiles.agent_identity(profile, home=tmp_path)["name"]
    assert agent_profiles.agent_identity(profile) == {
        "name": profile["identity"]["name"], "role": "Concepteur de jeux interactifs",
    }
    old_profile = {
        "agent_id": "agent_example",
        "profession": {"id": "example_game", "title": "Ancien rôle", "mandate": "m"},
    }
    assert "identity" not in old_profile
    assert agent_profiles.agent_identity(old_profile) == {"name": same_id["name"], "role": "Ancien rôle"}
    stored = {**old_profile, "identity": {"name": "Camille", "origin": "autre"}}
    assert agent_profiles.agent_identity(stored) == {"name": "Camille", "role": "Ancien rôle"}


def test_identity_map_gives_distinct_names_to_120_agent_ids(tmp_path):
    for i in range(120):
        _write_plain_profile(tmp_path, f"agent_gen_{i:03d}", created_at="2026-01-01T00:00:00+00:00")
    mapping = agent_profiles.identity_map(tmp_path)
    assert set(mapping) == {f"agent_gen_{i:03d}" for i in range(120)}
    assert len(set(mapping.values())) == 120
    assert set(mapping.values()) <= set(agent_profiles._IDENTITY_NAMES)
    profile = agent_profiles.load_profile(tmp_path, "agent_gen_000")
    assert agent_profiles.agent_identity(profile, home=tmp_path)["name"] == mapping["agent_gen_000"]
    assert agent_profiles.agent_identity(profile)["name"] == agent_profiles._identity_name("agent_gen_000")


def test_identity_map_is_stable_and_a_newer_agent_keeps_existing_names(tmp_path):
    _write_plain_profile(tmp_path, "agent_old_a", created_at="2026-01-01T00:00:00+00:00")
    _write_plain_profile(tmp_path, "agent_old_b", created_at="2026-01-02T00:00:00+00:00")
    first = agent_profiles.identity_map(tmp_path)
    assert agent_profiles.identity_map(tmp_path) == first
    _write_plain_profile(tmp_path, "agent_new_c", created_at="2026-01-03T00:00:00+00:00")
    second = agent_profiles.identity_map(tmp_path)
    assert {agent_id: second[agent_id] for agent_id in first} == first
    assert "agent_new_c" in second and len(set(second.values())) == 3
    created = agent_profiles.create_initial(
        tmp_path, "agent_new_d", profession_id="test", title="Test D", mandate="Tester D",
    )
    third = agent_profiles.identity_map(tmp_path)
    assert {agent_id: third[agent_id] for agent_id in second} == second
    assert created["identity"]["name"] == third["agent_new_d"]
    assert len(set(third.values())) == 4


def test_stored_identity_name_primes_and_reserves_its_name(tmp_path):
    _write_plain_profile(
        tmp_path, "agent_stored", created_at="2026-01-02T00:00:00+00:00",
        identity={"name": "Camille", "origin": "autre"},
    )
    collision_id = next(
        f"agent_collision_{i}" for i in range(10000)
        if agent_profiles._identity_candidate(f"agent_collision_{i}", 0) == "Camille"
    )
    _write_plain_profile(tmp_path, collision_id, created_at="2026-01-01T00:00:00+00:00")
    mapping = agent_profiles.identity_map(tmp_path)
    stored = agent_profiles.load_profile(tmp_path, "agent_stored")
    assert mapping["agent_stored"] == "Camille"
    assert agent_profiles.agent_identity(stored, home=tmp_path)["name"] == "Camille"
    assert mapping[collision_id] != "Camille"
    assert len(set(mapping.values())) == 2


def test_model_proposal_is_only_a_hypothesis_and_the_model_cannot_inject_status(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    p = agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_1", proposed_by="local model")
    assert p["revision"] == 2 and p["status"] == "hypothesis"
    claim = p["methods"][0]
    assert claim["status"] == "hypothesis" and claim["evidence"] == []
    assert "method-core" not in agent_profiles.profile_brief(p)
    assert "method-core" in agent_profiles.profile_brief(p, include_experimental=True)
    assert "Parcours interactif vérifié" in agent_profiles.profile_brief(p, include_experimental=True)


def test_a_successful_trace_can_suggest_one_observed_hypothesis_but_never_a_mastery(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    obs = _observation("tkt_trace", method=None)
    agent_profiles.record_mission(tmp_path, "agent_example", obs)
    p = agent_profiles.propose_from_observation(tmp_path, "agent_example", obs)
    assert p is not None and p["revision"] == 3
    claim = p["methods"][0]
    assert claim["method_id"].startswith("observed-") and claim["status"] == "hypothesis" and claim["evidence"] == []
    assert any("example" in c for c in claim["conditions"])
    assert agent_profiles.propose_from_observation(tmp_path, "agent_example", obs)["revision"] == 3
    failed = _observation("tkt_failed", method=None, success=False)
    assert agent_profiles.propose_from_observation(tmp_path, "agent_example", failed) is None


def test_only_actually_used_methods_climb_the_evidence_ladder_and_tickets_are_not_double_counted(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_0", proposed_by="local model")
    unused = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_unused", method=None))
    assert unused["changed"] and unused["promoted"] == []
    assert unused["profile"]["status"] == "hypothesis"
    for i, expected in [(1, "experimented"), (2, "validated"), (3, "reusable")]:
        result = agent_profiles.record_mission(tmp_path, "agent_example", _observation(f"tkt_{i}", method="method-core"))
        assert result["profile"]["methods"][0]["status"] == expected
        assert result["profile"]["revision"] == 3 + i  # initial + proposal + unused mission + mission
    method = result["profile"]["methods"][0]
    assert [e["ticket_id"] for e in method["evidence"]] == ["tkt_1", "tkt_2", "tkt_3"]
    before = agent_profiles.load_profile(tmp_path, "agent_example")["revision"]
    again = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_3", method="method-core"))
    assert again["changed"] is False and again["profile"]["revision"] == before
    assert "method-core" in agent_profiles.profile_brief(result["profile"])


def test_failure_contests_a_validated_method_and_rollback_is_append_only(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_0")
    agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_1", method="method-core"))
    agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_2", method="method-core"))
    failed = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_3", method="method-core", success=False))
    assert failed["profile"]["status"] == "contested"
    assert "method-core" not in agent_profiles.profile_brief(failed["profile"])
    history_before = agent_profiles.history(tmp_path, "agent_example")
    assert [h["revision"] for h in history_before] == [1, 2, 3, 4, 5]
    restored = agent_profiles.rollback(tmp_path, "agent_example", 4, by="owner", reason="test rollback")
    assert restored["revision"] == 6 and restored["status"] == "validated"
    assert restored["change"]["kind"] == "rollback" and restored["change"]["target_revision"] == 4
    assert [h["revision"] for h in agent_profiles.history(tmp_path, "agent_example")] == [1, 2, 3, 4, 5, 6]
    assert agent_profiles.history(tmp_path, "agent_example")[4]["status"] == "contested"


def test_add_aliases_is_versioned_alias_added_and_rollback_removes_them(tmp_path):
    agent_profiles.create_initial(
        tmp_path, "agent_expert_personnages",
        profession_id="expert-conception-de-personnages",
        title="Expert en conception de personnages", mandate="Donner un avis.",
        specialties=["conception-de-personnages"], required_capabilities=["review.expert"],
        expert_domain="conception-de-personnages",
    )
    updated = agent_profiles.add_aliases(
        tmp_path, "agent_expert_personnages",
        ["Expert Character Design", "Artiste Character Design"],
        by="test", reason="fusion synonymes",
    )
    assert updated["revision"] == 2
    assert updated["change"]["kind"] == "alias_added"
    assert updated["change"]["aliases_added"] == ["Expert Character Design", "Artiste Character Design"]
    assert updated["aliases"] == ["Expert Character Design", "Artiste Character Design"]
    idempotent = agent_profiles.add_aliases(
        tmp_path, "agent_expert_personnages", ["Expert Character Design"], by="test",
    )
    assert idempotent["revision"] == 2
    first = agent_profiles.history(tmp_path, "agent_expert_personnages")[0]
    assert "aliases" not in first

    restored = agent_profiles.rollback(
        tmp_path, "agent_expert_personnages", 1, by="owner", reason="retour avant alias",
    )
    assert restored["revision"] == 3
    assert restored["change"]["kind"] == "rollback"
    assert "aliases" not in restored
    history = agent_profiles.history(tmp_path, "agent_expert_personnages")
    assert [item["revision"] for item in history] == [1, 2, 3]
    assert history[1]["aliases"] == ["Expert Character Design", "Artiste Character Design"]


def test_a_shared_mission_is_evidence_but_cannot_credit_mastery(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_0")
    shared = agent_profiles.record_mission(
        tmp_path, "agent_example", _observation("tkt_shared", method="method-core", other_agents=("agent_other",)),
    )
    claim = shared["profile"]["methods"][0]
    assert claim["status"] == "hypothesis"
    assert claim["evidence"][-1]["attribution"] == "shared" and claim["evidence"][-1]["credited"] is False
    exclusive = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_exclusive", method="method-core"))
    assert exclusive["profile"]["methods"][0]["status"] == "experimented"


def test_using_a_method_on_a_failed_task_does_not_credit_a_successful_ticket(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_0")
    result = agent_profiles.record_mission(
        tmp_path, "agent_example", _observation("tkt_bad_trace", method="method-core", method_status="failed"),
    )
    claim = result["profile"]["methods"][0]
    assert claim["status"] == "hypothesis" and claim["evidence"][-1]["credited"] is False


def test_validation_and_reuse_require_distinct_requests_not_only_distinct_tickets(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_0")
    r1 = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_i1", method="method-core", request_id="req_same"))
    r2 = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_i2", method="method-core", request_id="req_same"))
    assert r1["profile"]["methods"][0]["status"] == "experimented"
    assert r2["profile"]["methods"][0]["status"] == "experimented"
    r3 = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_i3", method="method-core", request_id="req_other"))
    assert r3["profile"]["methods"][0]["status"] == "validated"
    r4 = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_i4", method="method-core", request_id="req_other"))
    assert r4["profile"]["methods"][0]["status"] == "validated"
    r5 = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_i5", method="method-core", request_id="req_third"))
    assert r5["profile"]["methods"][0]["status"] == "reusable"


@pytest.fixture
def app(tmp_path):
    a = build(load(tmp_path / "home"))
    try:
        yield a
    finally:
        a.close()


def test_observe_ticket_reads_existing_goal_progress_and_task_usage(app):
    ticket = app.engine.create_ticket("Un jeu interactif", goal="Produire un jeu interactif", acceptance=["Le jeu est jouable"])
    host = SimpleNamespace(engine=app.engine, artifacts=app.artifacts, settings=app.settings, registry=app.registry, home=app.settings.home)
    meta.ensure_ledger(host, ticket.id)
    row = app.store.require(Ticket, ticket.id)
    row.status = TicketStatus.DONE
    app.store.put(row)
    task = Task(ticket_id=ticket.id, title="Écrire la scène et les hotspots", capability="software.generate",
                status=TaskStatus.SUCCEEDED, params={"agent_methods": ["method-core"], "skills": []})
    app.store.put(task)
    meta._save_progress(app.store, {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": ticket.id,
        "criteria": [{"id": "crit_01", "text": "Le jeu est jouable", "status": "satisfied", "required": True, "evidence_ids": ["art_1"]}],
        "criteria_all_satisfied": True, "review": {"blocks": []}, "gaps": [],
    })
    obs = agent_profiles.observe_ticket(host, ticket.id)
    assert obs["ticket_status"] == "done" and obs["criteria_all_satisfied"] is True
    assert obs["criteria"][0]["evidence_ids"] == ["art_1"]
    assert obs["tasks"][0]["agent_methods"] == ["method-core"]
    assert obs["evidence_ids"] == ["art_1"]


def test_planner_resolves_a_profession_and_receives_profile_and_method_ids(app, monkeypatch):
    home = app.settings.home
    agent_id = "agent_example"
    agent_profiles.create_initial(home, agent_id, profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(home, agent_id, [_method()], source_ticket_id="tkt_0")
    agent_profiles.record_mission(home, agent_id, _observation("tkt_1", method="method-core"))
    agent_profiles.record_mission(home, agent_id, _observation("tkt_2", method="method-core"))
    ticket = app.engine.create_ticket("Faire un jeu")
    task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
    prompts: list[str] = []
    monkeypatch.setattr(planner, "ask_json", lambda ctx, role, prompt, schema, system="", **kw: prompts.append(prompt) or {
        "title": "Jeu", "spec": "Un petit jeu", "acceptance": ["jouable"], "unknowns": [], "recipe": "",
        "tasks": [{"key": "game", "title": "Écrire une scène jouable", "capability": "software.generate"}],
    })
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    ctx = SimpleNamespace(
        inputs={"request": "Faire un jeu", "project_id": None, "attachments": []}, params={"profession_id": "example_game"},
        settings=app.settings, task=task, catalogue={"software.generate": {}, "software.test": {}, "deliver.package": {}},
        artifacts=SimpleNamespace(store=app.store), save_json=lambda name, obj, **kw: app.artifacts.put_json(name, obj, ticket_id=ticket.id, **kw),
    )
    result = planner.plan(ctx)
    assert prompts and "AGENT PROFILE" in prompts[0] and "method-core" in prompts[0]
    assert "do not invent mastery" in prompts[0]
    assert result.new_tasks and all(t["params"]["agent_id"] == agent_id for t in result.new_tasks)


def test_collect_finished_observes_opt_in_ticket_once_and_promotes_method(app):
    home = app.settings.home
    agent_id = "agent_example"
    agent_profiles.create_initial(home, agent_id, profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(home, agent_id, [_method()], source_ticket_id="tkt_0")
    ticket = app.engine.create_ticket("Un jeu interactif", goal="Produire un jeu interactif", acceptance=["Le jeu est jouable"])
    host = SimpleNamespace(engine=app.engine, artifacts=app.artifacts, settings=app.settings, registry=app.registry, home=home)
    meta.ensure_ledger(host, ticket.id)
    row = app.store.require(Ticket, ticket.id)
    row.status = TicketStatus.DONE
    app.store.put(row)
    task = Task(ticket_id=ticket.id, title="Écrire la scène et les hotspots", capability="software.generate",
                status=TaskStatus.SUCCEEDED, params={"agent_id": agent_id, "agent_methods": ["method-core"], "skills": []})
    app.store.put(task)
    meta._save_progress(app.store, {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": ticket.id,
        "criteria": [{"id": "crit_01", "text": "Le jeu est jouable", "status": "satisfied", "required": True, "evidence_ids": ["art_1"]}],
        "criteria_all_satisfied": True, "review": {"blocks": []}, "gaps": [],
    })
    changed = agent_profiles.collect_finished(host)
    assert len(changed) == 1 and changed[0]["agent_id"] == agent_id
    assert agent_profiles.load_profile(home, agent_id)["methods"][0]["status"] == "experimented"
    revision = agent_profiles.load_profile(home, agent_id)["revision"]
    assert agent_profiles.collect_finished(host) == []
    assert agent_profiles.load_profile(home, agent_id)["revision"] == revision


def test_collect_finished_sur_un_ticket_partage_ne_garde_que_les_taches_de_chaque_agent(app):
    home = app.settings.home
    agent_a, agent_b = "agent_alpha", "agent_beta"
    agent_profiles.create_initial(home, agent_a, profession_id="logiciel", title="Développeur A", mandate="Produire A")
    agent_profiles.create_initial(home, agent_b, profession_id="image", title="Image B", mandate="Produire B")
    ticket = app.engine.create_ticket("Mission partagée", goal="Produire deux livrables", acceptance=["Les deux livrables sont là"])
    host = SimpleNamespace(engine=app.engine, artifacts=app.artifacts, settings=app.settings, registry=app.registry, home=home)
    meta.ensure_ledger(host, ticket.id)
    row = app.store.require(Ticket, ticket.id)
    row.status = TicketStatus.DONE
    app.store.put(row)
    task_a = Task(ticket_id=ticket.id, title="Tâche propre A", capability="software.generate",
                  status=TaskStatus.SUCCEEDED, params={"agent_id": agent_a, "skills": []})
    task_b = Task(ticket_id=ticket.id, title="Tâche propre B", capability="media.image",
                  status=TaskStatus.SUCCEEDED, params={"agent_id": agent_b, "skills": []})
    app.store.put(task_a)
    app.store.put(task_b)
    meta._save_progress(app.store, {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": ticket.id,
        "criteria": [{"id": "crit_01", "text": "Les deux livrables sont là", "status": "satisfied", "required": True, "evidence_ids": ["art_1"]}],
        "criteria_all_satisfied": True, "review": {"blocks": []}, "gaps": [],
    })
    changed = agent_profiles.collect_finished(host)
    assert {item["agent_id"] for item in changed} == {agent_a, agent_b}
    profile_a = agent_profiles.load_profile(home, agent_a)
    profile_b = agent_profiles.load_profile(home, agent_b)
    assert profile_a["missions"][-1]["attribution"] == "exclusive"
    assert profile_b["missions"][-1]["attribution"] == "exclusive"
    methods_a = [m for m in profile_a["methods"] if str(m.get("method_id") or "").startswith("observed-")]
    methods_b = [m for m in profile_b["methods"] if str(m.get("method_id") or "").startswith("observed-")]
    assert methods_a and all("Tâche propre A" in m["summary"] for m in methods_a)
    assert methods_a and all("Tâche propre B" not in m["summary"] for m in methods_a)
    assert methods_b and all("Tâche propre B" in m["summary"] for m in methods_b)
    assert methods_b and all("Tâche propre A" not in m["summary"] for m in methods_b)


def test_collect_finished_counts_a_review_expert_task_for_its_domain_expert(app):
    from usine import agent_roster

    home = app.settings.home
    expert = agent_roster.ensure_expert(home, "Expert en anatomie", "compter les membres")
    ticket = app.engine.create_ticket("Avis anatomie", goal="Vérifier les membres", acceptance=["avis rendu"])
    host = SimpleNamespace(engine=app.engine, artifacts=app.artifacts, settings=app.settings, registry=app.registry, home=home)
    meta.ensure_ledger(host, ticket.id)
    row = app.store.require(Ticket, ticket.id)
    row.status = TicketStatus.DONE
    app.store.put(row)
    task = Task(
        ticket_id=ticket.id, title="Avis anatomie", capability="review.expert",
        status=TaskStatus.SUCCEEDED,
        params={"agent_id": expert["agent_id"], "expert": {"name": "Expert en anatomie", "focus": "membres"}},
    )
    app.store.put(task)
    meta._save_progress(app.store, {
        "schema": meta.SCHEMA_PROGRESS, "ticket_id": ticket.id,
        "criteria": [{"id": "crit_01", "text": "avis rendu", "status": "satisfied", "required": True, "evidence_ids": ["art_1"]}],
        "criteria_all_satisfied": True, "review": {"blocks": []}, "gaps": [],
    })
    changed = agent_profiles.collect_finished(host)
    assert [item["agent_id"] for item in changed] == [expert["agent_id"]]
    profile = agent_profiles.load_profile(home, expert["agent_id"])
    assert profile["missions"][-1]["ticket_id"] == ticket.id
    assert profile["missions"][-1]["attribution"] == "exclusive"


def test_api_exposes_profiles_and_their_history(app):
    home = app.settings.home
    agent_profiles.create_initial(home, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(home, "agent_example", [_method()], source_ticket_id="tkt_0")
    api = Api(app)
    listing = api.agent_profiles()
    assert [p["agent_id"] for p in listing["profiles"]] == ["agent_example"]
    detail = api.agent_profile("agent_example")
    assert detail["profile"]["revision"] == 2
    assert [p["revision"] for p in detail["history"]] == [1, 2]


def test_assign_ticket_tags_existing_tasks_and_refuses_an_unknown_agent(app):
    home = app.settings.home
    agent_profiles.create_initial(home, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    ticket = app.engine.create_ticket("Un jeu interactif")
    first = Task(ticket_id=ticket.id, title="Plan", capability="plan.request", params={})
    second = Task(ticket_id=ticket.id, title="Production", capability="software.generate", params={"keep": True})
    app.store.put(first)
    app.store.put(second)
    ids = agent_profiles.assign_ticket(home, app.store, ticket.id, "agent_example", training=True)
    assert set(ids) == {first.id, second.id}
    assert app.store.require(Task, first.id).params == {"agent_id": "agent_example", "agent_training": True}
    assert app.store.require(Task, second.id).params == {"keep": True, "agent_id": "agent_example", "agent_training": True}
    with pytest.raises(KeyError):
        agent_profiles.assign_ticket(home, app.store, ticket.id, "agent_unknown")


def test_withdrawing_an_entry_is_reversible_historised_and_stops_context_and_credit(tmp_path):
    agent_profiles.create_initial(tmp_path, "agent_example", profession_id="example_game", title="Concepteur interactive", mandate="Produire un jeu")
    agent_profiles.propose_methods(tmp_path, "agent_example", [_method()], source_ticket_id="tkt_0", proposed_by="local model")
    for i in (1, 2):
        agent_profiles.record_mission(tmp_path, "agent_example", _observation(f"tkt_{i}", method="method-core"))
    profile = agent_profiles.load_profile(tmp_path, "agent_example")
    assert profile["methods"][0]["status"] == "validated" and "method-core" in agent_profiles.profile_brief(profile)
    revisions = len(agent_profiles.history(tmp_path, "agent_example"))

    out = agent_profiles.set_method_withdrawn(tmp_path, "agent_example", "method-core", True, by="the owner", reason="pas d'accord")
    assert out["revision"] == revisions + 1 and out["change"]["kind"] == "method_withdrawn" and "the owner" in out["change"]["summary"]
    assert out["methods"][0]["withdrawn"]["by"] == "the owner" and out["methods"][0]["status"] == "validated"
    assert "method-core" not in agent_profiles.profile_brief(out)
    # plus de crédit ni de promotion pour une entrée retirée
    after = agent_profiles.record_mission(tmp_path, "agent_example", _observation("tkt_3", method="method-core"))
    method = after["profile"]["methods"][0]
    assert method["status"] == "validated" and [e["ticket_id"] for e in method["evidence"]] == ["tkt_1", "tkt_2"]
    # rétablir : nouvelle révision, l'historique n'est jamais effacé
    back = agent_profiles.set_method_withdrawn(tmp_path, "agent_example", "method-core", False, by="the owner")
    assert back["change"]["kind"] == "method_restored" and "withdrawn" not in back["methods"][0]
    assert "method-core" in agent_profiles.profile_brief(back)
    kinds = [r["change"]["kind"] for r in agent_profiles.history(tmp_path, "agent_example")]
    assert "method_withdrawn" in kinds and "method_restored" in kinds
    with pytest.raises(KeyError):
        agent_profiles.set_method_withdrawn(tmp_path, "agent_example", "inconnue", True)
