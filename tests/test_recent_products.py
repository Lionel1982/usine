"""Récap « Derniers produits » : médias + livrables globaux, dédoublonnés, filtrables par projet."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

from usine.app import build
from usine.config import load
from usine.contracts import Project, Ticket
from usine.web import Api, make_handler


def _prepare(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    u.store.put(Project(id="alpha", name="Alpha"))
    u.store.put(Project(id="beta", name="Beta"))
    ta = u.engine.create_ticket("Affiche Alpha")
    tb = u.engine.create_ticket("Vidéo Beta")
    for t, pid in ((ta, "alpha"), (tb, "beta")):
        row = u.store.require(Ticket, t.id).model_copy(update={"project_id": pid})
        u.store.put(row)
    return u, ta.id, tb.id


def test_recap_garde_les_medias_et_livrables_globaux_sans_doublons(tmp_path, monkeypatch):
    u, ta, tb = _prepare(tmp_path, monkeypatch)
    try:
        # Deux versions de la même image : une seule ligne, la plus récente.
        u.artifacts.put_bytes("result/image_1.png", b"old", ticket_id=ta, kind="image", mime="image/png")
        v2 = u.artifacts.put_bytes("result/image_1.png", b"new", ticket_id=ta, kind="image", mime="image/png")
        # Même basename ailleurs dans le même ticket (copie app/ vs preuves/) : un seul élément.
        u.artifacts.put_bytes("app/preuves/01-titre.png", b"png", ticket_id=ta, kind="image", mime="image/png")
        u.artifacts.put_bytes("preuves/01-titre.png", b"png", ticket_id=ta, kind="image", mime="image/png")
        u.artifacts.put_bytes("result/model.glb", b"glTF", ticket_id=ta)
        u.artifacts.put_bytes("result/video.mp4", b"mp4", ticket_id=ta, kind="file", mime="video/mp4")
        u.artifacts.put_bytes("delivery.zip", b"zip", ticket_id=ta, kind="file", mime="application/zip")
        u.artifacts.put_bytes("project.zip", b"zip", ticket_id=ta, kind="file", mime="application/zip")
        u.artifacts.put_bytes("result/video.mp4", b"mp4", ticket_id=tb, kind="file", mime="video/mp4")
        # Bruit qui ne doit pas apparaître dans le récap.
        u.artifacts.put_bytes("inputs/photo.png", b"png", ticket_id=ta, kind="image", mime="image/png")
        u.artifacts.put_bytes("result/report.json", b"{}", ticket_id=ta, kind="json", mime="application/json")
        u.artifacts.put_bytes("result/code.py", b"print(1)", ticket_id=ta, kind="text", mime="text/x-python")

        d = Api(u).recent_products(limit=48)
        media = d["media"]
        names = [m["name"] for m in media]
        assert names.count("result/image_1.png") == 1
        assert next(m for m in media if m["name"] == "result/image_1.png")["id"] == v2.id
        assert sum(m["name"].endswith("01-titre.png") for m in media) == 1
        assert next(m for m in media if m["name"].endswith("01-titre.png"))["type"] == "image"
        assert not any(m["name"].startswith("inputs/") or m["name"].endswith((".json", ".py")) for m in media)
        assert next(m for m in media if m["name"] == "result/model.glb")["type"] == "glb"
        assert next(m for m in media if m["name"] == "result/video.mp4")["type"] == "video"
        assert {x["name"] for x in d["deliverables"]} >= {"delivery.zip", "project.zip"}
        assert all(x["category"] == "deliverable" and x["url"].startswith("/artifacts/") for x in d["deliverables"])
        # Chaque élément porte son projet : de quoi filtrer ou masquer plus tard projet par projet.
        assert {x["project_id"] for x in media + d["deliverables"]} == {"alpha", "beta"}
        assert {p["id"] for p in d["projects"]} == {"alpha", "beta"}
        assert d["projects"] == sorted(d["projects"], key=lambda x: (-x["count"], x["name"].lower()))

        alpha = Api(u).recent_products(limit=48, project="alpha")
        assert alpha["media"] and all(m["project_id"] == "alpha" for m in alpha["media"])
        assert alpha["deliverables"] and all(x["project_id"] == "alpha" for x in alpha["deliverables"])
        assert alpha["counts"]["media_total"] == 4  # image_1, 01-titre, model.glb, video.mp4
        beta = Api(u).recent_products(limit=48, project="beta")
        assert [m["name"] for m in beta["media"]] == ["result/video.mp4"]
        assert beta["deliverables"] == []

        # La route HTTP et son filtre par projet fonctionnent.
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            with urllib.request.urlopen(base + "/api/recent-products?project=alpha&limit=2", timeout=10) as r:
                payload = json.loads(r.read())
            assert payload["project"] == "alpha"
            assert len(payload["media"]) == 2 and len(payload["deliverables"]) == 2
            assert payload["counts"]["media_total"] == 4
            assert payload["generated_at"].endswith("Z")
        finally:
            httpd.shutdown()
    finally:
        u.close()
