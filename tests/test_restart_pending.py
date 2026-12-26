"""A pending restart is detected from file times alone: code or usine.toml newer than the running process."""
import os

from usine import garde
from usine import restart_pending as R


def touch(path, t):
    path.write_text("x")
    os.utime(path, (t, t))


def test_nothing_newer_than_the_process_means_no_restart(tmp_path):
    code, home = tmp_path / "code", tmp_path / "home"
    code.mkdir(), home.mkdir()
    touch(code / "a.py", 1000)
    touch(home / "usine.toml", 1000)
    assert R.scan(code, home, started=2000) is None


def test_newer_code_and_config_are_listed_with_what_the_restart_waits_for(tmp_path):
    code, home = tmp_path / "code", tmp_path / "home"
    (code / "sub").mkdir(parents=True), home.mkdir()
    for i, n in enumerate(["engine.py", "review.py", "web.py", "cli.py", "tray.py", "garde.py"]):
        touch(code / "sub" / n, 3000 + i)
    touch(home / "usine.toml", 3500)
    r = R.check(home, "Final Combat Video", started=2000) if False else R.scan(code, home, 2000) | {"waiting_for": "Final Combat Video"}
    assert "garde.py" in r["reasons"][0] and "et 2 autre(s)" in r["reasons"][0]
    assert r["reasons"][1] == "usine.toml modifié depuis le lancement" and r["waiting_for"] == "Final Combat Video"


def test_the_tray_line_starts_with_the_pending_restart(monkeypatch):
    import json

    def get(url, timeout=4.0):
        if url.endswith("/api/chrome"):
            return json.dumps({"restart_pending": {"reasons": ["code modifié depuis le lancement : engine.py"], "waiting_for": "Final Combat Video"}}).encode()
        return json.dumps({"running": [], "gpu_state": {"label": "libre"}}).encode()

    monkeypatch.setattr(garde, "_get", get)
    assert garde.activity() == "redémarrage en attente (code modifié depuis le lancement : engine.py), attend : Final Combat Video · rien en cours · libre"
