"""15/12 (page Modèles : « aucun modèle… on améliore l'usine »): every role shows the model it really calls, in French, and the
roles bench measures each installed model on each role with cases checked by the program."""

import http.server
import json
import threading

from usine import model_switch as MS
from usine import role_bench as RB
from usine.evidence.view import ROLES, models_view


def test_every_role_has_cases_with_a_right_and_a_wrong_answer():
    import importlib.util

    for role in RB.BENCH_ROLES:
        if role == "ui_tester" and importlib.util.find_spec("PIL") is None:
            continue  # the screenshots are drawn with Pillow (installed on the PC)
        cs = RB.cases(role)
        assert len(cs) >= 4, role
    rv = {c["id"]: c for c in RB.cases("reviewer")}
    assert rv["off_by_one"]["check"]({"verdict": "ko"}) and not rv["off_by_one"]["check"]({"verdict": "ok"})
    ar = {c["id"]: c for c in RB.cases("architect")}
    assert ar["onglet"]["check"]({"fichiers": ["src/espaces/Agents.jsx (page Agents)"]})
    assert not ar["onglet"]["check"]({"fichiers": ["server.js", "a", "b", "src/espaces/Agents.jsx"]})
    wr = RB.cases("writer")[0]["check"]
    assert wr({"fichiers": ["src/espaces/Agents.jsx"], "test_chemin": "tests/gain_claude.mjs", "spec": "x" * 90})
    assert not wr({"fichiers": ["src/espaces/Agents.jsx"], "test_chemin": "test.py", "spec": "x" * 90})
    dc = RB.cases("decomposer")[3]["check"]
    assert dc(
        {
            "parties": [
                {"titre": "Contact", "description": ""},
                {"titre": "FAQ", "description": ""},
                {"titre": "Plan du site", "description": ""},
            ]
        }
    )


def _fake_ollama(answers):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj):
            b = json.dumps(obj).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self._send(
                {
                    "models": [
                        {"name": "good:1", "size_vram": 8 * 2**30, "size": 8 * 2**30},
                        {"name": "slow:1", "size_vram": 10 * 2**30, "size": 14 * 2**30},
                    ]
                }
            )

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "messages" not in body:
                return self._send({})
            self._send(
                {
                    "message": {"content": json.dumps(answers(body["model"], body["messages"][0]["content"]))},
                    "eval_count": 100,
                    "eval_duration": 2e9,
                }
            )

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_bench_measures_and_chooses(tmp_path):
    def answers(model, prompt):
        if model == "good:1":
            return {"verdict": "ko" if any(w in prompt for w in ("+ 1)", "'\" + nom", "etat = '", "is None")) else "ok", "problemes": []}
        return {"verdict": "ok", "problemes": []}

    srv = _fake_ollama(answers)
    url = f"http://127.0.0.1:{srv.server_port}"
    n = RB.run(tmp_path, url, ("reviewer",), ["good:1", "slow:1", "absent:1"], [], installed={"good:1", "slow:1"}, log=lambda m: None)
    assert n == 12
    rs = {r.model: r for r in RB.results(tmp_path)}
    assert rs["good:1"].successes == 6 and rs["slow:1"].successes == 2 and rs["good:1"].tokens_s == 50.0
    assert "8.0 Go sur la carte" in rs["good:1"].note and "mémoire vive" in rs["slow:1"].note
    assert RB.best(tmp_path, "reviewer").model == "good:1"
    srv.shutdown()


def test_models_page_names_every_role_in_french_and_the_model_really_called(tmp_path):
    v = models_view(
        tmp_path,
        None,
        {"planner": "qwen3-coder:30b"},
        [],
        {"reviewer": {"model": "qwen2.5-coder:14b", "where": "loop_default"}},
    )
    roles = {r["role"]: r for r in v["roles"]}
    assert "doctor" not in roles and "judge" in ROLES
    assert roles["reviewer"]["selected"] == "qwen2.5-coder:14b" and roles["reviewer"]["where"] == "loop_default"
    assert roles["planner"]["where"] == "models"
    assert roles["judge"]["note"] == "no model chosen and never measured"  # the page shows it in French


def test_new_roles_can_be_switched(tmp_path):
    toml = tmp_path / "usine.toml"
    toml.write_text(
        '[models]\nplanner = "a"\n\n[[projects]]\nid = "studio"\nroot = "x"\n[projects.settings.repo]\ndev_modeles = ["m"]\n',
        encoding="utf-8",
    )
    r = MS.apply_switch(toml, "reviewer", "gpt-oss:20b")
    assert r["changed"] == {"studio.relecteur_modele": (None, "gpt-oss:20b")}
    r = MS.apply_switch(toml, "decomposer", "gpt-oss:20b")
    assert "models.decomposer" in r["changed"]
    assert MS.effective(toml)["studio"]["ui_tester"]["model"] == "qwen3-vl:8b-instruct"


# ---- progress read by the Overview (15/12)
def test_run_writes_progress_and_status(tmp_path, monkeypatch):
    import json as _j

    from usine import role_bench as RB

    monkeypatch.setattr(RB, "ask", lambda *a, **k: {"answer": {}, "seconds": 1.0, "tokens_s": 5.0})
    monkeypatch.setattr(RB, "vram_mb", lambda *a: (None, None))
    monkeypatch.setattr(RB, "unload", lambda *a: None)
    seen = []
    RB.run(tmp_path, "http://x", ("reviewer",), ["m1"], [], None, lambda m: None, lambda: seen.append(RB.status(tmp_path)))
    assert seen[0]["phase"] == "waiting" and seen[0]["model"] == "m1"
    total = len(RB.cases("reviewer"))
    assert seen[-1]["total"] == total and seen[-1]["done"] == total - 1
    assert RB.status(tmp_path) is None  # finished: nothing to show
    assert _j.loads(RB.progress_file(tmp_path).read_text())["phase"] == "done"


def test_status_percent_and_eta(tmp_path):
    from usine import role_bench as RB

    RB.progress_update(tmp_path, phase="running", total=100, done=20, started=1000.0, model="m", role="reviewer", case="a")
    d = RB.status(tmp_path, now=1000.0 + 200)
    assert d["percent"] == 20 and d["eta"] == 1000.0 + 1000


def test_status_from_log_of_an_older_bench(tmp_path):
    import os
    import time

    from usine import role_bench as RB

    d = tmp_path / "bench_roles"
    d.mkdir()
    log = d / "bench.log"
    log.write_text(
        "[10:00:00] carte graphique occupée, j'attends : x\n"
        "[10:10:00] gpt-oss:20b reviewer a : réussi (1.0 s)\n"
        "[10:10:05] gpt-oss:20b reviewer b : échec (1.0 s)\n"
        "[10:10:10] gpt-oss:20b reviewer c : réussi (1.0 s)\n",
        encoding="utf-8",
    )
    now = time.time()
    os.utime(log, (now, now))
    s = RB.status(tmp_path, now)
    assert s["done"] == 3 and s["model"] == "gpt-oss:20b" and s["total"] > 3 and 0 < s["percent"] < 100
    os.utime(log, (now - 3600, now - 3600))
    assert RB.status(tmp_path, now) is None
