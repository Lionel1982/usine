"""EPIC-L minimal: evidence-based agent profile, status ladder, rollback and Planner prompt."""

from __future__ import annotations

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
