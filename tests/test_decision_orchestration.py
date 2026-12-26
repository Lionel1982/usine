"""PLAN-002/003/004 and ORCH-001: capability staffing, criticality, retry comparison."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from usine import agent_profiles, arbitration, attempts, explain, meta, patterns, staffing
from usine.app import build
from usine.builtins import planner
from usine.config import load
from usine.contracts import Artifact, ResourceRequirements, Task, TaskStatus, Ticket, TicketStatus


@pytest.fixture
def app(tmp_path):
    a = build(load(tmp_path / "home"))
    try:
        yield a
    finally:
        a.close()


CATALOGUE = {
    "software.generate": {"components": ["builtin.software-generator"]},
    "software.test": {"components": ["builtin.software-tester"]},
    "product.blueprint": {"components": ["builtin.planner"]},
    "media.image": {"components": ["mcp.comfyui"]},
}


def _profiles(home):
    agent_profiles.create_initial(
        home, "agent_game", profession_id="game_designer", title="Concepteur de jeux interactifs",
        mandate="Concevoir des jeux", specialties=["jeu interactif"],
        required_capabilities=["software.generate", "product.blueprint"],
    )
    agent_profiles.create_initial(
        home, "agent_art", profession_id="graphic_designer", title="Graphiste",
        mandate="Créer des images", required_capabilities=["media.image"],
    )


def test_staffing_decision_assigns_complementary_roles_and_reports_missing(tmp_path):
    _profiles(tmp_path)
    raw = {
        "primary_profession": {"profession_id": "game_designer", "why": "concevoir le jeu"},
        "required_capabilities": ["software.generate", "media.image", "audio.music"],
        "complementary_professions": [
            {"profession_id": "graphic_designer", "capabilities": ["media.image"], "why": "illustrations"},
            {"profession_id": "developpeur", "title": "Développeur", "capabilities": ["software.test"]},
        ],
        "missing_capabilities": ["audio.music"],
        "rationale": "un jeu demande plusieurs métiers",
    }
    decision = staffing.normalise_decision(
        raw, home=tmp_path, request="Fais un jeu interactif", catalogue=CATALOGUE,
        task_capabilities=["software.generate", "media.image", "audio.music"],
    )
    assert decision["state"] == "partial"
    assert decision["primary"]["agent_id"] == "agent_game"
    assert decision["primary"]["profession_id"] == "game_designer"
    graphic = next(r for r in decision["complementary"] if r["profession_id"] == "graphic_designer")
    assert graphic["agent_id"] == "agent_art" and graphic["capabilities"] == ["media.image"]
    developer = next(r for r in decision["complementary"] if r["profession_id"] == "developpeur")
    assert developer["agent_id"] is None and developer["available"] is False
    assert "audio.music" in decision["missing_capabilities"]
    assert "software.test" not in decision["missing_capabilities"], "la capacité existe même si aucun agent ne la porte"
    providers = {row["capability"]: row["providers"] for row in decision["required_capabilities"]}
    assert providers["software.generate"] == ["builtin.software-generator"]
    assert providers["media.image"] == ["mcp.comfyui"]
    assert providers["software.test"] == ["builtin.software-tester"]

    tasks = [
        {"id": "t_code", "capability": "software.generate", "params": {}},
        {"id": "t_art", "capability": "media.image", "params": {}},
        {"id": "t_sound", "capability": "audio.music", "params": {}},
    ]
    assignment = staffing.assign_agents(decision, tasks)
    assert tasks[0]["params"]["agent_id"] == "agent_game"
    assert tasks[1]["params"]["agent_id"] == "agent_art"
    assert "agent_id" not in tasks[2]["params"]
    assert assignment["unassigned"] == ["t_sound"]


def test_staffing_reports_ambiguity_and_never_picks_one_agent(tmp_path):
    _profiles(tmp_path)
    agent_profiles.create_initial(
        tmp_path, "agent_game_2", profession_id="game_designer", title="Concepteur de jeux interactifs",
        mandate="Concevoir des jeux", required_capabilities=["software.generate"],
    )
    decision = staffing.normalise_decision(
        {"primary_profession": {"profession_id": "game_designer"}}, home=tmp_path,
        request="Fais un jeu", catalogue=CATALOGUE, task_capabilities=["software.generate"],
    )
    assert decision["state"] == "ambiguous"
    assert decision["primary"]["agent_id"] is None
    assert decision["ambiguities"][0]["kind"] == "ambiguous_primary_agent"
    assert set(decision["ambiguities"][0]["candidates"]) == {"agent_game", "agent_game_2"}
    tasks = [{"id": "t_code", "capability": "software.generate", "params": {}}]
    assert staffing.assign_agents(decision, tasks)["assigned"] == {}


def test_staffing_fallback_without_planner_proposal_uses_task_capabilities(tmp_path):
    _profiles(tmp_path)
    decision = staffing.normalise_decision(
        None, home=tmp_path, request="Fais un jeu interactif",
        catalogue=CATALOGUE, task_capabilities=["software.generate", "media.image"],
    )
    assert decision["primary"]["agent_id"] == "agent_game"
    assert decision["state"] == "resolved"
    assert [r["agent_id"] for r in decision["complementary"]] == ["agent_art"]
    tasks = [
        {"id": "t_code", "capability": "software.generate", "params": {}},
        {"id": "t_art", "capability": "media.image", "params": {}},
    ]
    staffing.assign_agents(decision, tasks)
    assert tasks[0]["params"]["agent_id"] == "agent_game"
    assert tasks[1]["params"]["agent_id"] == "agent_art"


def _planner_ctx(app, task, *, params=None, catalogue=None):
    return SimpleNamespace(
        inputs={"request": "Fais un jeu interactif", "project_id": None, "attachments": []},
        params=params or {}, settings=app.settings, task=task,
        catalogue=catalogue or {**CATALOGUE, "deliver.package": {}},
        artifacts=SimpleNamespace(store=app.store),
        save_json=lambda name, obj, **kw: app.artifacts.put_json(name, obj, ticket_id=task.ticket_id, **kw),
    )


def _plan_answer(task, *, staffing_decision=None):
    answer = {
        "title": "Jeu", "spec": "Un petit jeu", "acceptance": ["jouable"], "unknowns": [], "recipe": "",
        "subgoals": [],
        "tasks": [
            {"key": "code", "title": "Écrire le jeu", "capability": "software.generate",
             "criticality": "obligatoire", "deferable": False, "criticality_why": "sans code, pas de jeu"},
            {"key": "art", "title": "Créer l'illustration", "capability": "media.image",
             "criticality": "facultative", "deferable": True, "criticality_why": "variation décorative"},
        ],
    }
    if staffing_decision is not None:
        answer["staffing"] = staffing_decision
    return answer


def test_planner_makes_staffing_observable_and_assigns_complementary_agents(app, monkeypatch):
    home = app.settings.home
    _profiles(home)
    ticket = app.engine.create_ticket("Fais un jeu interactif")
    task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
    raw = {
        "primary_profession": {"profession_id": "game_designer", "agent_id": "agent_game", "why": "conception"},
        "required_capabilities": ["software.generate", "media.image"],
        "complementary_professions": [{"profession_id": "graphic_designer", "agent_id": "agent_art", "capabilities": ["media.image"]}],
        "rationale": "le jeu combine code et illustrations",
    }
    prompts = []
    monkeypatch.setattr(planner, "ask_json", lambda ctx, role, prompt, schema, system="", **kw: prompts.append(prompt) or _plan_answer(task, staffing_decision=raw))
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    result = planner.plan(_planner_ctx(app, task))
    assert any("STAFFING DECISION" in p for p in prompts)
    assert result.outputs["staffing"]["primary"]["agent_id"] == "agent_game"
    assert result.outputs["staffing"]["state"] == "resolved"
    by_cap = {t["capability"]: t for t in result.new_tasks}
    assert by_cap["software.generate"]["params"]["agent_id"] == "agent_game"
    assert by_cap["media.image"]["params"]["agent_id"] == "agent_art"
    assert by_cap["software.generate"]["params"]["criticality"] == "obligatoire"
    assert by_cap["media.image"]["params"]["deferable"] is True
    artifacts = app.store.find(Artifact, ticket_id=ticket.id)
    assert any(a.name == "planning/staffing.json" for a in artifacts)
    assert app.store.meta_get("pattern.ticket." + ticket.id)
    explained = explain.ticket_explanation(app.store, ticket.id, str(home))
    assert explained["staffing"]["primary"]["agent_id"] == "agent_game"


def test_arbitration_orders_criticality_over_numeric_task_priority_and_explains(tmp_path):
    from usine.engine import Engine
    from usine.store import Store

    eng = Engine(Store(tmp_path / "usine.db"))
    ticket = eng.create_ticket("Arbitrage")
    eng.activate(ticket.id)
    optional = Task(ticket_id=ticket.id, title="Bonus", capability="text.generate", priority=0,
                    params={"criticality": "facultative", "deferable": True, "criticality_why": "bonus"})
    mandatory = Task(ticket_id=ticket.id, title="Preuve obligatoire", capability="text.generate", priority=8,
                     params={"criticality": "obligatoire", "criticality_why": "exigée avant livraison"})
    first = Task(ticket_id=ticket.id, title="Suite 1", capability="text.generate", depends_on=[mandatory.id])
    second = Task(ticket_id=ticket.id, title="Suite 2", capability="text.generate", depends_on=[mandatory.id])
    eng.add_tasks(ticket.id, [optional, mandatory, first, second])
    ready = eng.ready_tasks()
    assert ready[0].id == mandatory.id, "une tâche obligatoire passe avant une facultative mieux notée"
    current = eng.store.require(Ticket, ticket.id)
    tasks = eng.store.find(Task, ticket_id=ticket.id)
    info = arbitration.describe(mandatory, tasks, current)
    assert info["criticality"] == "obligatoire" and info["blocking_count"] == 2
    assert info["deferable"] is False
    advice = arbitration.describe(optional, tasks, current)
    assert advice["criticality"] == "facultative" and advice["deferable"] is True
    heavy = Task(ticket_id=ticket.id, title="GPU", capability="text.generate",
                 requirements=ResourceRequirements(gpu_vram_mb=8192, exclusive=["comfyui"]))
    heavy_info = arbitration.describe(heavy, tasks + [heavy], current)
    assert heavy_info["resource_cost"] == "élevée" and "GPU 8192 Mo" in heavy_info["resource_reasons"][0]


def test_explanation_and_improvement_tasks_expose_arbitration(app):
    from usine import improvements
    from usine.contracts import TaskStatus

    ticket = app.engine.create_ticket("Amélioration")
    app.engine.activate(ticket.id)
    task = Task(ticket_id=ticket.id, title="Écrire", capability="software.generate", status=TaskStatus.SUCCEEDED,
                params={"criticality": "obligatoire", "criticality_why": "contrat"})
    app.store.put(task)
    app.engine.refresh(ticket.id)
    out = explain.ticket_explanation(app.store, ticket.id, str(app.settings.home))
    assert out["steps"][0]["criticality"] == "obligatoire"
    assert "débloque" in out["steps"][0]["arbitration_why"] or "criticité" in out["steps"][0]["arbitration_why"]
    proposal = improvements.propose(
        app.store, ticket.id, gap_key="test", title="Corriger", objective="Corriger", justification="Preuve",
        task={"title": "Corriger", "capability": "software.generate"}, criticality="bloquante", required=True,
    )
    improvements.arbitrate(app.store, ticket.id, [{"id": proposal["id"], "accepted": True, "reason": "ok"}])
    new_tasks, _ = improvements.schedule_accepted(app.store, ticket.id, after_task_id=task.id)
    assert new_tasks and new_tasks[0]["params"]["criticality"] == "obligatoire"
    assert new_tasks[0]["params"]["criticality_why"].startswith("amélioration acceptée")


def test_tick_emits_a_traceable_arbitration_decision_for_a_started_task(app, monkeypatch):
    ticket = app.engine.create_ticket("Priorité tracée")
    app.engine.activate(ticket.id)
    task = Task(ticket_id=ticket.id, title="Preuve obligatoire", capability="text.generate",
                params={"criticality": "obligatoire", "criticality_why": "exigée avant livraison"})
    app.engine.add_tasks(ticket.id, [task])
    orch = app.orchestrator
    monkeypatch.setattr(orch, "_machine_guard", lambda: False)
    monkeypatch.setattr(orch, "_check_pause", lambda: False)
    monkeypatch.setattr(orch, "_autonomy_tick", lambda: None)
    monkeypatch.setattr(orch, "_meta_tick", lambda: None)
    monkeypatch.setattr(orch, "_try_start", lambda _task: True)
    assert orch.tick() == 1
    events = [e for e in app.store.events(ticket_id=ticket.id) if e.type == "task.arbitrated"]
    assert len(events) == 1
    assert events[0].task_id == task.id and events[0].data["criticality"] == "obligatoire"


def _progress(criteria):
    return {"schema": meta.SCHEMA_PROGRESS, "ticket_id": "x", "criteria": criteria}


def test_replan_snapshots_attempt_one_and_compares_two_strategies(app):
    ticket = app.engine.create_ticket("Faire un jeu")
    app.engine.activate(ticket.id)
    app.store.meta_set(meta.PROGRESS_KEY.format(tid=ticket.id), _progress([
        {"id": "crit_01", "text": "Le jeu est jouable", "required": True, "status": "unsatisfied"},
        {"id": "crit_02", "text": "Le titre s'affiche", "required": True, "status": "unsatisfied"},
    ]))
    app.store.put(Task(ticket_id=ticket.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED, priority=0))
    app.store.put(Task(ticket_id=ticket.id, title="Code", capability="software.generate", status=TaskStatus.FAILED,
                      status_reason="méthode inadaptée"))
    app.engine.refresh(ticket.id)
    tasks = app.store.find(Task, ticket_id=ticket.id)
    replans = [t for t in tasks if t.capability == "plan.request" and t.params.get("replan")]
    assert len(replans) == 1
    retry = replans[0]
    assert retry.params["alternate_pattern"] != retry.params["replan_from_pattern"]
    row = app.store.meta_get(attempts.KEY + ticket.id)
    assert row is not None and row["baseline"]["criteria"]["required"] == 2
    assert row["retry"]["pattern"] == retry.params["alternate_pattern"]

    # Second attempt succeeds on one required criterion and completes the ticket.
    app.engine._set_task(retry, TaskStatus.SUCCEEDED, "plan alternatif")
    app.store.put(Task(ticket_id=ticket.id, title="Code v2", capability="software.generate", status=TaskStatus.SUCCEEDED))
    app.store.meta_set(meta.PROGRESS_KEY.format(tid=ticket.id), _progress([
        {"id": "crit_01", "text": "Le jeu est jouable", "required": True, "status": "satisfied"},
        {"id": "crit_02", "text": "Le titre s'affiche", "required": True, "status": "unsatisfied"},
    ]))
    app.engine.refresh(ticket.id)
    assert app.store.require(Ticket, ticket.id).status == TicketStatus.DONE
    host = SimpleNamespace(engine=app.engine, artifacts=app.artifacts, home=app.settings.home)
    compared = attempts.collect_finished(host)
    assert len(compared) == 1
    result = compared[0]
    assert result["verdict"] == "retry_better" and result["criteria_delta"] == 1
    assert result["comparison_basis"]["same_required_criteria"] is True
    assert result["baseline"]["pattern"] == "plan_execute"
    assert result["retry"]["pattern"] == "supervisor"
    assert attempts.collect_finished(host) == []
    assert explain.ticket_explanation(app.store, ticket.id, str(app.settings.home))["attempt_comparison"]["verdict"] == "retry_better"


def test_planner_uses_alternate_pattern_on_replan(app, monkeypatch):
    ticket = app.engine.create_ticket("Faire un jeu")
    task = Task(ticket_id=ticket.id, title="Replan", capability="plan.request", params={"replan": "échec de l'essai 1"})
    monkeypatch.setattr(planner, "ask_json", lambda *a, **k: {
        "title": "Jeu", "spec": "Autre plan", "acceptance": ["jouable"], "unknowns": [], "recipe": "",
        "subgoals": [], "tasks": [{"key": "code", "title": "Écrire", "capability": "software.generate"}],
    })
    monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
    result = planner.plan(_planner_ctx(app, task, params={"replan": "échec de l'essai 1", "alternate_pattern": "supervisor"}))
    assert result.outputs["pattern"] == "supervisor"
    assert patterns.pattern_of(app.store, ticket.id) == "supervisor"


def test_replan_keeps_succeeded_task_and_does_not_recreate_it(app):
    ticket = app.engine.create_ticket("Replan sans refaire le travail réussi")
    app.engine.activate(ticket.id)
    app.store.meta_set(meta.PROGRESS_KEY.format(tid=ticket.id), _progress([
        {"id": "crit_01", "text": "Le résultat est correct", "required": True, "status": "unsatisfied"},
    ]))
    app.store.put(Task(ticket_id=ticket.id, title="Plan", capability="plan.request", status=TaskStatus.SUCCEEDED))
    good = Task(ticket_id=ticket.id, title="Déjà réussi", capability="media.image", status=TaskStatus.SUCCEEDED)
    app.store.put(good)
    app.store.put(Task(ticket_id=ticket.id, title="Échec", capability="software.test", status=TaskStatus.FAILED,
                       status_reason="méthode inadaptée"))
    app.engine.refresh(ticket.id)
    tasks = app.store.find(Task, ticket_id=ticket.id)
    assert any(t.capability == "plan.request" and t.params.get("replan") for t in tasks)
    assert [t.id for t in tasks if t.id == good.id] == [good.id]
    assert app.store.require(Task, good.id).status == TaskStatus.SUCCEEDED


MULTI_REQUEST = (
    "Une figurine 3D d'une aventurière elfe à partir d'une image, "
    "avec une page web de présentation et une musique d'ambiance"
)


def _plan_with_selection_mode(tmp_path, monkeypatch, mode):
    import json as _json

    from usine import team_selection

    monkeypatch.setattr(team_selection, "BACKGROUND_OBSERVATION", False)
    application = build(load(tmp_path / f"home-{mode}"))
    try:
        folder = application.settings.home / "equipe"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "regles.json").write_text(_json.dumps({"selection": {"mode": mode}}), encoding="utf-8")
        ticket = application.engine.create_ticket(MULTI_REQUEST)
        task = Task(ticket_id=ticket.id, title="plan", capability="plan.request")
        monkeypatch.setattr(planner, "ask_json", lambda *a, **k: _plan_answer(task))
        monkeypatch.setattr(planner, "choose_line", lambda *a: SimpleNamespace(sure=False, line="unknown", why=""))
        ctx = _planner_ctx(application, task)
        ctx.inputs["request"] = MULTI_REQUEST
        result = planner.plan(ctx)
        observed = application.store.events(ticket_id=ticket.id, type="team.selection.observed")
        tasks = [(t["title"], t["capability"]) for t in result.new_tasks]
        return result.outputs["pattern"], tasks, observed, patterns.pattern_of(application.store, ticket.id)
    finally:
        application.close()


def test_observation_mode_keeps_exactly_the_current_plan_and_logs_the_recommendation(tmp_path, monkeypatch):
    off_pattern, off_tasks, off_events, _ = _plan_with_selection_mode(tmp_path, monkeypatch, "off")
    observe_pattern, observe_tasks, observe_events, stored = _plan_with_selection_mode(tmp_path, monkeypatch, "observe")
    assert off_pattern == observe_pattern == patterns.choose(MULTI_REQUEST) == stored
    assert off_tasks == observe_tasks
    assert off_events == []
    assert len(observe_events) == 1
    data = observe_events[0].data
    assert data["applied_pattern"] == observe_pattern and data["mode"] == "observe"
    assert data["recommended_pattern"] in patterns.PATTERNS
    assert data["compute_ms"] >= 0 and "team" in data and "scores" in data
