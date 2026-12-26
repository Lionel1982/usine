"""24/12: speed and card share in the call journal, and the bounded model trial (essais_modeles.json)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from usine import autochoice, models


def test_speed_fields_from_ollama_counters():
    f = models.speed_fields({"eval_count": 200, "eval_duration": 2e9, "prompt_eval_count": 3000, "prompt_eval_duration": 1.5e9})
    assert f == {"tok_s": 100.0, "prompt_tok_s": 2000.0}
    assert models.speed_fields({"total_duration": 12.34e9})["calcul_s"] == 12.3
    assert models.speed_fields({"eval_count": 5}) == {}
    assert models.speed_fields({"eval_count": 5, "eval_duration": 0}) == {}


def _ps_server(models_list):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            b = json.dumps({"models": models_list}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def test_gpu_share_reads_api_ps_and_never_raises():
    srv, url = _ps_server([{"name": "big:latest", "size": 1000, "size_vram": 750}, {"name": "ok", "size": 10, "size_vram": 10}])
    try:
        assert models.gpu_share(url, "big:latest") == 75
        assert models.gpu_share(url, "ok") == 100
        assert models.gpu_share(url, "absent") is None
    finally:
        srv.shutdown()
    assert models.gpu_share("http://127.0.0.1:1", "x") is None


def _log(home, rows):
    d = home / "logs"
    d.mkdir(parents=True, exist_ok=True)
    (d / "llm_calls.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def _call(role, model, ok=True, **kw):
    return {"qui": f"{role} x", "modele": model, "profil": "texte", "ok": ok, "secondes": 10, **kw}


def test_speed_stats_medians_and_lowest_card_share(tmp_path):
    _log(tmp_path, [_call("planner", "a", tok_s=10, gpu_pct=100, secondes=100), _call("planner", "a", tok_s=30, gpu_pct=60, secondes=50),
                    _call("planner", "b", tok_s=120, gpu_pct=100), _call("judge", "b", tok_s=1), _call("planner", "c")])
    st = autochoice.speed_stats(tmp_path / "logs" / "llm_calls.jsonl", "planner")
    assert st["a"] == {"calls": 2, "tok_s": 20.0, "prompt_tok_s": None, "seconds": 75.0, "gpu_pct": 60}
    assert st["b"]["tok_s"] == 120.0 and "c" not in st
    assert autochoice.speed_stats(tmp_path / "none.jsonl") == {}


def _conf(home, **kw):
    (home / "essais_modeles.json").write_text(json.dumps({"planner": {"model": "t", **kw}}), encoding="utf-8")


def test_trial_is_off_without_the_file_and_when_not_installed(tmp_path):
    _log(tmp_path, [_call("planner", "cfg")] * 8)
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg", "t"}) is None
    _conf(tmp_path, every=4)
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg"}) is None
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg", "t"})[0] == "t"
    assert autochoice.trial(tmp_path, "planner", "t", {"t"}) is None  # already the configured model


def test_trial_keeps_the_ratio_and_the_cap(tmp_path):
    _conf(tmp_path, every=4, max=2)
    _log(tmp_path, [_call("planner", "cfg")] * 3)
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg", "t"}) is None  # 0 trials but only 3 normal calls: not yet 4
    _log(tmp_path, [_call("planner", "cfg")] * 4)
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg", "t"}) is not None
    _log(tmp_path, [_call("planner", "cfg")] * 4 + [_call("planner", "t")])
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg", "t"}) is None  # 1 trial needs 4 more normal calls
    _log(tmp_path, [_call("planner", "cfg")] * 40 + [_call("planner", "t")] * 2)
    assert autochoice.trial(tmp_path, "planner", "cfg", {"cfg", "t"}) is None  # cap reached


def test_model_for_takes_the_trial_on_first_attempt_only(tmp_path, monkeypatch):
    from usine.builtins import llm

    _conf(tmp_path, every=2)
    _log(tmp_path, [_call("planner", "cfg")] * 2)
    monkeypatch.setattr(autochoice, "installed", lambda url: {"cfg", "t"})
    logs = []
    s = SimpleNamespace(models={"planner": "cfg"}, home=tmp_path, db_path=tmp_path / "x.db", ollama=SimpleNamespace(url="http://x"),
                        llm=SimpleNamespace(sequences={}, routing=True, routing_min_attempts=8, routing_margin=0.15))
    ctx = SimpleNamespace(params={}, inputs={}, settings=s, log=logs.append)
    assert llm.model_for(ctx, "planner") == "t" and "essai de t" in logs[0]
    ctx.params = {"round": 2}
    assert llm.model_for(ctx, "planner") == "cfg"
    ctx.params = {"model": "cfg"}
    assert llm.model_for(ctx, "planner") == "cfg"


def test_a_clearly_faster_model_is_preferred_only_at_close_verified_success(tmp_path):
    slow = [_call("planner", "slow", tok_s=10, secondes=100, entree=10000)] * 9 + [_call("planner", "slow", ok=False, tok_s=10, secondes=100, entree=10000)]
    fast = [_call("planner", "fast", tok_s=100, secondes=20, entree=9000)] * 9 + [_call("planner", "fast", ok=False, tok_s=100, secondes=20, entree=9000)]
    _log(tmp_path, slow + fast)
    model, why = autochoice.pick(tmp_path, "planner", "slow", {"slow", "fast"})
    assert model == "fast" and "20 % de la durée" in why
    assert autochoice.pick(tmp_path, "planner", "slow", {"slow"}) is None  # not installed
    # success clearly lower: success stays the first criterion (the fast one has 6/10)
    _log(tmp_path, slow + [_call("planner", "fast", tok_s=100, secondes=20, entree=9000)] * 6 + [_call("planner", "fast", ok=False, tok_s=100, secondes=20, entree=9000)] * 4)
    assert autochoice.pick(tmp_path, "planner", "slow", {"slow", "fast"}) is None
    # not clearly faster (80 s against 100 s)
    _log(tmp_path, slow + [dict(c, secondes=80) for c in fast])
    assert autochoice.pick(tmp_path, "planner", "slow", {"slow", "fast"}) is None
    # failed calls without speed data (outages) never count as speed evidence
    _log(tmp_path, slow + [_call("planner", "fast")] * 10)
    assert autochoice.pick(tmp_path, "planner", "slow", {"slow", "fast"}) is None


def test_the_call_line_separates_computing_from_waiting_for_the_card(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "generate", lambda url, body, timeout, gate=None: {"response": "x", "eval_count": 10, "eval_duration": 1e9, "total_duration": 2e9})
    monkeypatch.setattr(models, "gpu_share", lambda url, model: 91)
    t = iter([100.0, 108.0])
    monkeypatch.setattr(models.time, "monotonic", lambda: next(t))
    log = tmp_path / "logs" / "llm_calls.jsonl"
    models.call("http://x", "m", "p", timeout=5, log_path=log, who="planner t")
    line = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert line["secondes"] == 8.0 and line["calcul_s"] == 2.0 and line["attente_s"] == 6.0 and line["gpu_pct"] == 91


def test_trial_think_applies_to_the_trial_model_only(tmp_path):
    (tmp_path / "essais_modeles.json").write_text(json.dumps({"planner": {"model": "t", "think": "low"}}), encoding="utf-8")
    assert autochoice.trial_think(tmp_path, "planner", "t") == "low"
    assert autochoice.trial_think(tmp_path, "planner", "cfg") is None
    assert autochoice.trial_think(tmp_path, "judge", "t") is None
    (tmp_path / "essais_modeles.json").write_text(json.dumps({"planner": {"model": "t", "think": "weird"}}), encoding="utf-8")
    assert autochoice.trial_think(tmp_path, "planner", "t") is None


def test_a_model_doing_much_smaller_calls_is_not_comparable(tmp_path):
    """25/12: qwen3-vl (tiny verdicts, 0.7 s) must not take the planner role from gemma4 (big plans, 30 s)."""
    big = [dict(_call("planner", "plan", tok_s=100, secondes=30), qui="planner Plan the work")] * 10
    small = [dict(_call("planner", "small", tok_s=110, secondes=0.7), qui="planner Verdict du juge")] * 10
    _log(tmp_path, big + small)
    assert autochoice.pick(tmp_path, "planner", "plan", {"plan", "small"}) is None  # no task done by both
    same = [dict(_call("planner", "small", tok_s=110, secondes=8), qui="planner Plan the work")] * 10
    _log(tmp_path, big + small + same)
    assert autochoice.pick(tmp_path, "planner", "plan", {"plan", "small"})[0] == "small"
