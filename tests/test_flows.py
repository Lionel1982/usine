"""16/12, owner's mission: a direct request of an application goes first and takes the card (in the middle of a
generation, unless waiting is cheaper), applications have their own backlog, and nothing cut counts as a failure."""

import json
import time

import pytest
from test_orchestration import new_ticket, py_component
from test_web import call, srv  # noqa: F401  (fixture)

from usine import flows, host, preempt
from usine import orchestrator as O
from usine.app import build
from usine.builtins import comfy
from usine.config import load
from usine.contracts import Project, Task, TaskStatus, Ticket


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    yield app
    app.close()


@pytest.mark.parametrize(
    ("remaining", "same", "action"),
    [
        (15, False, "wait"),  # "attends 20 secondes et je libère la place"
        (35, False, "cut"),
        (35, True, "wait"),  # same model: cutting would unload what we load again
        (60, True, "cut"),
        (None, True, "cut"),  # nobody knows when it ends
    ],
)
def test_wait_or_cut(remaining, same, action):
    assert preempt.decide(remaining, load_s=17, same_model=same).action == action


def test_load_times_are_the_median_of_real_loads(tmp_path):
    journal = tmp_path / "repos" / "game" / "ia_appels.jsonl"
    journal.parent.mkdir(parents=True)
    rows = [{"modele": "m", "chargement_s": s} for s in (10.0, 12.0, 30.0, 0.1)]
    journal.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    assert preempt.load_times(tmp_path) == {"m": 12.0}


def test_a_direct_request_goes_first_whatever_the_priorities(u):
    py_component(u, "gen", "text.generate", lambda ctx: {})
    old, live = new_ticket(u), new_ticket(u)
    live = u.store.require(Ticket, live.id)
    live.flow = flows.LIVE
    live.priority = 9
    u.store.put(live)
    u.engine.add_tasks(old.id, [Task(ticket_id=old.id, title="background", capability="text.generate", priority=1)])
    u.engine.add_tasks(live.id, [Task(ticket_id=live.id, title="direct", capability="text.generate")])
    u.orchestrator.run_until_idle(10)
    started = [e.ticket_id for e in sorted(u.store.events(), key=lambda e: e.id) if e.type == "run.started"]
    assert started == [live.id, old.id]


def test_work_cut_for_a_direct_request_comes_back_and_counts_no_attempt(u):
    calls = []

    def once_cut(ctx):
        calls.append(ctx.task.attempts)
        if len(calls) == 1:
            raise host.CardStopped("a direct request takes the card")
        return {}

    py_component(u, "gen", "text.generate", once_cut)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Write", capability="text.generate")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    task = u.store.require(Task, a.id)
    assert task.status == TaskStatus.SUCCEEDED and calls == [1, 1] and task.excluded_components == []


def _held(monkeypatch, since_ago, usual, model="m"):
    stopped, since = [], time.time() - since_ago
    monkeypatch.setattr(O, "card_info", lambda: {"since": since, "role": "développeur", "model": model, "title": "night code"})
    monkeypatch.setattr(O, "usual_hold", lambda role, m: usual)
    monkeypatch.setattr(O, "stop_card", stopped.append)
    return stopped


@pytest.mark.parametrize(("since_ago", "usual", "action"), [(95, 100, "wait"), (10, 300, "cut"), (10, None, "cut")])
def test_the_generation_on_the_card_is_cut_unless_it_ends_in_a_moment(u, monkeypatch, since_ago, usual, action):
    py_component(u, "gen", "text.generate", lambda ctx: {})
    stopped = _held(monkeypatch, since_ago, usual)
    head = new_ticket(u)
    head.flow = flows.LIVE
    u.store.put(head)
    task = Task(ticket_id=head.id, title="x", capability="text.generate")
    u.orchestrator._make_room(task, head)
    u.orchestrator._make_room(task, head)  # asked again while waiting: no second cut, no second event
    assert u.orchestrator.last_preempt["action"] == action
    assert len(stopped) == (action == "cut")
    assert [e.type for e in u.store.events(ticket_id=head.id)].count("card.preempt") == 1


def test_a_cut_loop_is_stopped_by_the_breaker(u, monkeypatch):
    """17/12: a head ticket cut its occupant 6581 times in 2 h (Ollama loaded and killed a 26B model every second)."""
    py_component(u, "gen", "text.generate", lambda ctx: {})
    stopped = []
    monkeypatch.setattr(O, "usual_hold", lambda role, m: None)
    monkeypatch.setattr(O, "stop_card", stopped.append)
    head = new_ticket(u)
    head.flow = flows.LIVE
    u.store.put(head)
    task = Task(ticket_id=head.id, title="x", capability="text.generate")
    for i in range(30):  # each pass finds a new occupant (a new load of the card)
        monkeypatch.setattr(O, "card_info", lambda i=i: {"since": time.time() + i, "role": "juge", "model": "m", "title": "t"})
        u.orchestrator._make_room(task, head)
    assert len(stopped) == O.Orchestrator.CUT_LIMIT


def test_a_media_step_stops_between_two_prompts_or_when_the_wait_is_over():
    c = comfy.Comfy()
    c.ticket_id = "T-cut"
    host.request_cut("T-cut", "a direct request takes the card", wait_s=60)
    try:
        c._give_place()  # mid-prompt, the wait is not over: it goes on
        with pytest.raises(host.CardStopped):
            c._give_place(boundary=True)
    finally:
        host.clear_cut("T-cut")
    c._give_place(boundary=True)


def test_an_application_sends_a_direct_request_and_its_backlog(srv, tmp_path):  # noqa: F811
    u, base = srv
    shared = tmp_path / "shared_backlog.json"
    shared.write_text('{"items": []}', encoding="utf-8")
    u.store.put(Project(id="game", name="Game", settings={"repo": {"app": "game", "backlog": str(shared)}}))
    assert call(base, "/api/apps/status")["busy"] is False
    res = call(base, "/api/apps/game/requests", {"text": "An icon of a sword, now"})
    assert u.store.require(Ticket, res["ticket_id"]).flow == flows.LIVE and res["eta_minutes"] >= 1
    assert call(base, f"/api/apps/game/requests/{res['ticket_id']}")["status"] == "active"
    added = call(base, "/api/apps/game/backlog", {"title": "The shop crashes", "kind": "bug"})
    box = call(base, "/api/apps/game/backlog")
    assert added["queued"] and box["level"] == 1 and [i["id"] for i in box["items"]] == [added["id"]]
    assert shared.read_text(encoding="utf-8") == '{"items": []}'  # the shared file is never written
    assert call(base, "/api/overview")["active_tickets"]


def test_backlog_of_an_application_and_its_gauge(tmp_path):
    item = flows.add_app_item(tmp_path, "game", "  Crash on load ", "steps", "bug")
    assert item["id"] == "A001" and flows.add_app_item(tmp_path, "studio", "Dark mode", kind="improvement")["id"] == "A002"
    assert [i["id"] for i in flows.app_items(tmp_path, "game")] == ["A001"]
    assert flows.open_items(flows.app_items(tmp_path, "game"), "game", [], []) == [item]
    assert flows.open_items([item], "game", [], ["A001"]) == []
    with pytest.raises(ValueError):
        flows.add_app_item(tmp_path, "../x", "t")
    assert [flows.gauge_level(n) for n in (0, 1, 3, 6, 13, 99)] == [0, 1, 2, 3, 4, 5]


def test_the_application_gauge_counts_every_living_request_and_shows_the_blocked_in_red():
    assert flows.living_gauge(4, 2) == {"level": 4, "open": 4, "blocked": 2}
    assert flows.living_gauge(0, 0) == {"level": 0, "open": 0, "blocked": 0}
    assert flows.living_gauge(9, 9)["level"] == 5


# ------------------------------------------------------------------ 17/12: the nature of a request (bug / modification / nouveauté)


def test_request_kind_is_kept_routed_and_briefed(srv):  # noqa: F811
    u, base = srv
    u.store.put(Project(id="app1", name="App", settings={"repo": {"app": "app1"}}))
    u.store.put(Project(id="plain", name="Plain"))
    bug = call(base, "/api/requests", {"title": "Le bouton plante", "text": "il ne répond plus", "project_id": "app1", "kind": "bug"})
    assert bug["ticket"]["kind"] == "bug" and bug["ticket"]["flow"] == "app_code"
    plan = u.store.find(Task, ticket_id=bug["ticket"]["id"])[0]
    assert plan.inputs["line"] == "code" and plan.inputs["request"].startswith("Request type: BUG")
    assert u.store.require(Ticket, bug["ticket"]["id"]).goal == bug["request"]["text"]  # the list keeps the user's own words
    new = call(base, "/api/requests", {"text": "un jeu", "project_id": "app1", "kind": "nouveaute"})
    assert new["ticket"]["kind"] == "nouveaute" and new["ticket"]["flow"] == "project"
    mod = call(base, "/api/requests", {"text": "change la couleur", "project_id": "plain", "kind": "modification"})
    assert mod["ticket"]["flow"] == "project"  # no code factory behind this project
    assert call(base, "/api/requests", {"text": "x"})["ticket"]["kind"] == ""
    with pytest.raises(AssertionError):
        call(base, "/api/requests", {"text": "x", "kind": "urgent"})
    subjects = {s["ticket_id"]: s for s in call(base, "/api/subjects")}
    assert subjects[bug["ticket"]["id"]]["kind"] == "bug"
