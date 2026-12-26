"""16/12: one card slot. What holds it is known, can be stopped, and nobody slips in between two steps of a more urgent request."""

import threading
import time

import pytest

from usine import drain, host


class _Gate(host.GpuGate):
    def __init__(self):  # no real card: only the desk is under test
        pass

    def enter(self, label):
        return None


def _hold_in_thread(name, seen, release, **info):
    def run():
        try:
            with host.job(**info), _Gate().hold("usine gemma"):
                seen["info"] = host.card_info()
                release.wait(10)
        except host.CardStopped as e:
            seen["stopped"] = str(e)

    t = threading.Thread(target=run, name=name)
    t.start()
    while "info" not in seen:
        time.sleep(0.01)
    return t


@pytest.fixture(autouse=True)
def no_runner_killed(monkeypatch):
    monkeypatch.setattr(host, "_kill_runners", lambda: None)
    host._special_wanted_until = 0.0
    yield
    host._special_wanted_until = 0.0
    host.set_code_hold_file(None)


def test_the_holder_is_named_and_can_be_stopped():
    seen, release = {}, threading.Event()
    t = _hold_in_thread("run-1", seen, release, ticket_id="tkt_x", title="Mini jeu", role="planner")
    assert seen["info"]["owner"] == "special" and seen["info"]["title"] == "Mini jeu" and seen["info"]["role"] == "planner"
    assert host.stop_card("arrêté")["ticket_id"] == "tkt_x"
    release.set()
    t.join(10)
    assert seen["stopped"] == "arrêté" and host.card_info() is None


def test_ticket_writing_gives_way_to_a_request_but_development_does_not():
    for role, stopped in (("rédacteur (E078)", True), ("développeur", False)):
        seen, release = {}, threading.Event()
        t = _hold_in_thread("ticket-loop", seen, release, role=role)
        host.want_card(5)
        release.set()
        t.join(10)
        assert ("stopped" in seen) is stopped
        host._special_wanted_until = 0.0


def test_a_stopped_code_factory_stays_off_the_card(tmp_path, monkeypatch):
    host.set_code_hold_file(tmp_path / "stop")
    host.hold_code(True)
    got = []

    def run():
        with host._take_card():
            got.append(1)

    t = threading.Thread(target=run, name="ticket-loop")
    t.start()
    time.sleep(1.5)
    assert not got
    host.hold_code(False)
    t.join(10)
    assert got


def test_a_restart_does_not_wait_behind_a_request(monkeypatch):
    host.want_card(30)
    drain.requested.set()
    out = []

    def run():
        try:
            with host._take_card():
                out.append("got")
        except host.CardStopped:
            out.append("stopped")

    t = threading.Thread(target=run, name="ticket-loop")
    t.start()
    t.join(10)
    drain.requested.clear()
    assert out == ["stopped"]


# ---- strict order on the card -------------------------------------------------------------------


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    app.orchestrator.gate = None
    yield app
    app.close()


def _component(u, cid, cap, fn, gpu):
    from usine.adapters import register
    from usine.contracts import ComponentManifest

    register(cid, fn)
    u.registry.register(
        ComponentManifest(
            id=cid,
            kind="script",
            capabilities=[{"name": cap, "quality": 0.5}],
            execution={"adapter": "python", "config": {"callable": cid}},
            requirements={"gpu_vram_mb": 12000 if gpu else 0},
        )
    )


def _ticket(u, title, priority, caps):
    from usine.contracts import Task

    t = u.engine.create_ticket(title, priority=priority)
    u.engine.activate(t.id)
    tasks = []
    for i, cap in enumerate(caps):
        tasks.append(Task(ticket_id=t.id, title=f"{title}{i + 1}", capability=cap, depends_on=[tasks[-1].id] if tasks else []))
    u.engine.add_tasks(t.id, tasks)
    return t


@pytest.mark.parametrize("other_priority, expected", [(5, ["A1", "A2", "A3", "B1"]), (1, ["A1", "B1", "A2", "A3"])])
def test_nobody_slips_in_between_two_steps_unless_more_urgent(u, other_priority, expected):
    order = []
    arrived = []

    def work(ctx):
        order.append(ctx.task.title)
        if ctx.task.title == "A1":  # the other request arrives while A is on the card
            arrived.append(_ticket(u, "B", other_priority, ["demo.gpu"]))
        if ctx.task.title == "A2":  # a step off the card, long enough for the card to look free
            time.sleep(0.5)
        return {}

    _component(u, "gpu.work", "demo.gpu", work, True)
    _component(u, "cpu.work", "demo.cpu", work, False)
    _ticket(u, "A", 3, ["demo.gpu", "demo.cpu", "demo.gpu"])
    u.orchestrator.run_until_idle(30)
    if other_priority < 3:  # B and A2 (off the card) may run side by side
        assert order[0] == "A1" and order.index("B1") < order.index("A3")
    else:
        assert order == expected


def test_a_stopped_step_goes_back_to_the_queue_without_costing_an_attempt(u):
    from usine.contracts import Task, TaskStatus, Ticket, TicketStatus

    def work(ctx):
        u.engine.pause(ctx.task.ticket_id)
        raise host.CardStopped("arrêté")

    _component(u, "gpu.stop", "demo.stop", work, True)
    t = _ticket(u, "C", 5, ["demo.stop"])
    u.orchestrator.run_until_idle(30)
    task = u.store.find(Task, ticket_id=t.id)[0]
    assert task.status == TaskStatus.READY and task.attempts == 0 and not task.excluded_components
    assert u.store.require(Ticket, t.id).status == TicketStatus.PAUSED


def test_stopping_insists_until_the_card_is_given_back(monkeypatch):
    """16/12: Ollama started the runner again after the kill and the writer kept the card for ten minutes."""
    kills = []
    monkeypatch.setattr(host, "KILL_AGAIN_S", 0.02)
    monkeypatch.setattr(host, "_kill_runners", lambda: kills.append(1))
    gate = host.GpuGate("http://127.0.0.1:1", comfy_url=None)
    with pytest.raises(host.CardStopped), gate.hold("usine gemma4"):
        host.stop_card("essai")
        time.sleep(0.2)
    assert len(kills) > 2
    n = len(kills)
    time.sleep(0.1)
    assert len(kills) <= n + 1
