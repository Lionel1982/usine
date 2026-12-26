"""Judge test (judge_check.py): plumbing and figures, with a fake judge (no card, no model)."""

from __future__ import annotations

import base64
import io
import json
import time

import pytest
from PIL import Image

from usine import judge_check, review


def _png(color, size=(64, 96)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


def test_mutations_change_the_picture_and_recompress_keeps_the_subject():
    src = io.BytesIO()
    im = Image.new("RGB", (80, 120), (200, 30, 30))
    im.paste((250, 200, 0), (0, 0, 80, 40))
    im.save(src, "PNG")
    data = src.getvalue()
    out = {k: Image.open(io.BytesIO(judge_check.mutate(data, k))).convert("RGB") for k in ("hue", "grid", "blank", "recompress")}
    assert out["hue"].getpixel((40, 100)) != (200, 30, 30)  # colours turned
    assert out["blank"].getpixel((5, 5)) == (255, 255, 255)
    # four copies: the yellow top of the subject is found again at the top of each quarter (the original is red at (45, 65))
    assert out["grid"].size == (80, 120) and out["grid"].getpixel((45, 65)) == out["grid"].getpixel((5, 5)) != (200, 30, 30)
    assert out["recompress"].size == (56, 84)
    assert judge_check.mutate(data, None) == data
    with pytest.raises(ValueError):
        judge_check.mutate(data, "nope")


def test_summarize_gives_detection_and_false_refusal_rates():
    rows = [
        {"case": "a", "judge": "expert", "expect": "block", "blocked": True},
        {"case": "b", "judge": "expert", "expect": "block", "blocked": False},
        {"case": "c", "judge": "expert", "expect": "approve", "blocked": False},
        {"case": "d", "judge": "expert", "expect": "approve", "blocked": True},
        {"case": "e", "judge": "expert", "expect": "approve", "blocked": False, "no_opinion": True},
    ]
    s = judge_check.summarize(rows)["expert"]
    assert (s["defects"], s["caught"], s["detection_rate"]) == (2, 1, 0.5)
    assert (s["correct"], s["wrongly_refused"], s["false_refusal_rate"]) == (2, 1, 0.5)
    assert s["no_opinion"] == 1 and s["missed"] == ["b"] and s["wrong_refusals"] == ["d"]


def test_quiet_waits_for_the_factory_to_stop_calling_models(tmp_path):
    log = tmp_path / "logs" / "llm_calls.jsonl"
    log.parent.mkdir()
    log.write_text("{}\n")
    assert judge_check.quiet(tmp_path, None) is False  # a call was just made
    past = time.time() - 600
    import os

    os.utime(log, (past, past))
    assert judge_check.quiet(tmp_path, None) is True

    class Busy:
        def blocked(self):
            return ("comfy", "busy")

    assert judge_check.quiet(tmp_path, Busy()) is False  # the card is held: never start


def test_the_judge_gets_the_photo_first_then_the_production_and_the_figures_follow(tmp_path, monkeypatch):
    home = tmp_path / "home"
    art = home / "artifacts"
    (art / "p").mkdir(parents=True)
    (art / "p" / "photo.png").write_bytes(_png((200, 30, 30)))
    (art / "p" / "good.png").write_bytes(_png((10, 10, 200)))
    (art / "p" / "bad.png").write_bytes(_png((255, 255, 255)))
    seen = []

    def fake_ask_json(ctx, role, prompt, schema, **kw):  # a judge that refuses white pictures
        pics = [base64.b64decode(x) for x in kw["images"]]
        seen.append((role, len(pics), "PHOTO D'ORIGINE" in prompt))
        white = Image.open(io.BytesIO(pics[-1])).convert("RGB").getpixel((3, 3)) == (255, 255, 255)
        return {"summary": "x", "items": [{"kind": "block", "text": "image vide", "argument": "blanc"}] if white else []}

    monkeypatch.setattr(review, "ask_json", fake_ask_json)
    spec = tmp_path / "cases.json"
    spec.write_text(json.dumps({"cases": [
        {"id": "bad", "expect": "block", "request": "Une figurine de cette personne", "photo": "p/photo.png", "image": "p/bad.png"},
        {"id": "good", "expect": "approve", "request": "Une figurine de cette personne", "photo": "p/photo.png", "image": "p/good.png"},
        {"id": "blank", "expect": "block", "request": "Une figurine de cette personne", "photo": "p/photo.png", "image": "p/good.png", "mutation": "blank"},
    ]}), encoding="utf-8")
    monkeypatch.setattr(judge_check, "quiet", lambda *a, **k: True)
    monkeypatch.setattr("usine.host.GpuGate.blocked", lambda self, direct=False: None)
    rep = judge_check.run(home, spec, 1, 5, judges=("expert",))
    s = rep["summary"]["expert"]
    assert (s["defects"], s["caught"], s["correct"], s["wrongly_refused"]) == (2, 2, 1, 0)
    assert all(n == 2 and photo for _role, n, photo in seen)  # photo + production, the owner's photo is mentioned
