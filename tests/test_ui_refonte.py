"""Refonte de la coquille : le seul nouvel endpoint est /api/chrome (barre supérieure permanente)."""

from __future__ import annotations

import json
import re
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.web import Api, make_handler


def test_chrome_est_leger_et_suffisant_pour_la_barre_superieure(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        data = Api(u).chrome()
        assert set(data) == {"pause_globale", "resources", "decisions", "gpu", "restart_pending", "started_at", "version"}
        assert isinstance(data["decisions"], int) and data["decisions"] == 0
        assert "pause_globale" in data and data["pause_globale"]["active"] is False
        gpu = data["resources"]["gpu_vram_mb"]
        assert set(gpu) >= {"total", "reserved"} and gpu["total"] >= 0
        assert "card" in data["gpu"]
        if data["gpu"]["card"] is None:
            pytest.skip("no GPU card exposed on this machine")
        assert "util" in data["gpu"]["card"]
        # la barre supérieure n'a pas besoin du contenu lourd de la Vue d'ensemble
        assert "deliveries" not in data and "triage" not in data and "queue" not in data

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/chrome", timeout=10) as r:
                assert r.status == 200
                payload = json.loads(r.read())
            assert set(payload) == {"pause_globale", "resources", "decisions", "gpu", "restart_pending", "started_at", "version"}
        finally:
            httpd.shutdown()
    finally:
        u.close()


def test_la_coquille_studio_a_une_navigation_par_activite_et_une_activite_en_tiroir(tmp_path, monkeypatch):
    """L'index porte la coque studio : navigation par activité, Activité, recherche globale."""
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/", timeout=10) as r:
            html = r.read().decode("utf-8")
        for marker in (
            'class="app-shell"', 'class="sidebar"', 'id="sidebar"', 'class="topbar"', 'class="mobile-bar"',
            'id="activity-drawer"', 'id="cmd-input"', 'id="pause-top"',
        ):
            assert marker in html, marker
        assert "data-space=" not in html  # l'ancienne barre à quatre espaces n'est plus dans le document
        assert 'class="nav-group"' not in html  # l'ancienne barre latérale à 8 entrées a disparu
        assert re.search(r"app\.css\?v=[0-9a-f]{10}", html) and re.search(r"app\.js\?v=[0-9a-f]{10}", html)
    finally:
        httpd.shutdown()
        u.close()
