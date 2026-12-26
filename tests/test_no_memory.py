import io
import urllib.error

import pytest

from usine.adapters import ollama
from usine.adapters.base import CardBusy, TransientError


def _fail(body):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "x", {}, io.BytesIO(body))

    return urlopen


def test_a_model_that_does_not_fit_in_memory_waits_instead_of_failing(monkeypatch):
    monkeypatch.setattr(ollama, "NO_MEMORY_WAIT_S", 0)
    monkeypatch.setattr(ollama.urllib.request, "urlopen", _fail(b'{"error":"ggml_backend_cpu_buffer_type_alloc_buffer: failed to allocate buffer"}'))
    with pytest.raises(CardBusy):
        ollama._http("http://x", {}, 1)
    monkeypatch.setattr(ollama.urllib.request, "urlopen", _fail(b'{"error":"boom"}'))
    with pytest.raises(TransientError) as e:
        ollama._http("http://x", {}, 1)
    assert not isinstance(e.value, CardBusy)
