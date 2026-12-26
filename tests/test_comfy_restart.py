"""25/12 (the owner): bouton « Redémarrer ComfyUI » : arrêt puis relance, confirmation si ComfyUI travaille."""

import pytest

from usine import web
from usine.builtins import comfy


class Fake(comfy.Comfy):
    def __init__(self, up=True, queue=None):
        self.url, self.up, self.queue, self.events = "http://127.0.0.1:8188", up, queue or {"queue_running": [], "queue_pending": []}, []

    def alive(self):
        return self.up

    def listening_pids(self):
        return [4242] if self.up else []

    def ensure(self, gate=None, log=print, wait_s=360):
        self.events.append("start")
        self.up = True


def test_restart_kills_the_listener_then_starts(monkeypatch):
    c = Fake()
    monkeypatch.setattr(comfy.host, "kill_tree", lambda pid: (c.events.append(f"kill {pid}"), setattr(c, "up", False)))
    monkeypatch.setattr("psutil.pid_exists", lambda p: False)
    out = c.restart()
    assert c.events == ["kill 4242", "start"] and out == {"stopped": [4242], "alive": True}


def test_restart_when_stopped_just_starts():
    c = Fake(up=False)
    assert c.restart() == {"stopped": [], "alive": True} and c.events == ["start"]


def test_stop_server_fails_when_it_still_answers(monkeypatch):
    c = Fake()
    monkeypatch.setattr(comfy.host, "kill_tree", lambda pid: None)
    monkeypatch.setattr("psutil.pid_exists", lambda p: True)
    with pytest.raises(comfy.TransientError):
        c.stop_server(wait_s=0)


def test_probe_says_what_would_be_cut_and_changes_nothing(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        fake = Fake(queue={"queue_running": [[1, "a"]], "queue_pending": [[2, "b"], [3, "c"]]})
        monkeypatch.setattr(comfy, "Comfy", lambda *a, **k: fake)
        api = web.Api(u)
        monkeypatch.setattr(api, "_comfy_queue", lambda: {"running": 1, "waiting": 2})
        out = api.comfyui_restart({})
        assert out["needs_confirmation"] is True and out["queue"] == {"running": 1, "waiting": 2} and fake.events == []
        monkeypatch.setattr(api, "_comfy_queue", lambda: {"running": 0, "waiting": 0})
        assert api.comfyui_restart({})["needs_confirmation"] is False
    finally:
        u.close()
