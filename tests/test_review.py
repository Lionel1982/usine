"""16/12, owner: at the end of a development a judge names experts, each gives an opinion (blocker, improvement,
suggestion), a blocker that holds is made again, and the owner has the last word."""

import pytest
from test_orchestration import py_component

from usine import followup, review
from usine.adapters import Result
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus
from usine.web import Api

SAYS: dict = {}


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    SAYS.clear()
    SAYS.update(blockers=1, changes=[])

    def model(ctx, role, prompt, schema, **kw):
        if schema is review.PANEL_SCHEMA:
            return {"experts": [{"name": "Expert graphiste", "focus": "look"}, {"name": "Game designer", "focus": "rules"}]}
        if schema is review.VERDICT_SCHEMA:
            return {"decisions": [{"number": 1, "upheld": True, "reason": "seen in the file"}]}
        if "Game designer" in prompt.split("\n")[0]:
            return {"summary": "fine", "items": [{"kind": "suggest", "text": "a second level"}]}
        items = [{"kind": "improve", "text": "bigger pictures"}]
        if SAYS["blockers"]:
            SAYS["blockers"] -= 1
            items = [{"kind": "block", "text": "no picture", "argument": "index.html shows none"}]
        return {"summary": "seen", "items": items}

    monkeypatch.setattr(review, "ask_json", model)
    for cid in ("builtin.judge", "builtin.expert", "builtin.verdict"):
        app.registry.components[cid].requirements.gpu_vram_mb = 0
        app.registry.components[cid].requirements.exclusive = []
        app.registry.components[cid].execution.config.pop("check", None)

    def change(ctx):
        SAYS["changes"].append(ctx.params["instruction"])
        ctx.save_text("app/index.html", f"<img> {len(SAYS['changes'])}")
        return Result(outputs={"files": ["index.html"], "summary": "done"})

    # a next version is planned by the planner: a stand-in that plans nothing, so no real model is ever called
    py_component(app, "no-planner", "plan.request", lambda ctx: Result(outputs={}))
    for cid in ("builtin.planner", "builtin.software-changer", "builtin.software-tester"):
        app.registry.set_enabled(cid, False)
    py_component(app, "changer", "software.change", change)
    py_component(app, "tester", "software.test", lambda ctx: Result(outputs={"passed": True}))
    yield app
    app.close()


def reviewed_game(u):
    """A ticket with a written program, followed by the judge."""
    t = u.engine.create_ticket("Mini creature game")
    u.engine.activate(t.id)
    write = Task(ticket_id=t.id, title="write", capability="software.change", params={"instruction": "write it"})
    judge = Task(ticket_id=t.id, title="Juge", capability="review.panel", depends_on=[write.id])
    u.engine.add_tasks(t.id, [write, judge])
    u.orchestrator.run_until_idle(60)
    return u.store.require(Ticket, t.id)


def test_a_blocker_that_holds_is_made_again_then_reviewed_again(u):
    t = reviewed_game(u)
    assert t.status == TicketStatus.DONE
    seen = review.view(u.store, t.id)
    assert [v["decision"] for v in sorted(seen["verdicts"], key=lambda v: v["round"])] == ["redo", "accepted"]
    assert "no picture" in SAYS["changes"][-1] and len(SAYS["changes"]) == 2
    assert {o["expert"] for o in seen["opinions"]} == {"Expert graphiste", "Game designer"}
    # accepted with an improvement: the next version started by itself, once
    assert [v["version"] for v in followup.versions(u.store, t.id)] == [1, 2]


def test_blockers_never_loop_for_ever(u):
    SAYS["blockers"] = 99
    t = reviewed_game(u)
    # the same blocker upheld again and again: the loop detector stops it well before MAX_REDOS (one change, two redos)
    assert t.status == TicketStatus.DONE and len(SAYS["changes"]) == 3 < 1 + review.MAX_REDOS
    assert "change the approach" in SAYS["changes"][-1] and "change the approach" not in SAYS["changes"][1]
    last = max(review.view(u.store, t.id)["verdicts"], key=lambda v: v["round"])
    assert last["decision"] == "reservations" and last["upheld"]
    assert last["loop_detected"] is True
    assert followup.versions(u.store, t.id) == []


def test_the_owner_contests_ignores_or_has_it_made_again(u):
    SAYS["blockers"] = 0
    old = reviewed_game(u)
    graphic = next(o for o in review.view(u.store, old.id)["opinions"] if o["expert"] == "Expert graphiste")
    api = Api(u)
    SAYS["blockers"] = 1
    new = api.ticket_action(old.id, {"action": "review", "what": "contest", "task": graphic["task"], "text": "it is ugly"})
    assert new["id"] != old.id  # the delivery is frozen: the expert looks again in the next version
    first = next(t for t in u.store.find(Task, ticket_id=new["id"]) if t.capability == "review.expert")
    assert first.params["remark"] == "it is ugly" and first.params["previous"]["items"]
    u.orchestrator.run_until_idle(60)
    assert u.store.require(Ticket, new["id"]).status == TicketStatus.DONE and "no picture" in SAYS["changes"][-1]
    again = api.ticket_action(new["id"], {"action": "review", "what": "redo", "text": "make it blue"})
    assert "make it blue" in next(t for t in u.store.find(Task, ticket_id=again["id"])).inputs["request"]
    api.ticket_action(old.id, {"action": "review", "what": "ignore", "task": graphic["task"]})
    assert next(o for o in api.ticket(old.id)["review"]["opinions"] if o["task"] == graphic["task"])["ignored"]


def test_an_ignored_opinion_does_not_count_and_a_delivery_can_be_sent_to_the_judge(u):
    SAYS["blockers"] = 0
    t = u.engine.create_ticket("game")
    u.engine.activate(t.id)
    write = Task(ticket_id=t.id, title="write", capability="software.change", params={"instruction": "write it"})
    u.engine.add_tasks(t.id, [write])
    u.orchestrator.run_until_idle(20)
    new = review.start(u.engine, u.artifacts, t.id)
    assert [x.capability for x in u.store.find(Task, ticket_id=new.id)] == ["review.panel"]
    u.orchestrator.run_until_idle(60)
    assert all(x.status == TaskStatus.SUCCEEDED for x in u.store.find(Task, ticket_id=new.id))


def test_an_expert_with_pictures_really_reaches_the_model(monkeypatch):
    """16/12: the expert passed images to a helper that did not take them; the tests above replace that helper."""
    from types import SimpleNamespace

    from usine.builtins import llm

    seen = {}

    def answer(ctx, role, prompt, **kw):
        seen.update(kw, role=role)
        return SimpleNamespace(text='{"ok": true}', raw={}, retried_without_format=False)

    monkeypatch.setattr(llm, "ask_model", answer)
    ctx = SimpleNamespace(params={}, settings=None, log=lambda *_: None)
    assert llm.ask_json(ctx, "planner", "look", {"type": "object"}, images=["abc"]) == {"ok": True}
    assert seen["images"] == ["abc"] and seen["model"] == llm.DEFAULT_MODELS["vision"]
