"""The mini tray that keeps the factory up: relaunch only after a stop nobody asked for, and only with a free card."""
from pathlib import Path

from usine import garde as G


def make(tmp_path, up=False, busy=None):
    calls = []
    state = {"up": up, "busy": busy}
    g = G.Garde(Path("C:/usine"), tmp_path, run=calls.append, up=lambda: state["up"], busy=lambda: state["busy"])
    return g, calls, state


def test_relaunch_after_two_failed_checks_with_a_free_card(tmp_path):
    g, calls, _ = make(tmp_path)
    assert g.check() == "rien : arrêt trop récent" and not calls
    assert g.check() == "relance" and calls[0][-1] == "start"


def test_a_wanted_stop_is_never_relaunched_and_the_stop_button_writes_the_marker(tmp_path):
    g, calls, _ = make(tmp_path)
    g.stop()
    assert (tmp_path / "arret_voulu").exists() and calls[-1][-1] == "stop"
    n = len(calls)
    g.check(), g.check(), g.check()
    assert len(calls) == n and g.last == "rien : arrêt voulu"


def test_a_busy_card_postpones_the_relaunch(tmp_path):
    g, calls, state = make(tmp_path, busy="ComfyUI travaille")
    g.check()
    assert g.check().startswith("rien : carte occupée") and not calls
    state["busy"] = None
    assert g.check() == "relance"


def test_the_relaunch_button_clears_the_marker_and_respects_a_busy_card_unless_forced(tmp_path):
    g, calls, state = make(tmp_path, busy="un modèle est chargé dans Ollama")
    g.stop()
    assert g.relaunch().startswith("rien : carte occupée") and not (tmp_path / "arret_voulu").exists()
    assert g.relaunch(force=True) == "relance" and calls[-1][-1] == "start"


def test_a_running_factory_is_left_alone(tmp_path):
    g, calls, _ = make(tmp_path, up=True)
    assert g.check() == "rien : usine en marche" and not calls


def test_the_menu_shows_what_runs_and_offers_the_action_that_makes_sense():
    up = [i.label for i in G.menu_items(True, "en cours : Vidéo (pc8y8v) · ComfyUI fabrique", "")]
    assert up == ["en cours : Vidéo (pc8y8v) · ComfyUI fabrique", "Montrer", "Arrêter", "Redémarrer", "Quitter la garde"]
    down = G.menu_items(False, "usine arrêtée", "rien : carte occupée (ComfyUI travaille)")
    assert [i.label for i in down][2:] == ["Montrer", "Relancer", "Redémarrer", "Quitter la garde"] and not down[2].enabled


def test_restart_runs_the_launcher_restart_and_keeps_the_guard_watching(tmp_path):
    g, calls, _ = make(tmp_path)
    g.stop()
    g.restart()
    assert calls[-1][-1] == "restart" and not (tmp_path / "arret_voulu").exists()


def test_activity_line_reads_the_overview(monkeypatch):
    import json

    monkeypatch.setattr(G, "_get", lambda url, timeout=4.0: json.dumps({"running": {"task": {"title": "Produire Final Combat Video", "ticket_id": "tkt_abcdefpc8y8v"}}, "gpu_state": {"label": "ComfyUI fabrique une vidéo"}}).encode())
    assert G.activity() == "en cours : Produire Final Combat Video (pc8y8v) · ComfyUI fabrique une vidéo"


def test_activity_line_accepts_a_list_of_runs_and_nothing_running(monkeypatch):
    import json

    answer = {"running": [{"task": {"title": "Vidéo", "ticket_id": "tkt_xxxxxxabcdef"}}], "gpu_state": {"label": "libre"}}
    monkeypatch.setattr(G, "_get", lambda url, timeout=4.0: json.dumps(answer).encode())
    assert G.activity() == "en cours : Vidéo (abcdef) · libre"
    answer["running"] = []
    assert G.activity() == "rien en cours · libre"
