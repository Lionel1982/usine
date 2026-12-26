"""One read model of the engines and one release command (fake engines: nothing here touches Ollama or ComfyUI)."""

from __future__ import annotations

from usine import engines_view
from usine import host as host_mod


class FakeGate:
    ollama = "http://ollama.test"
    comfy = "http://comfy.test"

    def __init__(self):
        self.unloaded = 0
        self.freed = 0

    def unload_ollama(self):
        self.unloaded += 1
        return ["qwen3:30b"]

    def free_comfy(self):
        self.freed += 1


def fake_get(comfy_busy: bool):
    def get(url: str) -> dict:
        if url.endswith("/api/ps"):
            return {"models": [{"name": "qwen3:30b", "size": 18 << 30, "size_vram": 14 << 30}]}
        if url.endswith("/queue"):
            return {"queue_running": [1] if comfy_busy else [], "queue_pending": []}
        if url.endswith("/system_stats"):
            return {"devices": [{"vram_total": 16 << 30, "vram_free": 6 << 30}]}
        raise AssertionError(url)

    return get


GPU = lambda: {"total_mb": 16303, "used_mb": 15000, "free_mb": 1303}  # noqa: E731


def test_snapshot_reads_both_engines_and_never_raises():
    view = engines_view.snapshot(FakeGate(), None, get=fake_get(False), gpu=GPU, ram=lambda: {"total_mb": 32000, "free_mb": 600})
    assert view["engines"]["ollama"]["models"][0]["vram_mb"] == 14336 and view["engines"]["ollama"]["vram_mb"] == 14336
    assert view["engines"]["comfyui"]["busy"] is False and view["engines"]["comfyui"]["vram_free_mb"] == 6144
    assert view["ram"]["free_mb"] == 600

    def boom(url):
        raise OSError("down")

    down = engines_view.snapshot(FakeGate(), None, get=boom, gpu=dict, ram=dict)
    assert down["engines"]["ollama"]["reachable"] is False and down["engines"]["comfyui"]["reachable"] is False


def test_release_refuses_a_working_engine_and_frees_an_idle_one(monkeypatch):
    monkeypatch.setattr(host_mod, "ollama_actif", lambda: 0)
    gate = FakeGate()
    busy = engines_view.snapshot(gate, None, get=fake_get(True), gpu=GPU, ram=dict)
    refused = engines_view.release(gate, "comfyui", view=busy)
    assert refused["ok"] is False and "travaille" in refused["why"] and gate.freed == 0
    idle = engines_view.snapshot(gate, None, get=fake_get(False), gpu=GPU, ram=dict)
    assert engines_view.release(gate, "comfyui", view=idle)["ok"] and gate.freed == 1
    assert engines_view.release(gate, "ollama", view=idle) == {"ok": True, "engine": "ollama", "freed": ["qwen3:30b"]}
    monkeypatch.setattr(host_mod, "ollama_actif", lambda: 1)
    assert engines_view.release(gate, "ollama", view=idle)["ok"] is False
    assert engines_view.release(gate, "blender", view=idle)["ok"] is False


def test_advice_releases_idle_engines_only_and_says_when_it_will_not_fit():
    gate = FakeGate()
    idle = engines_view.snapshot(gate, None, get=fake_get(False), gpu=GPU, ram=dict)
    a = engines_view.advice(idle, 12000)
    assert a["fits"] is True and [r["engine"] for r in a["release"]] == ["ollama", "comfyui"]
    assert engines_view.advice(idle, 1000)["release"] == []
    busy = engines_view.snapshot(gate, None, get=fake_get(True), gpu=GPU, ram=dict)
    b = engines_view.advice(busy, 20000)
    assert b["fits"] is False and b["busy_engines"] == ["comfyui"] and "attente" in b["why"]
