"""ComfyUI is an on-demand GPU worker: a server started by the factory must be stopped after its media step, an external one is left alone."""
from __future__ import annotations

from usine import host


class FakeProc:
    pid = 4242

    def poll(self):
        return None


def test_gate_owns_and_stops_only_the_comfyui_it_started(tmp_path, monkeypatch):
    gate = host.GpuGate("http://127.0.0.1:11434", "http://127.0.0.1:8188")
    started = {"ok": False}

    def get_json(url, timeout=5):
        if not started["ok"]:
            raise OSError("not started")
        return {"ok": True}

    def popen(*args, **kwargs):
        started["ok"] = True
        return FakeProc()

    killed = []
    monkeypatch.setattr(host, "_get_json", get_json)
    monkeypatch.setattr(host.subprocess, "Popen", popen)
    monkeypatch.setattr(host.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr("usine.adapters.subprocess_cmd.kill_tree", lambda pid: killed.append(pid))
    assert gate.ensure_comfy(python="python", cwd=tmp_path, wait_s=5)
    assert gate._comfy_proc is not None
    assert gate.shutdown_comfy_if_owned() is True
    assert killed == [4242]
    assert gate.shutdown_comfy_if_owned() is False and killed == [4242]


def test_gate_does_not_stop_an_external_comfyui(tmp_path, monkeypatch):
    gate = host.GpuGate("http://127.0.0.1:11434", "http://127.0.0.1:8188")
    monkeypatch.setattr(host, "_get_json", lambda url, timeout=5: {"ok": True})
    monkeypatch.setattr(host.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start")))
    assert gate.ensure_comfy(python="python", cwd=tmp_path, wait_s=5)
    assert gate._comfy_proc is None
    assert gate.shutdown_comfy_if_owned() is False
