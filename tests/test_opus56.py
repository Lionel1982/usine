"""23/12 (Opus 5.6 analysis): three fixes, each with a frozen case."""

from __future__ import annotations

import json
import time
from pathlib import Path

from usine import autochoice
from usine.host import GpuGate
from usine.models import is_outage


# ---------------------------------------------------------------- 1. grace after the factory's own render
def _gate(history, queue=None, monkeypatch=None):
    g = GpuGate("http://x", "http://c")

    def fake(url, timeout=None):
        if "/queue" in url:
            return queue or {"queue_running": [], "queue_pending": []}
        return history

    import usine.host as host

    return g, host, fake


def _hist(ago_s, client):
    ts = int((time.time() - ago_s) * 1000)
    prompt = [1, "p1", {}, {"client_id": client} if client else {}, []]
    return {"p1": {"prompt": prompt, "status": {"messages": [["execution_success", {"timestamp": ts}]]}}}


def _busy(monkeypatch, history, queue=None):
    g, host, fake = _gate(history, queue)
    monkeypatch.setattr(host, "_get_json", fake)
    return g.comfy_busy()


def test_own_render_does_not_hold_the_card(monkeypatch):
    assert _busy(monkeypatch, _hist(10, "usine")) is False


def test_foreign_render_keeps_the_grace(monkeypatch):
    assert _busy(monkeypatch, _hist(10, "studio")) is True


def test_unknown_origin_keeps_the_grace(monkeypatch):
    assert _busy(monkeypatch, _hist(10, None)) is True


def test_non_empty_queue_is_always_busy(monkeypatch):
    assert _busy(monkeypatch, _hist(10, "usine"), {"queue_running": [[1]], "queue_pending": []}) is True


def test_grace_expires(monkeypatch):
    assert _busy(monkeypatch, _hist(600, "studio")) is False


# ---------------------------------------------------------------- 2. skill.gap signalled once per ticket
def test_note_gap_remembers_every_ticket(tmp_path):
    from types import SimpleNamespace

    from usine import skills

    class Store:
        d: dict = {}

        def meta_get(self, k, default=None):
            return self.d.get(k, default)

        def meta_set(self, k, v):
            self.d[k] = v

    events: list = []
    engine = SimpleNamespace(store=Store(), bus=SimpleNamespace(emit=lambda *a, **k: events.append(a)), open_decision=lambda *a, **k: None)

    class Req:
        def model_dump(self, mode="json"):
            return {}

    for _turn in range(100):
        for i in range(48):
            task = SimpleNamespace(capability="cap.x", ticket_id=f"T{i}", id=f"t{i}", contract=None, requirements=Req())
            skills.note_gap(engine, None, None, task, ["none"])
    assert len([e for e in events if e[0] == "skill.gap"]) == 48  # was 4 800 with the 20-ticket cut


# ---------------------------------------------------------------- 3. outages are not model failures
def test_is_outage():
    assert is_outage("GPU r\u00e9serv\u00e9 : file ComfyUI occup\u00e9e")
    assert is_outage("<urlopen error [WinError 10061] connection refused>")
    assert is_outage("timed out")
    assert not is_outage("invalid JSON from model")
    assert not is_outage(None)


def _line(model, ok, erreur=None, panne=None):
    d = {"profil": "texte", "qui": "planner x", "modele": model, "ok": ok, "erreur": erreur, "secondes": 1}
    if panne is not None:
        d["panne"] = panne
    return json.dumps(d)


def test_call_stats_ignores_outages(tmp_path: Path):
    log = tmp_path / "llm_calls.jsonl"
    rows = [_line("good", True)] * 662
    rows += [_line("good", False, "GPU r\u00e9serv\u00e9 : file ComfyUI occup\u00e9e")] * 300  # old line, no flag
    rows += [_line("good", False, "x", panne=True)] * 50  # new line, flagged
    rows += [_line("good", False, "invalid JSON")] * 2
    log.write_text("\n".join(rows), encoding="utf-8")
    n, ok, _ = autochoice.call_stats(log, "planner")["good"]
    assert (n, ok) == (664, 662)
