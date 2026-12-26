"""Model calls: rules of the old factory's ollama() / noter_ia() (usine.py), test_lot1 (call journal) and
test_routage (P2) translated."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from usine import models, routing
from usine.adapters import register
from usine.adapters.base import TransientError
from usine.app import build
from usine.builtins.llm import ask_json, ask_model, model_for
from usine.config import load
from usine.contracts import ComponentManifest, Run, Task


class FakeOllama:
    def __init__(self, answers):
        self.answers = list(answers)
        self.bodies = []
        F = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                F.bodies.append(body)
                a = F.answers.pop(0) if F.answers else {"response": "2"}
                if a == 500:
                    self.send_response(500)
                    self.end_headers()
                    return
                b = json.dumps({"prompt_eval_count": 5, "eval_count": 1, "load_duration": 1.5e9, "done_reason": "stop", **a}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# ---------------------------------------------------------------- payload rules


def test_thinking_models_get_4000_tokens_in_json_mode():
    b = models.build_payload("gpt-oss:20b", "x", json_mode=True, max_tokens=800)
    assert b["options"]["num_predict"] == 4000, "planner mute all night 10->11/12: thinking ate 800 tokens"
    assert models.build_payload("qwen3:8b", "x", schema={"type": "object"}, max_tokens=800)["options"]["num_predict"] == 4000
    assert models.build_payload("deepseek-r1:14b", "x", json_mode=True, max_tokens=800)["options"]["num_predict"] == 4000
    assert models.build_payload("gpt-oss:20b", "x", json_mode=True, max_tokens=800, think=False)["options"]["num_predict"] == 800
    assert models.build_payload("gpt-oss:20b", "x", max_tokens=800)["options"]["num_predict"] == 800, "plain text: unchanged"
    assert models.build_payload("qwen3-coder:30b", "x", json_mode=True, max_tokens=800)["options"]["num_predict"] == 800, "qwen3-coder does not think"


def test_answer_always_bounded_and_floor_per_model():
    b = models.build_payload("qwen2.5-coder:14b", "x", json_mode=True)
    assert b["options"]["num_predict"] == 3000, "27/11: qwen2.5-coder wrote blanks for 30 min without a bound"
    b = models.build_payload("qwen2.5-coder:14b", "x", max_tokens=1000, token_floors={"qwen2.5-coder:14b": 6000})
    assert b["options"]["num_predict"] == 6000, "per-model floor (retrospective) raises the bound"


def test_think_only_for_gpt_oss():
    assert models.build_payload("gpt-oss:20b", "x", think="high")["think"] == "high"
    assert "think" not in models.build_payload("qwen3-coder:30b", "x", think="high")
    assert models.build_payload("qwen3-coder:30b", "x", think="high", think_all_models=True)["think"] == "high"


def test_schema_is_imposed_with_temperature_zero():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    b = models.build_payload("m", "x", schema=schema)
    assert b["format"] == schema and b["options"]["temperature"] == 0
    assert models.build_payload("m", "x", json_mode=True)["format"] == "json"
    assert "format" not in models.build_payload("m", "x")
    assert models.build_payload("m", "x")["options"]["num_ctx"] == 32768, "num_ctx always explicit"


# ---------------------------------------------------------------- call + journal (test_lot1)


def test_every_call_is_logged(tmp_path):
    f = FakeOllama([{"response": "2"}])
    log = tmp_path / "llm_calls.jsonl"
    ans = models.call(f.url, "modele-test", "1+1=", timeout=20, log_path=log, who="test_lot1 T0", num_ctx=512, max_tokens=5)
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert ans.text == "2" and len(lines) == 1, "one model call = one log line"
    x = lines[0]
    assert (x["qui"], x["ok"], x["entree"], x["sortie"], x["chargement_s"], x["coupee"]) == ("test_lot1 T0", True, 5, 1, 1.5, False)
    f.close()
    with pytest.raises(TransientError):
        models.call(f.url, "modele-test", "x", timeout=5, log_path=log)
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2 and lines[1]["ok"] is False and lines[1]["erreur"], "a failed call is logged ok=false with its error"


def test_cut_answer_is_flagged(tmp_path):
    f = FakeOllama([{"response": "{\"a\"", "done_reason": "length"}])
    log = tmp_path / "l.jsonl"
    models.call(f.url, "m", "x", timeout=10, log_path=log, json_mode=True)
    assert json.loads(log.read_text().splitlines()[0])["coupee"] is True
    f.close()


def test_empty_json_answer_is_asked_again_without_format(tmp_path):
    # 09/12: gpt-oss in JSON mode sometimes answers nothing (15 writer refusals that day)
    f = FakeOllama([{"response": ""}, {"response": 'Voici : {"lecons": ["a"]} fin'}])
    log = tmp_path / "l.jsonl"
    ans = models.call(f.url, "gpt-oss:20b", "x", timeout=10, log_path=log, schema={"type": "object"})
    assert ans.text == '{"lecons": ["a"]}' and ans.retried_without_format
    assert "format" in f.bodies[0] and "format" not in f.bodies[1], "second call without the imposed format"
    assert "ONLY" in f.bodies[1]["prompt"]
    steps = [json.loads(x).get("etape") for x in log.read_text().splitlines()]
    assert "ia_json_vide" in steps and "ia_json_vide_relance" in steps
    f.close()


def test_model_sequence_per_attempt():
    seq = [["gpt-oss:20b", 4], ["qwen3-coder:30b", 2]]
    assert [models.model_for_attempt(k, seq) for k in range(1, 8)] == ["gpt-oss:20b"] * 4 + ["qwen3-coder:30b"] * 3
    assert models.model_for_attempt(1, None) is None


# ---------------------------------------------------------------- routing (test_routage)


def test_routing_by_category(tmp_path):
    assert routing.category(["src/espaces/Console.jsx", "tests/x.mjs"]) == "ui"
    assert routing.category(["sample_lab_api.js"]) == "js"
    assert routing.category(["helpers/a.py"]) == "py"
    db = tmp_path / "t.db"
    assert routing.choose("js", ["a", "b"], "a", db) is None, "no measure: no routing"
    E = (
        [{"ticket": "U1", "model": "a", "outcome": "controles", "seconds": 60}] * 8
        + [{"ticket": "U1", "model": "a", "outcome": "a_valider", "seconds": 60}] * 2
        + [{"ticket": "U1", "model": "b", "outcome": "a_valider", "seconds": 60}] * 5
        + [{"ticket": "U1", "model": "b", "outcome": "relecture", "seconds": 60}] * 5
        + [{"ticket": "U1", "model": "b", "outcome": None}] * 3
    )
    A = routing.compute(E, lambda tk: "js")
    assert A[("js", "a")][:2] == [10, 2] and A[("js", "b")][:2] == [10, 5]
    routing.record(A, "2026-12-01", db)
    assert routing.choose("js", ["a", "b"], "a", db) == "b", "clear gap: b chosen"
    assert routing.choose("ui", ["a", "b"], "a", db) is None, "other category: nothing"
    assert routing.choose("js", ["a"], "a", db) is None, "model outside the list ignored"
    assert routing.choose("js", ["a", "b"], "a", db, min_attempts=20) is None, "too few attempts: nothing"
    assert routing.choose("js", ["a", "b"], "a", db, margin=0.5) is None, "small gap: nothing"


# ---------------------------------------------------------------- built-ins use all this


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    yield app
    app.close()


def _ctx(u, **params):
    from usine.adapters.base import RunContext

    t = Task(ticket_id="tkt_x", title="write code", capability="x", params=params)
    return RunContext(task=t, inputs={}, run_id="run_x", workdir=u.settings.home, artifacts=u.artifacts,
                      deadline=time.monotonic() + 60, settings=u.settings)


def test_model_for_sequence_params_and_routing(u):
    u.settings.llm.sequences = {"coder": [["gpt-oss:20b", 2], ["qwen3-coder:30b", 1]]}
    assert model_for(_ctx(u, round=1), "coder") == "gpt-oss:20b"
    assert model_for(_ctx(u, round=3), "coder") == "qwen3-coder:30b"
    assert model_for(_ctx(u, round=1, model="x:1"), "coder") == "x:1", "params.model wins"
    stats = {("py", "gpt-oss:20b"): [10, 2, 600], ("py", "qwen3-coder:30b"): [10, 8, 600]}
    routing.record(stats, "2026-12-01", u.settings.db_path)
    assert model_for(_ctx(u, round=1, files=["app.py"]), "coder") == "qwen3-coder:30b", "measured better for Python"
    assert model_for(_ctx(u, round=1, files=["a.jsx"]), "coder") == "gpt-oss:20b", "no measure for screens"


def test_ask_json_logs_and_run_metrics(u):
    f = FakeOllama([{"response": "", "eval_count": 0}, {"response": '{"x": 1}'}, {"response": '{"x": 2}'}])
    u.settings.ollama.url = f.url

    def comp(ctx):
        a = ask_json(ctx, "planner", "give x", {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]})
        b = ask_model(ctx, "writer", "again", json_mode=True)
        return {"x": a["x"], "y": json.loads(b.text)["x"]}

    register("t.llm", comp)
    u.registry.register(ComponentManifest(id="t.llm", kind="script", capabilities=[{"name": "t.llm"}],
                                          execution={"adapter": "python", "config": {"callable": "t.llm"}}))
    t = u.engine.create_ticket("x")
    u.engine.activate(t.id)
    task = Task(ticket_id=t.id, title="llm", capability="t.llm")
    u.engine.add_tasks(t.id, [task])
    u.orchestrator.run_until_idle(20)
    run = u.store.find(Run, task_id=task.id)[0]
    assert u.store.require(Task, task.id).outputs == {"x": 1, "y": 2}, run.error
    assert run.metrics["llm_calls"] == 2.0 and run.metrics["prompt_tokens"] == 10.0, run.metrics
    assert f.bodies[0]["options"]["num_predict"] == 8000, "planner bound from [llm] max_tokens"
    log = (u.settings.home / "logs" / "llm_calls.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(log) >= 4 and any("ia_json_vide" in x for x in log)
    f.close()
