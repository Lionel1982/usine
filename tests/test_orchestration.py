import json
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from usine.adapters import AdapterError, McpAdapter, OllamaAdapter, Question, Result, register
from usine.app import build
from usine.config import load
from usine.contracts import ComponentManifest, Decision, Task, TaskStatus, Ticket, TicketStatus


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    yield app
    app.close()


def py_component(u, cid, cap, fn, quality=0.5, **kw):
    register(cid, fn)
    u.registry.register(
        ComponentManifest(
            id=cid,
            kind="script",
            capabilities=[{"name": cap, "quality": quality}],
            execution={"adapter": "python", "config": {"callable": cid}},
            **kw,
        )
    )


def new_ticket(u):
    t = u.engine.create_ticket("Demo ticket")
    u.engine.activate(t.id)
    return t


def test_end_to_end_pipeline_with_artifacts(u):
    py_component(u, "csv.reader", "demo.profile", lambda ctx: {"columns": ["date", "sales"], "rows": 3})

    def build_app(ctx):
        ctx.save_text("app.py", f"# columns: {ctx.inputs['schema']['columns']}\n")
        return {"entrypoint": "app.py"}

    py_component(u, "python.builder", "code.generate", build_app)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Profile CSV", capability="demo.profile")
    b = Task(ticket_id=t.id, title="Build app", capability="code.generate", inputs={"schema": {"from_task": a.id}})
    u.engine.add_tasks(t.id, [a, b])
    u.orchestrator.run_until_idle(10)
    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE
    done = u.store.require(Task, b.id)
    art = u.store.find(type(u.artifacts.latest(t.id, "app.py")), ticket_id=t.id)[0]
    assert done.artifact_ids == [art.id]
    assert "date" in u.artifacts.read_text(art)
    run_started = [e for e in u.store.events(ticket_id=t.id) if e.type == "run.started"]
    assert run_started and "only candidate" in run_started[0].data["reason"]


def test_failure_switches_to_another_component(u):
    def bad(ctx):
        raise AdapterError("invalid JSON")

    py_component(u, "small.model", "text.generate", bad, quality=0.9)
    py_component(u, "big.model", "text.generate", lambda ctx: {"text": "ok"}, quality=0.4)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Write", capability="text.generate")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    task = u.store.require(Task, a.id)
    assert task.status == TaskStatus.SUCCEEDED and task.excluded_components == ["small.model"]
    runs = [e.data["component"] for e in u.store.events(ticket_id=t.id) if e.type == "run.started"]
    assert runs == ["small.model", "big.model"]


def test_observed_stats_beat_declared_quality(u):
    py_component(u, "a", "text.generate", lambda ctx: {}, quality=0.9)
    py_component(u, "b", "text.generate", lambda ctx: {}, quality=0.5)
    s = u.store.get_stats("a", "text.generate")
    s.runs, s.successes = 10, 1
    u.store.put_stats(s)
    t = new_ticket(u)
    cands, _ = u.registry.candidates(Task(ticket_id=t.id, title="x", capability="text.generate"))
    assert [c.manifest.id for c in cands] == ["b", "a"]


def test_all_components_failing_fails_the_task(u):
    def bad(ctx):
        raise AdapterError("nope")

    py_component(u, "only", "text.generate", bad)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Write", capability="text.generate", max_attempts=5)
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    task = u.store.require(Task, a.id)
    assert task.status == TaskStatus.FAILED and "already failed" in task.status_reason and "nope" in task.status_reason


def test_parallel_branches_run_concurrently(u):
    barrier = threading.Barrier(2, timeout=5)

    def wait_for_sibling(ctx):
        barrier.wait()  # deadlocks (timeout) unless both tasks run at the same time
        return {}

    py_component(u, "par", "media.render", wait_for_sibling)
    t = new_ticket(u)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title=f"render {i}", capability="media.render") for i in range(2)])
    u.orchestrator.run_until_idle(10)
    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE


def test_gpu_tasks_wait_for_vram(u):
    running = []
    peak = []

    def gpu_job(ctx):
        running.append(1)
        peak.append(len(running))
        time.sleep(0.1)
        running.pop()
        return {}

    py_component(u, "sdxl", "image.generate", gpu_job, requirements={"gpu_vram_mb": 10000})
    t = new_ticket(u)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title=f"img {i}", capability="image.generate") for i in range(3)])
    u.orchestrator.run_until_idle(10)
    assert max(peak) == 1  # 3 x 10 GB never fit together on a 16 GB card
    assert u.store.require(Ticket, t.id).status == TicketStatus.DONE


def test_ticket_waiting_for_gpu_does_not_block_another_ticket_on_cpu(u, monkeypatch):
    monkeypatch.setattr(u.orchestrator, "_machine_guard", lambda: False)
    monkeypatch.setattr(u.orchestrator, "_check_pause", lambda: False)
    u.orchestrator.gate = None  # deterministic test: no real host gate or live GPU reservation
    started = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def gpu_job(ctx):
        order.append("gpu-started")
        started.set()
        assert release.wait(10)
        order.append("gpu-finished")
        return {}

    def cpu_job(ctx):
        order.append("cpu-finished")
        return {"text": "ok"}

    py_component(u, "gpu", "image.generate", gpu_job, requirements={"gpu_vram_mb": 10000})
    py_component(u, "cpu", "text.generate", cpu_job)
    gpu_ticket = new_ticket(u)
    cpu_ticket = new_ticket(u)
    gpu_ticket = u.store.require(Ticket, gpu_ticket.id)
    gpu_ticket.priority = 0
    u.store.put(gpu_ticket)
    u.engine.add_tasks(gpu_ticket.id, [
        Task(ticket_id=gpu_ticket.id, title="GPU 1", capability="image.generate"),
        Task(ticket_id=gpu_ticket.id, title="GPU 2 (attend le même GPU)", capability="image.generate"),
    ])
    cpu_task = Task(ticket_id=cpu_ticket.id, title="CPU continue", capability="text.generate")
    u.engine.add_tasks(cpu_ticket.id, [cpu_task])
    errors = []

    def drive():
        try:
            u.orchestrator.run_until_idle(20)
        except BaseException:
            import traceback
            errors.append(traceback.format_exc())

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    assert started.wait(5), "the first GPU task must start " + (errors[0] if errors else "")
    deadline = time.time() + 5
    while time.time() < deadline and u.store.require(Task, cpu_task.id).status != TaskStatus.SUCCEEDED:
        time.sleep(0.02)
    assert u.store.require(Task, cpu_task.id).status == TaskStatus.SUCCEEDED, "CPU work advances while the GPU is busy"
    assert order == ["gpu-started", "cpu-finished"], order
    release.set()
    worker.join(20)
    assert u.store.require(Ticket, gpu_ticket.id).status == TicketStatus.DONE
    assert u.store.require(Ticket, cpu_ticket.id).status == TicketStatus.DONE


def test_component_question_becomes_decision(u):
    def ask(ctx):
        if not ctx.params.get("decisions"):
            return Result(question=Question(text="Which art style?", options=["pixel", "watercolor"], recommended=1))
        return {"style": ctx.params["decisions"][-1]["label"]}

    py_component(u, "illustrator", "image.generate", ask)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Card art", capability="image.generate")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    assert u.store.require(Ticket, t.id).status == TicketStatus.WAITING_DECISION
    d = u.store.find(Decision, ticket_id=t.id)[0]
    u.engine.answer_decision(d.id, 1, by="the owner")
    u.orchestrator.run_until_idle(10)
    assert u.store.require(Task, a.id).outputs == {"style": "watercolor"}


def test_red_permission_asks_before_running(u):
    py_component(u, "deployer", "web.deploy", lambda ctx: {"url": "x"}, permission="red", scopes=["net"])
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Deploy", capability="web.deploy")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    d = u.store.find(Decision, ticket_id=t.id)[0]
    assert "red" in d.question and u.store.require(Task, a.id).status == TaskStatus.WAITING_DECISION
    u.engine.answer_decision(d.id, 0)
    u.orchestrator.run_until_idle(10)
    assert u.store.require(Task, a.id).status == TaskStatus.SUCCEEDED


def test_spawned_tasks_run_in_same_ticket(u):
    def plan(ctx):
        return Result(new_tasks=[{"title": f"card {i}", "capability": "text.generate"} for i in range(3)])

    py_component(u, "planner", "plan.split", plan)
    py_component(u, "writer", "text.generate", lambda ctx: {"text": ctx.task.title})
    t = new_ticket(u)
    u.engine.add_tasks(t.id, [Task(ticket_id=t.id, title="split", capability="plan.split")])
    u.orchestrator.run_until_idle(10)
    tasks = u.store.find(Task, ticket_id=t.id)
    assert len(tasks) == 4 and all(x.status == TaskStatus.SUCCEEDED for x in tasks)


def test_disable_component_and_waiting_reason(u):
    py_component(u, "w", "text.generate", lambda ctx: {})
    u.registry.set_enabled("w", False)
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="x", capability="text.generate")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(5)
    ev = [e for e in u.store.events(ticket_id=t.id) if e.type == "task.waiting"]
    assert ev and "disabled" in ev[0].summary
    u.registry.set_enabled("w", True)
    u.orchestrator.run_until_idle(5)
    assert u.store.require(Task, a.id).status == TaskStatus.SUCCEEDED


def test_manifests_load_from_folder(u, tmp_path):
    d = tmp_path / "extra_components"
    d.mkdir()
    (d / "echo.toml").write_text(
        textwrap.dedent(
            f"""
            id = "echo"
            kind = "script"
            [[capabilities]]
            name = "text.echo"
            [execution]
            adapter = "subprocess"
            [execution.config]
            command = ["{sys.executable.replace(chr(92), "/")}", "-c", "import json,sys; d=json.load(open(sys.argv[1])); print(d['inputs']['msg'])", "{{inputs_file}}"]
            """
        )
    )
    (d / "broken.toml").write_text("id = 'x'\n")
    assert u.registry.load_dir(d) == ["echo"]
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="echo", capability="text.echo", inputs={"msg": "bonjour"})
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(20)
    assert u.store.require(Task, a.id).outputs == {"text": "bonjour"}


FAKE_MCP = r"""
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    if m["method"] == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif m["method"] == "tools/list": r = {"tools": [{"name": "get_rules", "inputSchema": {"type": "object"}}]}
    elif m["method"] == "tools/call": r = {"content": [{"type": "text", "text": json.dumps({"rules": ["r1"], "asked": m["params"]["arguments"]})}]}
    else: r = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


def test_mcp_adapter_calls_tool(u, tmp_path):
    srv = tmp_path / "fake_mcp.py"
    srv.write_text(FAKE_MCP)
    m = ComponentManifest(
        id="mcp.regnes",
        kind="mcp_server",
        capabilities=[{"name": "context.project"}],
        execution={"adapter": "mcp", "config": {"command": [sys.executable, str(srv)], "tool": "get_rules"}},
    )
    u.registry.register(m)
    assert McpAdapter().list_tools(m)[0]["name"] == "get_rules"
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="rules", capability="context.project", inputs={"set": "base"})
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(20)
    out = u.store.require(Task, a.id).outputs
    assert out["data"] == {"rules": ["r1"], "asked": {"set": "base"}}


class _FakeOllama(BaseHTTPRequestHandler):
    answers: list[dict] = []
    seen: list[dict] = []

    def do_GET(self):
        self._send({"models": [{"name": "qwen3:8b", "model": "qwen3:8b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(body)
        self._send(type(self).answers.pop(0))

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_ollama_adapter_validates_structured_output(u):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    u.registry.add_adapter(OllamaAdapter(url))
    schema = {
        "type": "object",
        "required": ["cards"],
        "properties": {"cards": {"type": "array", "minItems": 1, "items": {"type": "string"}}},
    }
    u.registry.register(
        ComponentManifest(
            id="ollama.qwen3-8b",
            kind="model",
            capabilities=[{"name": "text.structured"}],
            execution={
                "adapter": "ollama",
                "config": {"model": "qwen3:8b", "prompt": "Write {n} cards", "json_schema": schema, "save_as": "cards.json"},
            },
        )
    )
    _FakeOllama.answers = [{"response": '{"cards": []}', "done": True}, {"response": '{"cards": ["Dragon"]}', "done": True}]
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="cards", capability="text.structured", inputs={"n": 1})
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(20)
    task = u.store.require(Task, a.id)
    # first answer violates minItems -> failure; the same model is excluded, so the task fails (only one candidate)
    assert task.status == TaskStatus.FAILED and "at least 1" in task.status_reason
    sent = _FakeOllama.seen[0]
    assert sent["options"]["num_ctx"] == 32768 and sent["options"]["temperature"] == 0 and sent["format"] == schema
    assert sent["prompt"].startswith("Write 1 cards")
    u.engine.retry_task(a.id, reset_exclusions=True)
    u.orchestrator.run_until_idle(20)
    task = u.store.require(Task, a.id)
    assert task.status == TaskStatus.SUCCEEDED and task.outputs == {"cards": ["Dragon"]}
    assert len(task.artifact_ids) == 1
    srv.shutdown()


def test_backend_crash_retries_the_same_component(u):
    from usine.adapters.base import TransientError

    calls = []

    def flaky(ctx):
        calls.append(1)
        if len(calls) == 1:
            raise TransientError("ollama HTTP 500: llama-server process has terminated")
        return {"ok": True}

    py_component(u, "only.model", "text.write", flaky)
    u.orchestrator.transient_pause_s = 0
    t = new_ticket(u)
    a = Task(ticket_id=t.id, title="Write", capability="text.write")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    task = u.store.require(Task, a.id)
    assert task.status == TaskStatus.SUCCEEDED and task.outputs == {"ok": True} and len(calls) == 2
    assert task.excluded_components == []


def test_thinking_is_bounded_for_json_answers():
    from usine.models import build_payload

    assert build_payload("gemma4-26b-a4b-q3km:latest", "p", json_mode=True)["think"] is False
    assert build_payload("gpt-oss:20b", "p", json_mode=True)["think"] == "low"
    assert build_payload("gpt-oss:20b", "p", json_mode=True, think="high")["think"] == "high"
    assert "think" not in build_payload("qwen3-coder:30b", "p", json_mode=True)
