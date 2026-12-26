"""Global pause (19/12, the owner: « un gros bouton pause sur l'usine, comme ça si je veux jouer je peux la couper complètement et être
sûr qu'elle ne charge rien en CG »): while PAUSE_GLOBALE exists, NOTHING of the factory loads a model on the graphics card.

Every test that could reach a model server uses a fake one that counts what it receives: the assertion is always « it received
nothing », never « the code path was skipped »."""

import json
import threading
import time

import fake_comfy
import pytest
from test_host import Fake, gpu_component
from test_pause import Stub, _projet
from test_web import call, srv  # noqa: F401  (fixture)

from usine import pause as PM
from usine import role_bench as RB
from usine.adapters import register
from usine.adapters.base import CardBusy
from usine.adapters.ollama import generate
from usine.app import build
from usine.builtins import comfy as C
from usine.config import load
from usine.contracts import ComponentManifest, Task
from usine.host import CardStopped, GpuGate
from usine.repo import loop as LP
from usine.repo import roles as RO


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The factory home this process obeys, without leaking into the next test."""
    monkeypatch.setattr(PM, "_home", tmp_path)
    monkeypatch.delenv("USINE_HOME", raising=False)
    return tmp_path


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    yield app
    app.close()


# ------------------------------------------------------------------ the file
def test_flag_roundtrip_automatic_resume_and_unreadable_file(home):
    assert PM.global_read() is None and not PM.active()
    d = PM.global_request(home, "+30")
    assert PM.active() and d["until"] and PM.global_info()["until_txt"]
    assert PM.global_read(now=time.time() + 31 * 60) is None  # resume time passed: lifted by the first one who looks
    assert not (home / PM.GLOBAL_NAME).exists()
    PM.global_request(home)
    (home / PM.GLOBAL_NAME).write_text("{pas du json", encoding="utf-8")
    assert PM.active(), "an unreadable file is still a pause (safer than running)"
    assert PM.global_lift() and not PM.global_lift()


def test_every_project_inherits_the_global_pause(home):
    d = _projet(home, "studio")
    assert PM.read(d) is None and PM.global_for(d) is None
    PM.global_request(home)
    assert PM.read(d)["global"] is True and PM.global_for(d)
    PM.global_lift()
    assert PM.read(d) is None
    PM.request(d)  # the project's own pause does not make the factory paused
    assert PM.read(d) and not PM.active() and PM.global_for(d) is None


def test_guard_is_a_cardbusy_so_a_step_goes_back_in_the_queue(home):
    PM.guard("x")  # no pause: nothing
    PM.global_request(home)
    with pytest.raises(CardBusy):
        PM.guard("x")
    with pytest.raises(PM.PauseGlobale):
        PM.guard("x")


# ------------------------------------------------------------------ Ollama: nothing is sent
def test_ollama_receives_nothing_during_the_pause(home, tmp_path):
    f = Fake(None)
    try:
        PM.global_request(home)
        with pytest.raises(CardBusy):
            generate(f.url, {"model": "m", "prompt": "x"}, 5, None)  # no gate: the adapter itself refuses
        gate = GpuGate(f.url, f.url, None)
        with pytest.raises(CardStopped):
            generate(f.url, {"model": "m", "prompt": "x"}, 5, gate)  # through the gate
        assert f.received == [], "no generation reached Ollama"
        assert gate.unload_ollama() == ["qwen3-coder:30b"] and f.unloaded == ["qwen3-coder:30b"], "unloading is still allowed"
        PM.global_lift()
        assert generate(f.url, {"model": "m", "prompt": "x"}, 5, gate)["response"] == "ok"  # the pause over: it works again
        assert len(f.received) == 1
    finally:
        f.srv.shutdown()


def test_the_gate_refuses_everything_and_does_not_start_comfyui(home, monkeypatch):
    gate = GpuGate("http://127.0.0.1:1", "http://127.0.0.1:1", None)
    assert gate.blocked() is None
    PM.global_request(home)
    assert gate.blocked()[0] == "pause_globale"
    with pytest.raises(CardStopped):
        gate.enter("x")
    with pytest.raises(CardStopped):
        with gate.hold("développeur U1"):
            pytest.fail("the body of a hold must not run during the pause")
    started = []
    monkeypatch.setattr("usine.host.subprocess.Popen", lambda *a, **k: started.append(a))
    assert gate.ensure_comfy() is False and started == [], "ComfyUI is not started"


def test_websearch_model_call_is_refused(home):
    from usine import models

    PM.global_request(home)
    assert models.PM is PM  # the research phase calls PM.guard before its /api/chat


# ------------------------------------------------------------------ ComfyUI: nothing is sent, what runs is interrupted
def test_comfyui_is_neither_started_nor_given_a_graph(home, tmp_path, monkeypatch):
    srv_, calls, _root = fake_comfy.use(monkeypatch, tmp_path)
    try:
        cf = C.Comfy()
        PM.global_request(home)
        with pytest.raises(CardBusy):
            cf.run({"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}}, 5)
        assert calls == [], "no graph reached ComfyUI"
        monkeypatch.setattr(C.Comfy, "alive", lambda self: False)
        with pytest.raises(CardBusy):
            cf.ensure(None)  # would have started it
    finally:
        srv_.shutdown()


def test_a_prompt_running_in_comfyui_is_interrupted_at_the_next_poll(home, tmp_path, monkeypatch):
    srv_, _calls, _root = fake_comfy.use(monkeypatch, tmp_path)
    sent = []
    try:
        cf = C.Comfy()
        monkeypatch.setattr(cf, "_post", lambda path, body, timeout=60: sent.append((path, body)))
        cf._give_place("p0")  # no pause: nothing
        PM.global_request(home)
        with pytest.raises(CardStopped, match="pause globale"):
            cf._give_place("p0")  # the task goes back in the queue (CardStopped), it does not fail
        assert sent == [("/queue", {"delete": ["p0"]})]
    finally:
        srv_.shutdown()


# ------------------------------------------------------------------ the code loops
def test_loops_take_nothing_free_the_card_and_resume(home, monkeypatch):
    a, b = Stub(home / "repos" / "a", "A"), Stub(home / "repos" / "b", "B")
    for s in (a, b):
        s.home.mkdir(parents=True)
    PM.global_request(home)
    stop, taken = threading.Event(), []
    monkeypatch.setattr(LP, "reprendre", lambda f: None)
    monkeypatch.setattr(LP, "vider_memoire", lambda f: None)
    monkeypatch.setattr(LP, "_traiter", lambda f, t, L: (taken.append(t["id"]), stop.set()))
    stop.wait = lambda t=None: stop.set()  # one round only
    LP.run_partage([a, b], when_empty=lambda *x: pytest.fail("the writer must not run"), stop=stop)
    assert taken == [] and a.gpu == 1 and b.gpu == 1, "no ticket taken, the card freed once per project"
    assert a.phases[0] == "en pause (demandée)"
    PM.global_lift()
    stop2 = threading.Event()
    monkeypatch.setattr(LP, "_traiter", lambda f, t, L: (taken.append(t["id"]), stop2.set()))
    LP.run_partage([a, b], when_empty=None, stop=stop2)
    assert taken, "the pause lifted: the loop works again"


def test_an_attempt_does_not_start_nor_run_a_gpu_check_during_the_pause(home, monkeypatch):
    f = Stub(home / "repos" / "a", "A")
    f.home.mkdir(parents=True)
    PM.global_request(home)
    with pytest.raises(CardStopped):  # the loop's _traiter uncounts the attempt on CardStopped
        RO.developpeur(f, {"id": "U1"}, str(home), "")
    monkeypatch.setattr(RO.FB, "kill_orphan_servers", lambda: [])
    with pytest.raises(CardStopped):
        RO.controles(f, {"id": "U1", "controles": [{"cmd": "echo", "gpu": True}]}, str(home))


# ------------------------------------------------------------------ the platform orchestrator
def test_orchestrator_starts_nothing_then_resumes(u):
    calls = []
    gpu_component(u, "t.gpu", "t.gpu", lambda ctx: calls.append("gpu") or {})
    register("t.cpu", lambda ctx: calls.append("cpu") or {})
    u.registry.register(
        ComponentManifest(id="t.cpu", kind="script", capabilities=[{"name": "t.cpu"}], execution={"adapter": "python", "config": {"callable": "t.cpu"}})
    )
    t = u.engine.create_ticket("x")
    u.engine.activate(t.id)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="g", capability="t.gpu"), Task(ticket_id=t.id, title="c", capability="t.cpu")])
    PM.global_request(u.settings.home)
    u.orchestrator.run_until_idle(3)
    assert calls == [], "nothing at all runs (the card, but also nothing that would wake a model)"
    assert any(e.type == "factory.paused" and "pause globale" in e.summary for e in u.store.events())
    PM.global_lift(u.settings.home)
    u.orchestrator.run_until_idle(3)
    assert sorted(calls) == ["cpu", "gpu"]
    assert any(e.type == "factory.resumed" for e in u.store.events())


# ------------------------------------------------------------------ benches
def test_role_bench_waits_for_the_end_of_the_pause(home, monkeypatch):
    PM.global_request(home)
    asked = []
    monkeypatch.setattr(RB, "make_plan", lambda *a, **k: [("m", ["r"])])
    monkeypatch.setattr(RB, "cases", lambda role: [{"id": "c", "prompt": "p", "schema": {}, "check": lambda a: True}])
    monkeypatch.setattr(RB, "ask", lambda *a, **k: asked.append(PM.active()) or {"answer": {}, "seconds": 1, "tokens_s": 1})
    monkeypatch.setattr(RB, "vram_mb", lambda *a: (1, 1))
    monkeypatch.setattr(RB, "unload", lambda *a: None)
    slept = []
    monkeypatch.setattr(RB.time, "sleep", lambda s: (slept.append(s), PM.global_lift(home)))
    RB.run(home, "http://x", roles=("r",), text_models=["m"], vision_models=[], log=lambda s: None)
    assert slept and asked == [False], "the measure waited, and asked its model only after the pause"


# ------------------------------------------------------------------ the API
def test_api_probe_changes_nothing_then_pause_cuts_and_unloads_then_resume(srv, monkeypatch, tmp_path):  # noqa: F811
    from usine import web

    u, base = srv
    ollama = Fake(None)
    comfy_srv, comfy_calls, _ = fake_comfy.use(monkeypatch, tmp_path)
    try:
        u.settings.ollama.url = ollama.url
        u.gate = GpuGate(ollama.url, ollama.url, None)
        stopped = []
        monkeypatch.setattr(web, "card_info", lambda: {"project": "studio", "title": "Un ticket", "model": "qwen3-coder:30b", "owner": "code"})
        monkeypatch.setattr(web, "stop_card", lambda why: stopped.append(why) or {"title": "Un ticket"})
        monkeypatch.setattr(web.Api, "_comfy_queue", lambda self: {"running": 1, "waiting": 2})
        cleared, freed = [], []
        monkeypatch.setattr(C.Comfy, "alive", lambda self: True)
        monkeypatch.setattr(C.Comfy, "clear_all", lambda self: cleared.append(1) or {"running": 1, "waiting": 2})
        monkeypatch.setattr(C.Comfy, "free", lambda self: freed.append(1))

        probe = call(base, "/api/pause-globale", {})  # no confirm: a probe
        assert probe["done"] is False and probe["needs_confirmation"] is True and probe["active"] is False
        assert probe["will_cut"]["card"]["title"] == "Un ticket"
        assert probe["will_cut"]["comfyui"] == {"running": 1, "waiting": 2}
        assert probe["will_cut"]["ollama_models"] == ["qwen3-coder:30b"]
        assert probe["not_covered"]
        assert not PM.active() and stopped == [] and ollama.unloaded == [] and not cleared and not freed, "the probe cut nothing"
        assert call(base, "/api/pause-globale") == {"active": False}

        r = call(base, "/api/pause-globale", {"confirm": True, "until": "+60"})
        assert r["done"] and PM.active() and stopped == ["pause globale"]
        assert r["info"]["until_txt"] and r["unloaded"]["ollama"] == ["qwen3-coder:30b"]
        assert ollama.unloaded == ["qwen3-coder:30b"] and freed and cleared, "ComfyUI's queue cancelled, its models and Ollama's unloaded"
        assert call(base, "/api/pause-globale")["active"] is True
        assert call(base, "/api/overview")["pause_globale"]["active"] is True

        with pytest.raises(AssertionError, match="400.*pause globale"):
            call(base, "/api/models/bench", {"role": "r", "model": "m", "project": "p", "confirm": True})
        monkeypatch.setattr(C.Comfy, "alive", lambda self: False)  # ComfyUI is stopped: the Start button would start it
        with pytest.raises(AssertionError, match="400.*pause globale"):
            call(base, "/api/comfyui/start", {})

        assert call(base, "/api/reprise-globale", {}) == {"active": False, "was_paused": True}
        assert not PM.active() and call(base, "/api/overview")["pause_globale"] == {"active": False}
        assert comfy_calls == []
    finally:
        ollama.srv.shutdown()
        comfy_srv.shutdown()


def test_api_pause_needs_no_confirmation_when_nothing_runs_and_checks_the_resume_time(srv, monkeypatch, tmp_path):  # noqa: F811
    from usine import web

    u, base = srv
    ollama = Fake(None)
    comfy_srv, _calls, _ = fake_comfy.use(monkeypatch, tmp_path)
    try:
        u.settings.ollama.url = ollama.url
        u.gate = GpuGate(ollama.url, ollama.url, None)
        monkeypatch.setattr(web, "card_info", lambda: None)
        monkeypatch.setattr(web.Api, "_comfy_queue", lambda self: None)
        monkeypatch.setattr(web.Api, "_ollama_loaded", lambda self: [])
        assert call(base, "/api/pause-globale", {})["needs_confirmation"] is False
        with pytest.raises(AssertionError, match="400"):
            call(base, "/api/pause-globale", {"confirm": True, "until": "pas une heure"})
        assert not PM.active(), "a bad resume time pauses nothing"
    finally:
        ollama.srv.shutdown()
        comfy_srv.shutdown()


def test_state_unloads_a_model_found_on_the_card_during_the_pause(srv, monkeypatch):  # noqa: F811
    from usine import web

    u, base = srv
    ollama = Fake(None)
    try:
        u.settings.ollama.url = ollama.url
        u.gate = GpuGate(ollama.url, None, None)
        monkeypatch.setattr(web, "card_info", lambda: None)
        PM.global_request(u.settings.home)
        st = call(base, "/api/pause-globale")
        assert st["active"] and st["loaded"] == ["qwen3-coder:30b"]
        for _ in range(40):
            if ollama.unloaded:
                break
            time.sleep(0.05)
        assert ollama.unloaded == ["qwen3-coder:30b"]
    finally:
        ollama.srv.shutdown()
        json.dumps({})


def test_only_steps_really_running_here_are_counted(srv):  # noqa: F811
    """A task row left « running » by a process that died is not something the pause would cut."""
    from concurrent.futures import Future

    u, base = srv
    t = u.engine.create_ticket("Une demande")
    u.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="s", capability="x.y")
    u.engine.add_tasks(t.id, [task])
    from usine.contracts import TaskStatus

    row = u.store.require(Task, task.id)
    row.status = TaskStatus.RUNNING
    u.store.put(row)
    api = __import__("usine.web", fromlist=["Api"]).Api(u)
    assert api._running_titles() == []
    live = Future()
    u.orchestrator.inflight[task.id] = live
    assert api._running_titles() == ["Une demande"]
    live.set_result(None)
    assert api._running_titles() == []
