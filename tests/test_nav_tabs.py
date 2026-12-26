"""Navigation allégée du tableau de bord Usine.

- la Vue d'ensemble ne calcule que les blocs de l'onglet demandé ;
- les listes « résumé » ne transportent plus tout le contenu de chaque ticket ;
- /api/decisions remplace /api/overview pour l'espace Communication ;
- la Galaxie ne bloque plus la requête sur l'introspection des serveurs MCP ;
- les statiques versionnés sont mis en cache un an, l'index ne charge plus Cytoscape.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine import mcp_registry
from usine.app import build
from usine.config import load
from usine.contracts import Task
from usine.web import Api, make_handler


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield u, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    u.close()


def call(base, path, body=None):
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{path}: {e.code} {e.read().decode()}") from e


def get_with_headers(base, path):
    with urllib.request.urlopen(base + path) as r:
        return r.read(), {k.lower(): v for k, v in r.headers.items()}


def test_overview_vue_limite_le_calcul_a_l_onglet(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        api = Api(u)
        full = api.overview()
        direct = api.overview(vue="direct")
        livraisons = api.overview(vue="livraisons")
        chiffres = api.overview(vue="chiffres")

        # la réponse complète, sans vue, reste un surensemble (compatibilité API)
        assert {"deliveries", "factory_work", "role_bench", "triage", "gpu", "code", "decisions"} <= set(full)

        assert {"triage", "gpu", "gpu_state", "queue", "special", "decisions", "code"} <= set(direct)
        assert "deliveries" not in direct and "factory_work" not in direct and "role_bench" not in direct

        assert {"deliveries", "factory_work", "decisions", "problems", "code"} <= set(livraisons)
        assert "triage" not in livraisons and "gpu" not in livraisons and "queue" not in livraisons
        assert "role_bench" not in livraisons

        assert {"role_bench", "bench", "code", "tickets_by_status"} <= set(chiffres)
        assert "deliveries" not in chiffres and "triage" not in chiffres and "decisions" not in chiffres
    finally:
        u.close()


def test_http_vue_et_resume_sont_transmis_aux_endpoints(srv):
    u, base = srv
    tid = call(base, "/api/requests", {"text": "Faire un rapport depuis un CSV"})["ticket"]["id"]

    full = call(base, "/api/tickets")
    light = call(base, "/api/tickets?resume=1")
    assert light[0]["id"] == full[0]["id"] == tid
    assert {"id", "title", "status", "kind", "priority", "tasks_done", "tasks_total"} <= set(light[0])
    assert "spec" not in light[0] and "goal" not in light[0]
    assert len(json.dumps(light, ensure_ascii=False)) < len(json.dumps(full, ensure_ascii=False))

    req_full = call(base, "/api/requests")
    req_light = call(base, "/api/requests?resume=1")
    assert req_light[0]["id"] == req_full[0]["id"]
    assert req_light[0]["tickets"] and "spec" not in req_light[0]["tickets"][0] and req_light[0]["tickets"][0]["title"]
    assert len(json.dumps(req_light, ensure_ascii=False)) < len(json.dumps(req_full, ensure_ascii=False))

    tree = call(base, "/api/tickets/tree?resume=1")
    assert [n["id"] for n in tree] == [tid]

    # la vue d'ensemble demandée par l'onglet direct ne contient pas les livrables
    direct = call(base, "/api/overview?vue=direct")
    assert "gpu" in direct and "deliveries" not in direct
    livraisons = call(base, "/api/overview?vue=livraisons")
    assert "deliveries" in livraisons and "triage" not in livraisons


def test_decisions_endpoint_leger_remplace_overview_pour_communication(srv):
    u, base = srv
    tid = call(base, "/api/requests", {"text": "Choisir un style"})["ticket"]["id"]
    task = u.store.find(Task, ticket_id=tid)[0]
    d = u.engine.open_decision(tid, "Quel style ?", ["clair", "sombre"], task_id=task.id)

    decisions = call(base, "/api/decisions")
    [got] = decisions
    assert got["id"] == d.id and got["question"] == "Quel style ?"
    assert [o["label"] for o in got["options"]] == ["clair", "sombre"]
    assert got["ticket_id"] == tid and got["ticket_title"] == "Choisir un style"
    assert len(json.dumps(decisions, ensure_ascii=False)) < 2000


def test_galaxy_repond_tout_de_suite_pendant_une_introspection_mcp_lente(srv, monkeypatch):
    u, base = srv
    started = threading.Event()
    release = threading.Event()

    def slow_refresh(*args, **kwargs):
        started.set()
        release.wait(10)
        return {}

    # Un composant est considéré comme périmé : le rafraîchissement part en arrière-plan.
    monkeypatch.setattr(mcp_registry, "refresh_all", slow_refresh)
    monkeypatch.setattr(u.registry, "availability_stale", lambda: ["composant.lent"])
    from types import SimpleNamespace

    monkeypatch.setattr(u.registry, "availability", lambda cid, *a, **k: SimpleNamespace(ok=False, detail="vérification en cours"))

    try:
        t0 = time.perf_counter()
        g = Api(u).galaxy()
        elapsed = time.perf_counter() - t0
        assert g["refreshing_mcp"] is True
        assert started.wait(2), "le rafraîchissement en arrière-plan aurait dû démarrer"
        # L'ancien code appelait refresh_all ici même : la réponse serait restée bloquée 10 s.
        assert elapsed < 1.5, f"la réponse Galaxie a attendu {elapsed:.1f} s"
    finally:
        release.set()

    # Une fois le travail de fond terminé, le drapeau retombe et le prochain appel est complet.
    deadline = time.time() + 5
    while time.time() < deadline and Api(u).galaxy().get("refreshing_mcp"):
        time.sleep(0.05)
    assert Api(u).galaxy()["refreshing_mcp"] is False


def test_statiques_versionnes_immuables_et_cytoscape_differe(srv):
    _, base = srv
    body, headers = get_with_headers(base, "/")
    text = body.decode("utf-8")
    assert "app.js?v=" in text
    assert "cytoscape.min.js" not in text, "Cytoscape ne doit plus être chargé avec chaque page"
    assert "immutable" not in headers["cache-control"]

    _, versioned = get_with_headers(base, "/static/app.js?v=20261221-nav")
    assert "immutable" in versioned["cache-control"] and "max-age=31536000" in versioned["cache-control"]
    _, plain = get_with_headers(base, "/static/app.js")
    assert plain["cache-control"] == "no-cache"
    _, wildcard = get_with_headers(base, "/static/vendor/cytoscape.min.js?v=20261221-nav")
    assert "immutable" in wildcard["cache-control"]


def test_index_a_le_menu_regroupe_et_plus_git_ni_galaxie_en_entree(srv):
    _, base = srv
    text = get_with_headers(base, "/")[0].decode("utf-8")
    for marker in ('class="topbar"', 'class="topnav"', 'data-space="cockpit"', 'data-space="productions"', 'data-space="fabrique"', 'data-space="systeme"', 'id="activity-drawer"', 'id="cmd-input"'):
        assert marker in text
    assert 'href="#/git"' not in text and 'href="#/components"' not in text
    assert "data-space=" in text and text.count("data-space=") == 4  # quatre espaces seulement
    assert 'class="nav-group"' not in text  # l'ancienne barre latérale a disparu
