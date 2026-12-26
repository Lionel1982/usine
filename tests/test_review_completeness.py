
"""24/12 (FIG01 v3b): the 3D model lost its head and its feet and nobody saw it: the limb check only looks for EXCESS. What is
tested here: on the whole views, one picture at a time, a missing head on two views, or no foot at all on three, is a block; one
doubtful picture is not; the counting asks one picture at a time with the right question."""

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


def _ctx(u, ticket_id="tkt_x"):
    return SimpleNamespace(artifacts=u.artifacts, task=SimpleNamespace(ticket_id=ticket_id, id="tsk_x"), log=lambda *_: None, params={})


def _views(head, feet):
    return [{"view": f"view {i + 1}", "head": head[i], "feet": feet[i]} for i in range(4)]


def _defects(u, monkeypatch, tmp_path, head, feet):
    sheet = tmp_path / "whole.png"
    Image.new("RGB", (1536, 576), "white").save(sheet)
    monkeypatch.setattr(review, "_render", lambda ctx, a: sheet)
    monkeypatch.setattr(review, "_whole_view_counts", lambda ctx, p: _views(head, feet))
    return review._completeness_defects(_ctx(u), None, "fig.glb")


def test_a_missing_head_on_two_whole_views_is_a_block(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        out = _defects(u, monkeypatch, tmp_path, [0, 0, 1, 1], [2, 2, 2, 2])
        heads = [d for d in out if "head" in d["text"]]
        assert heads and heads[0]["kind"] == "block" and heads[0]["fact"] is True
        assert "view 1" in heads[0]["argument"] and "view 2" in heads[0]["argument"]
        assert not [d for d in out if "feet" in d["text"]]
    finally:
        u.close()


def test_no_foot_at_all_on_three_whole_views_is_a_block(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        out = _defects(u, monkeypatch, tmp_path, [1, 1, 1, 1], [0, 0, 0, 0])  # FIG01 v3b: legs cut at the calves
        feet = [d for d in out if "foot" in d["text"]]
        assert feet and feet[0]["kind"] == "block" and feet[0]["fact"] is True
        assert "view 1" in feet[0]["argument"]
        assert not [d for d in out if "head" in d["text"]]
    finally:
        u.close()


def test_one_doubtful_view_or_a_correct_figure_is_not_a_block(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        assert _defects(u, monkeypatch, tmp_path, [0, 1, 1, 1], [2, 2, 2, 2]) == []
        assert _defects(u, monkeypatch, tmp_path, [1, 1, 1, 1], [2, 2, 2, 2]) == []
        # measured on correct figures: one foot visible on each profile, a long dress hiding the feet on one view
        assert _defects(u, monkeypatch, tmp_path, [1, 1, 1, 1], [2, 1, 2, 1]) == []
        assert _defects(u, monkeypatch, tmp_path, [1, 1, 1, 1], [2, 2, 0, 1]) == []
        assert _defects(u, monkeypatch, tmp_path, [1, 1, 1, 1], [0, 0, 2, 2]) == []
    finally:
        u.close()


def test_the_whole_views_are_asked_one_picture_at_a_time(tmp_path, monkeypatch):
    u = _app(tmp_path, monkeypatch)
    try:
        sheet = tmp_path / "whole.png"
        Image.new("RGB", (1536, 576), "white").save(sheet)
        asked = []

        def fake(ctx, role, prompt, schema, images=None, **kw):
            asked.append((prompt, len(images or []), sorted(schema["properties"])))
            return {"head": 1, "feet": 2}

        monkeypatch.setattr(review, "ask_json", fake)
        review._COMPLETENESS_CACHE.clear()
        counts = review._whole_view_counts(_ctx(u), sheet)
        assert len(asked) == 4 and all(n == 1 for _, n, _ in asked)
        assert len(counts) == 4 and counts[0]["view"] == "view 1" and counts[-1]["view"] == "view 4"
        assert all(props == ["feet", "head"] for _, _, props in asked)
        assert "head" in asked[0][0].lower() and "feet" in asked[0][0].lower()
    finally:
        u.close()