"""24/12 (FIG01 v2): a figurine with THREE shoes went out because the experts saw a reduced sheet and nobody counted. What is
tested here: limbs are counted on close-ups, one picture at a time; more than a biped's limbs on two pictures is a block; one
doubtful picture is not; a figure always gets an anatomy expert; a model that is not a figure does not."""

from __future__ import annotations

from types import SimpleNamespace

from PIL import Image

from usine import review
from usine.app import build
from usine.config import load


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.setenv("USINE_RESOURCES__GPU_VRAM_MB", "0")
    return build(load())


def _ctx(u, ticket_id):
    return SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=ticket_id, id="tsk_x"), log=lambda *_: None, params={})


def _counts(low):
    """low: shoes counted on each of the 5 lower-body pictures (legs follow the shoes)."""
    rows = [{"view": f"low {i + 1}", "row": "low", "shoes": n, "legs": n} for i, n in enumerate(low)]
    rows += [{"view": f"mid {i + 1}", "row": "mid", "arms": 2, "hands": 2} for i in range(4)]
    rows += [{"view": f"head {i + 1}", "row": "head", "heads": 1} for i in range(3)]
    return rows


def _defects(u, monkeypatch, tmp_path, low):
    sheet = tmp_path / "sheet.png"
    Image.new("RGB", (1800, 1080), "white").save(sheet)
    monkeypatch.setattr(review, "_closeups", lambda ctx, a: sheet)
    monkeypatch.setattr(review, "_limb_counts", lambda ctx, p: _counts(low))
    return review._limb_defects(_ctx(u, "tkt_x"), None, "fig.glb")


def test_three_shoes_on_two_close_ups_is_a_block_that_says_what_was_counted(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        out = _defects(u, monkeypatch, tmp_path, [2, 3, 3, 2, 3])
        shoes = [d for d in out if "shoes" in d["text"]]
        assert shoes and shoes[0]["kind"] == "block" and shoes[0]["fact"] is True
        assert "low 2: 3" in shoes[0]["argument"] and "low 5: 3" in shoes[0]["argument"]
        assert "never deliver" in shoes[0]["argument"]
    finally:
        u.close()


def test_one_doubtful_picture_or_a_normal_biped_is_not_a_block(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        assert _defects(u, monkeypatch, tmp_path, [2, 3, 2, 2, 2]) == []
        assert _defects(u, monkeypatch, tmp_path, [2, 2, 2, 2, 2]) == []
        assert _defects(u, monkeypatch, tmp_path, [1, 2, 2, 1, 2]) == []  # a foot hidden behind the other one is not an extra one
    finally:
        u.close()


def test_the_counting_asks_one_picture_at_a_time(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        sheet = tmp_path / "sheet.png"
        Image.new("RGB", (1800, 1080), "white").save(sheet)
        asked = []

        def fake(ctx, role, prompt, schema, images=None, **kw):
            asked.append((prompt, len(images or []), sorted(schema["properties"])))
            return {k: 2 if k != "heads" else 1 for k in schema["properties"]}

        monkeypatch.setattr(review, "ask_json", fake)
        review._LIMB_CACHE.clear()
        counts = review._limb_counts(_ctx(u, "tkt_x"), sheet)
        assert len(asked) == 12 and all(n == 1 for _, n, _ in asked)
        assert len(counts) == 12 and counts[0]["view"] == "low 1" and counts[-1]["view"] == "head 3"
        assert asked[0][2] == ["legs", "shoes"] and asked[5][2] == ["arms", "hands"] and asked[9][2] == ["heads"]
    finally:
        u.close()


def test_a_figure_gets_an_anatomy_expert_a_plain_object_does_not(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        fig = u.engine.create_ticket("Crée une figurine 3D d'une jeune femme en robe, corps entier")
        u.artifacts.put_bytes("modele.glb", b"glTF", ticket_id=fig.id)
        out = review._with_anatomy(_ctx(u, fig.id), [{"name": "Expert graphiste", "focus": "look"}])
        assert [e["name"] for e in out][-1] == "Expert anatomie" and len(out) == 2
        assert review._with_anatomy(_ctx(u, fig.id), out) == out  # not added twice
        full = [{"name": f"E{i}", "focus": "x"} for i in range(review.MAX_EXPERTS)]
        assert len(review._with_anatomy(_ctx(u, fig.id), full)) == review.MAX_EXPERTS
        obj = u.engine.create_ticket("Crée un vase 3D en céramique")
        u.artifacts.put_bytes("vase.glb", b"glTF", ticket_id=obj.id)
        assert review._with_anatomy(_ctx(u, obj.id), [{"name": "Expert graphiste", "focus": "look"}]) == [{"name": "Expert graphiste", "focus": "look"}]
    finally:
        u.close()


def test_a_face_request_for_an_adventuress_is_a_figure():
    """24/12 (CHARACTER-TICKET, visage) : la demande ne disait ni personnage ni figurine, donc ni gros plans, ni expert anatomie."""
    from usine import modeler

    goal = ("cree un visage expressif pour la jeune aventuri\u00e8re fantasy originale (adulte fictive d'environ 20 ans). "
            "Le visage doit \u00eatre sculpt\u00e9 pour une figurine de collection")
    assert modeler.HUMANOID.search(goal)
    assert modeler.HUMANOID.search("une h\u00e9ro\u00efne de manga") and modeler.HUMANOID.search("an adventurer in armour")
    assert not modeler.HUMANOID.search("un phare sur une falaise")
