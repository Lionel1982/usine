
"""24/12 : un livrable nommé dans la demande (esquisses.png, concept_art.png, figurine.glb, README.md...) et absent des fichiers
livrés doit compter comme un échec, même si les experts l'ont oublié."""

from __future__ import annotations

from types import SimpleNamespace

from usine import review
from usine.app import build
from usine.config import load


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "0")
    return build(load())


def _ctx(u, ticket_id):
    return SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=ticket_id, id="tsk_x"), log=lambda *_: None, params={})


GOAL = ("FIG01 v3b — BABE ANIME. Livrer : esquisses.png (planche de croquis), concept_art.png, "
        "figurine.glb (ou autre modèle 3D imprimable), README.md.")


def test_a_named_deliverable_absent_is_a_block(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket(GOAL)
        u.artifacts.put_bytes("result/esquisses.png", b"png", ticket_id=t.id)
        u.artifacts.put_bytes("result/concept_art.png", b"png", ticket_id=t.id)
        out = review._named_deliverables_defects(_ctx(u, t.id))
        texts = [d["text"] for d in out]
        assert len(out) == 2 and all(d["kind"] == "block" and d["fact"] is True for d in out)
        assert any("figurine.glb" in x for x in texts) and any("README.md" in x for x in texts)
    finally:
        u.close()


def test_the_alternative_name_and_all_present_files_are_not_blocked(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket(GOAL)
        u.artifacts.put_bytes("result/esquisses.png", b"png", ticket_id=t.id)
        u.artifacts.put_bytes("result/concept_art.png", b"png", ticket_id=t.id)
        u.artifacts.put_bytes("result/modele.glb", b"glTF", ticket_id=t.id)  # « figurine.glb (ou autre modèle 3D imprimable) »
        u.artifacts.put_bytes("result/README.md", b"# ok", ticket_id=t.id)
        assert review._named_deliverables_defects(_ctx(u, t.id)) == []
    finally:
        u.close()


def test_a_request_without_named_files_is_not_blocked(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        t = u.engine.create_ticket("Crée un vase 3D en céramique")
        assert review._named_deliverables_defects(_ctx(u, t.id)) == []
    finally:
        u.close()