"""P0 — a configured Ollama model that is absent must wait, not fail the step.

22/12: a model being replaced caused a burst of HTTP 404 ``model ... not found`` across several
bench tickets, each counted as a component failure. A missing model is an environment condition:
the step goes back to the queue without consuming an attempt and is retried once the model is
back.
"""

from __future__ import annotations

import io
import urllib.error

import pytest

from usine.adapters import ollama, register
from usine.adapters.base import AdapterError, CardBusy, ModelUnavailable, TransientError
from usine.app import build
from usine.config import load
from usine.contracts import ComponentManifest, Run, RunStatus, Task, TaskStatus
from usine.orchestrator import failure_kind_of


@pytest.fixture
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "16000")
    app = build(load())
    yield app
    app.close()


def _fail(code, body):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(body))

    return urlopen


def test_http_404_model_not_found_raises_model_unavailable(monkeypatch):
    monkeypatch.setattr(
        ollama.urllib.request, "urlopen",
        _fail(404, b'{"error":"model \'gemma4-26b:latest\' not found, try pulling it first"}'),
    )
    with pytest.raises(ModelUnavailable) as e:
        ollama._http("http://x/api/generate", {"model": "gemma4-26b:latest", "keep_alive": 0}, 1)
    assert "gemma4-26b:latest" in str(e.value) and "404" in str(e.value)


def test_other_http_errors_keep_their_meaning(monkeypatch):
    # A 404 that is not about a model is an ordinary adapter error, not a model wait.
    monkeypatch.setattr(ollama.urllib.request, "urlopen", _fail(404, b'{"error":"path not found"}'))
    with pytest.raises(AdapterError) as e:
        ollama._http("http://x/api/generate", {"model": "m", "keep_alive": 0}, 1)
    assert not isinstance(e.value, ModelUnavailable)
    # A 500 stays transient (backend crash), still not a ModelUnavailable.
    monkeypatch.setattr(ollama.urllib.request, "urlopen", _fail(500, b'{"error":"boom"}'))
    with pytest.raises(TransientError) as e2:
        ollama._http("http://x/api/generate", {"model": "m", "keep_alive": 0}, 1)
    assert not isinstance(e2.value, (ModelUnavailable, CardBusy))


def test_model_unavailable_is_an_environment_failure_not_a_component_failure():
    assert failure_kind_of(ModelUnavailable("modèle absent")) == "environment"
    assert failure_kind_of(AdapterError("sortie invalide")) == "component"


def test_missing_model_puts_the_step_back_without_counting_an_attempt(u):
    calls = []

    def flaky(ctx):
        calls.append(1)
        if len(calls) == 1:
            raise ModelUnavailable("ollama: modèle « gemma » absent du serveur (HTTP 404)")
        return {"ok": True}

    register("wait.model", flaky)
    u.registry.register(ComponentManifest(
        id="wait.model", kind="script", capabilities=[{"name": "text.wait", "quality": 0.5}],
        execution={"adapter": "python", "config": {"callable": "wait.model"}},
    ))
    u.orchestrator.model_wait_s = 0
    t = u.engine.create_ticket("Demo ticket")
    u.engine.activate(t.id)
    a = Task(ticket_id=t.id, title="Write", capability="text.wait")
    u.engine.add_tasks(t.id, [a])
    u.orchestrator.run_until_idle(10)
    task = u.store.require(Task, a.id)
    assert task.status == TaskStatus.SUCCEEDED and task.outputs == {"ok": True}
    assert len(calls) == 2
    assert task.attempts == 1, "the interrupted try must not count against the step"
    assert task.excluded_components == [], "the component must not be ruled out for a missing model"
    runs = u.store.find(Run, task_id=a.id)
    assert [r.status for r in runs].count(RunStatus.INTERRUPTED) == 1
    assert "absent" in (next(r for r in runs if r.status == RunStatus.INTERRUPTED).error or "")
