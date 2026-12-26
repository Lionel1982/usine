"""Interface « studio » : cohérence statique des modules shell / ux / studios.

Pas de serveur ni de navigateur : on vérifie que l'index charge les bons fichiers
dans le bon ordre, que chaque entrée de navigation pointe vers un espace enregistré
et que la version de l'interface est annoncée.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent / "src" / "usine"
STATIC = ROOT / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_index_charge_les_modules_dans_l_ordre():
    html = _read("index.html")
    order = [html.index(s) for s in ("/static/i18n.js", "/static/shell.js", "/static/ux.js", "/static/studios.js", "/static/app.js")]
    assert order == sorted(order)
    assert "/static/ds.css" in html


def test_navigation_principale_est_celle_du_cahier_des_charges():
    shell = _read("shell.js")
    primary = re.search(r"primary:\s*\[(.*?)\n    \],", shell, re.S).group(1)
    secondary = re.search(r"secondary:\s*\[(.*?)\n    \],", shell, re.S).group(1)
    assert re.findall(r'id: "(\w+)"', primary) == ["accueil", "missions", "projets", "agents", "dev", "creation", "regnes"]
    assert re.findall(r'id: "(\w+)"', secondary) == ["galaxy", "ressources", "models", "mcp", "events", "settings"]


def test_chaque_espace_de_la_navigation_est_enregistre():
    shell, app = _read("shell.js"), _read("app.js")
    registered = set(re.findall(r"^\s{2,}(\w+):\s*(?:async\b|\(|function)", app, re.M))
    registered |= set(re.findall(r"^\s{2,}(\w+),\s*$", app, re.M))
    registered |= set(re.findall(r"^\s*(\w+)\s*:\s*(?:async|studio\w+|agentsLive|accueil|regnes|ressources|parametres|missions)", _read("studios.js") + _read("ux.js"), re.M))
    registered |= set(re.findall(r"spaces\.(\w+)\s*=", app)) | set(re.findall(r"(?:UsineStudio\.spaces|spaces)\.(\w+)\s*=", _read("studios.js") + _read("ux.js")))
    used = {s for lst in re.findall(r"spaces:\s*\[([^\]]*)\]", shell) for s in re.findall(r'"(\w+)"', lst)}
    missing = sorted(s for s in used if s not in registered and not re.search(rf"\b{s}\b", app))
    assert not missing, missing


def test_routes_studio_sont_branchees():
    app = _read("app.js")
    assert "window.UsineStudio" in app
    for route in ("studioDev", "studioCreation", "agentsLive", "accueil", "regnes"):
        assert route in app, route


def test_fichier_de_version_present_et_bien_forme():
    f = ROOT / "versions" / "20261225-1920-refonte-interface-studio.md"
    text = f.read_text(encoding="utf-8")
    assert text.startswith("# ")
    assert "Date:" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
@pytest.mark.parametrize("name", ["shell.js", "ux.js", "studios.js", "usage.js", "app.js", "i18n.js"])
def test_syntaxe_javascript(name):
    r = subprocess.run(["node", "--check", str(STATIC / name)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_actions_rapides_de_l_accueil_utilisent_des_actions_serveur_existantes():
    ux, web = _read("ux.js"), (ROOT / "web.py").read_text(encoding="utf-8")
    for needle in ('action: "resume"', 'action: "resume_now"', 'action: "cancel"', "/api/subjects/", "/api/tickets/"):
        assert needle in ux, needle
    for action in ('a == "resume_now"', 'a == "cancel"', 'a == "resume"'):
        assert action in web, action


def test_actions_rapides_des_tickets_de_code_bloques():
    ux, web = _read("ux.js"), (ROOT / "web.py").read_text(encoding="utf-8")
    assert 'action: "relancer"' in ux and 'action: "priorite"' in ux
    assert 'a == "relancer"' in web and 'a == "priorite"' in web


def test_usage_reste_local_et_l_ecran_est_branche():
    usage, app = _read("usage.js"), _read("app.js")
    assert "localStorage" in usage
    for forbidden in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource"):
        assert forbidden not in usage, forbidden  # aucune donnée d'usage ne quitte le navigateur
    assert '"/usage": "usage"' in app and "usage: usage" not in app


def test_changer_d_onglet_ne_change_pas_de_rubrique_du_menu():
    shell, app = _read("shell.js"), _read("app.js")
    assert "nav.tabs a" in shell and "pin" in shell
    tabs = re.search(r"const PRODUCTION_TABS = \[(.*?)\];", app, re.S).group(1)
    assert "#/projects" not in tabs  # « Projets » est une entrée du menu, plus un onglet de Missions
    assert 'productionTabs("projets")' not in app


def test_menu_ouvre_toujours_la_liste_et_les_fiches_ont_un_retour():
    shell, app = _read("shell.js"), _read("app.js")
    assert "usine.last." not in shell.split("document.addEventListener(\"click\", (e) => {\n    const a = e.target.closest(\"a[data-nav]\");")[1].split("return;")[0]
    assert 'class="back-link" href="#/missions"' in app
