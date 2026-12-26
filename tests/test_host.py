"""Sharing the machine with the Studio. Translated from the old factory: test_garde_ollama.py (G3, written
by Opus on 02/12: every behaviour kept, at the level of one generation instead of an HTTP relay),
test_executer.py (U24, night of 27/11), test_pause.py, plus the old studio_occupe / attendre_studio loop."""

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from usine import gpu_lease as G
from usine.adapters import AdapterError, register
from usine.adapters.base import TransientError
from usine.adapters.ollama import generate
from usine.app import build
from usine.config import load
from usine.contracts import ComponentManifest, Run, RunStatus, Task, TaskStatus
from usine.host import GpuGate, SingleInstance, pause_requested, run_command


class Fake:
    """Fake Ollama + fake ComfyUI: records generations and, during each one, who holds the lease."""

    def __init__(self, folder):
        self.folder, self.received, self.unloaded, self.comfy_queue, self.slow = folder, [], [], 0, 0.0
        self.history, self.freed, self.during = {}, [], []
        F = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, d):
                b = json.dumps(d).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/api/ps":
                    return self._json(200, {"models": [{"name": "qwen3-coder:30b"}]})
                if self.path == "/queue":
                    return self._json(200, {"queue_running": [[1]] * F.comfy_queue, "queue_pending": []})
                if self.path.startswith("/history"):
                    return self._json(200, F.history)
                self._json(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                c = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/free":
                    F.freed.append(c)
                    return self._json(200, {})
                from usine.host import ollama_actif

                F.during.append(ollama_actif())
                if c.get("keep_alive") == 0 and not c.get("prompt") and not c.get("messages"):
                    F.unloaded.append(c.get("model"))
                    return self._json(200, {"done": True})
                b = G.read_lease(F.folder) if F.folder else None
                F.received.append((self.path, b and b["proprietaire"]))
                time.sleep(F.slow)
                self._json(200, {"response": "ok", "done": True, "eval_count": 5})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def env(tmp_path):
    d = str(tmp_path / "gpu")
    f = Fake(d)
    gate = GpuGate(f.url, f.url, d)
    yield f, gate, d
    f.srv.shutdown()


def call(f, gate, prompt="x"):
    return generate(f.url, {"model": "m", "prompt": prompt}, 30, gate)


def journal_events(d):
    return [json.loads(line)["evenement"] for line in open(os.path.join(d, "journal.jsonl"), encoding="utf-8")]


def test_normal_call_under_factory_lease(env):
    f, gate, d = env
    assert call(f, gate)["response"] == "ok"
    assert f.received == [("/api/generate", "usine")], "during the call the lease is held by the factory"
    assert G.read_lease(d) is None, "lease released after the call"
    ev = journal_events(d)
    assert "acquis" in ev and "libere" in ev


def test_refused_when_studio_holds_the_lease(env):
    f, gate, d = env
    j = G.acquire(d, "studio", "job anim")
    with pytest.raises(TransientError, match="GPU réservé"):
        call(f, gate)
    assert f.received == [], "nothing reaches Ollama"
    G.release(d, j)


def test_refused_on_studio_request_and_models_unloaded(env):
    f, gate, d = env
    jd = G.post_request(d, "studio", "job anim")
    with pytest.raises(TransientError):
        call(f, gate)
    assert f.received == []
    time.sleep(0.5)
    assert "qwen3-coder:30b" in f.unloaded, "the factory unloads its models to make room for the studio"
    n = len(f.unloaded)
    with pytest.raises(TransientError):
        call(f, gate)
    time.sleep(0.3)
    assert len(f.unloaded) == n, "unloaded once per request, not at every refusal"
    G.withdraw_request(d, jd)


def test_running_call_finishes_then_next_refused(env):
    f, gate, d = env
    f.slow = 1.5
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("a", call(f, gate)))
    t.start()
    # A fixed sleep raced the worker on loaded CI runners: wait until the first
    # call really holds the factory lease before asking for the studio request.
    deadline = time.monotonic() + 5
    while (G.read_lease(d) or {}).get("proprietaire") != "usine" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert (G.read_lease(d) or {}).get("proprietaire") == "usine", "first call did not take the lease in time"
    jd = G.post_request(d, "studio", "job anim")
    with pytest.raises(TransientError):
        call(f, gate, "y")
    t.join(10)
    assert res["a"]["response"] == "ok", "a call already started is not cut"
    assert len(f.received) == 1
    assert G.read_lease(d) is None, "factory lease released after the call"
    G.withdraw_request(d, jd)


def test_lease_released_when_the_call_fails(env):
    f, gate, d = env
    f.srv.shutdown()  # Ollama dies before the call
    f.srv.server_close()
    with pytest.raises(TransientError):
        generate(f.url, {"model": "m", "prompt": "x"}, 2, gate)
    assert G.read_lease(d) is None, "lease released despite the failure"


def test_studio_holds_then_gives_back(env):
    f, gate, d = env
    j = G.acquire(d, "studio", "job")
    with pytest.raises(TransientError):
        call(f, gate)
    G.release(d, j)
    assert call(f, gate)["response"] == "ok"


def test_refused_when_comfyui_busy(env):
    f, gate, d = env
    f.comfy_queue = 1
    with pytest.raises(TransientError, match="ComfyUI"):
        call(f, gate)
    assert f.received == []


def test_comfy_unreachable_counts_as_free(tmp_path):
    f = Fake(None)
    gate = GpuGate(f.url, "http://127.0.0.1:1", None)
    assert gate.blocked() is None
    assert call(f, gate)["response"] == "ok"
    f.srv.shutdown()


# ------------------------------------------------------------- the factory loop yields to the Studio


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    yield app
    app.close()


def gpu_component(u, cid, cap, fn):
    register(cid, fn)
    u.registry.register(
        ComponentManifest(
            id=cid, kind="model", capabilities=[{"name": cap}], execution={"adapter": "python", "config": {"callable": cid}},
            requirements={"gpu_vram_mb": 8000, "exclusive": ["ollama"]},
        )
    )


def test_no_gpu_work_while_the_studio_generates(u):
    f = Fake(None)
    f.comfy_queue = 1
    u.orchestrator.gate = GpuGate(f.url, f.url, None)
    calls = []
    gpu_component(u, "t.gpu", "t.gpu", lambda ctx: calls.append("gpu") or {})
    register("t.cpu", lambda ctx: calls.append("cpu") or {})
    u.registry.register(ComponentManifest(id="t.cpu", kind="script", capabilities=[{"name": "t.cpu"}],
                                          execution={"adapter": "python", "config": {"callable": "t.cpu"}}))
    t = u.engine.create_ticket("x")
    u.engine.activate(t.id)
    a = Task(ticket_id=t.id, title="needs the GPU", capability="t.gpu")
    b = Task(ticket_id=t.id, title="CPU only", capability="t.cpu")
    u.engine.add_tasks(t.id, [a, b])
    u.orchestrator.run_until_idle(5)
    assert calls == ["cpu"], "CPU work goes on, GPU work waits"
    assert u.store.require(Task, a.id).status == TaskStatus.READY
    time.sleep(0.3)
    assert "qwen3-coder:30b" in f.unloaded, "Ollama models unloaded for the Studio"
    waits = [e for e in u.store.events(ticket_id=t.id) if e.type == "task.waiting"]
    assert any("yielding the GPU" in e.summary for e in waits)
    f.comfy_queue = 0  # the Studio has finished: the factory resumes by itself
    u.orchestrator.run_until_idle(5)
    assert calls == ["cpu", "gpu"]
    f.srv.shutdown()


def test_pause_file_takes_nothing_new(u):
    calls = []
    register("t.p", lambda ctx: calls.append(1) or {})
    u.registry.register(ComponentManifest(id="t.p", kind="script", capabilities=[{"name": "t.p"}],
                                          execution={"adapter": "python", "config": {"callable": "t.p"}}))
    t = u.engine.create_ticket("x")
    u.engine.activate(t.id)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="p", capability="t.p")])
    pause = u.settings.home / "PAUSE"
    pause.write_text("banc")
    assert pause_requested(u.settings.home)
    u.orchestrator.run_until_idle(3)
    assert calls == [], "PAUSE present: no work is taken"
    assert any(e.type == "factory.paused" for e in u.store.events())
    pause.unlink()
    u.orchestrator.run_until_idle(3)
    assert calls == [1]
    assert any(e.type == "factory.resumed" for e in u.store.events())


def test_gpu_refusal_is_retried_on_the_same_component(u):
    u.orchestrator.transient_pause_s = 0.0
    n = {"i": 0}

    def flaky(ctx):
        n["i"] += 1
        if n["i"] == 1:
            raise TransientError("GPU réservé : file ComfyUI occupée")
        return {"ok": True}

    gpu_component(u, "t.flaky", "t.flaky", flaky)
    t = u.engine.create_ticket("x")
    u.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="f", capability="t.flaky")
    u.engine.add_tasks(t.id, [task])
    u.orchestrator.run_until_idle(5)
    assert u.store.require(Task, task.id).status == TaskStatus.SUCCEEDED
    runs = u.store.find(Run, task_id=task.id)
    assert sorted(r.status for r in runs) == sorted([RunStatus.FAILED, RunStatus.SUCCEEDED])
    assert {r.component_id for r in runs} == {"t.flaky"}


# ------------------------------------------------------------- processes


def test_timeout_kills_the_whole_tree():
    py = sys.executable
    code, out = run_command([py, "-c", "print(41 + 1)"], ".", 30)
    assert code == 0 and "42" in out
    # the parent starts a grandchild that sleeps 120 s holding the output, then sleeps itself (U24)
    parent = [py, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); time.sleep(120)"]
    t0 = time.time()
    code, out = run_command(parent, ".", 3)
    assert code == 124, (code, out)
    assert time.time() - t0 < 45, "the grandchild still blocks the factory"


def test_subprocess_component_timeout_kills_the_tree(u, tmp_path):
    py = sys.executable
    u.registry.register(ComponentManifest(
        id="t.sleepy", kind="script", capabilities=[{"name": "t.sleepy"}],
        execution={"adapter": "subprocess", "timeout_s": 2, "config": {"command": [py, "-c",
            "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); time.sleep(120)"]}},
    ))
    t = u.engine.create_ticket("x")
    u.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="s", capability="t.sleepy")
    u.engine.add_tasks(t.id, [task])
    t0 = time.time()
    u.orchestrator.run_until_idle(60)
    assert time.time() - t0 < 45
    runs = u.store.find(Run, task_id=task.id)
    assert runs and "process tree killed" in runs[0].error


def test_single_instance():
    a = SingleInstance(0 or 47299)
    b = SingleInstance(47299)
    assert a.ok and not b.ok, "a second factory loop on the same machine is refused"
    a.sock.close()
    c = SingleInstance(47299)
    assert c.ok
    c.sock.close()


def test_adapter_errors_still_fail_normally():
    assert issubclass(TransientError, AdapterError)


# ------------------------------------------------------------- 15/12: Ollama and ComfyUI never together


def _history(ago_s):
    ts = int((time.time() - ago_s) * 1000)
    return {"p1": {"status": {"messages": [["execution_start", {"timestamp": ts - 5000}], ["execution_success", {"timestamp": ts}]]}}}


def test_comfyui_busy_for_a_while_after_its_last_job(env):
    """14/12, 21:31-22:21: between two shots of a video the queue was empty, Aider loaded its model next to Wan"""
    f, gate, d = env
    f.history = _history(60)
    with pytest.raises(TransientError, match="ComfyUI"):
        call(f, gate)
    assert f.received == [] and f.freed == []


def test_idle_comfyui_unloads_its_models_once_before_a_code_model(env):
    f, gate, d = env
    f.history = _history(900)
    assert call(f, gate)["response"] == "ok"
    assert call(f, gate)["response"] == "ok"
    assert len(f.freed) == 1 and f.freed[0].get("unload_models") is True  # once per idle period


def test_a_media_waits_for_the_running_code_model(env):
    from usine.host import ollama_actif, wait_ollama_idle

    f, gate, d = env
    f.slow = 1.0
    t = threading.Thread(target=lambda: call(f, gate))
    t.start()
    time.sleep(0.4)
    assert ollama_actif() == 1 and not wait_ollama_idle(0.1, every_s=0.05)
    assert wait_ollama_idle(10, every_s=0.05) and ollama_actif() == 0
    t.join()
    assert f.during == [1]


def test_one_ollama_user_of_the_card_at_a_time():
    import threading
    import time

    from usine.host import GpuGate, card_holder

    inside, overlap = [], []

    def work(name):
        with GpuGate("http://127.0.0.1:1", None).hold(name):
            inside.append(name)
            overlap.append(len(inside))
            assert card_holder() == name
            time.sleep(0.05)
            inside.remove(name)

    threads = [threading.Thread(target=work, args=(n,)) for n in ("développeur U1", "usine m")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert overlap == [1, 1] and card_holder() is None
