"""25/12 (GLB 108): a 3D step planned earlier chooses its workflow again when it runs."""

import time

import pytest

from usine import modeler
from usine.adapters.base import RunContext
from usine.builtins import studio_media as M
from usine.contracts import Task


def _w(name):
    return {"name": name, "title": name, "fields": [{"node": "LoadImage", "key": "1.image"}], "profile": {"gives": "3d", "available": True, "traits": []}}


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def _ctx(u, tmp_path, ticket, params):
    t = Task(ticket_id=ticket.id, title="3D", capability="media.workflow", params=params)
    return RunContext(task=t, inputs={}, run_id="run_x", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)


def _setup(u, monkeypatch, goal):
    ticket = u.engine.create_ticket("FIG20", goal=goal)
    monkeypatch.setattr(M, "list_workflows", lambda: [_w("3d_old"), _w("3d_new")])
    seen = {}

    def best(wfs, text, has_image, rows=None, exclude=None):
        seen["exclude"] = exclude
        return {"workflow": _w("3d_new"), "score": 1.0, "why": "textured"}

    monkeypatch.setattr(modeler, "best", best)
    monkeypatch.setattr(modeler, "history", lambda rows: [{"workflow": "3d_new"}, {"workflow": "3d_old"}])
    return ticket, seen


def test_a_step_planned_earlier_takes_the_workflow_ranked_first_now(u, tmp_path, monkeypatch):
    ticket, seen = _setup(u, monkeypatch, "Une figurine de personnage")
    assert M.choose_again(_ctx(u, tmp_path, ticket, {"workflow": "3d_old"}), "3d_old") == ("3d_new", "1.image")


def test_a_named_a_locked_or_a_deliberate_retry_step_keeps_its_workflow(u, tmp_path, monkeypatch):
    ticket, _ = _setup(u, monkeypatch, "Une figurine de personnage")
    assert M.choose_again(_ctx(u, tmp_path, ticket, {"workflow": "3d_old", "workflow_locked": True}), "3d_old")[1] is None
    assert M.choose_again(_ctx(u, tmp_path, ticket, {"workflow": "3d_old", "feedback": "x"}), "3d_old")[1] is None
    named, _ = _setup(u, monkeypatch, "Fais-le avec le workflow 3d_old sur cette image")
    assert M.choose_again(_ctx(u, tmp_path, named, {"workflow": "3d_old"}), "3d_old")[1] is None


def test_workflows_already_tried_in_the_ticket_are_excluded(u, tmp_path, monkeypatch):
    ticket, seen = _setup(u, monkeypatch, "Une figurine de personnage")
    u.store.put(Task(ticket_id=ticket.id, title="avant", capability="media.workflow", params={"workflow": "3d_other"}))
    M.choose_again(_ctx(u, tmp_path, ticket, {"workflow": "3d_old"}), "3d_old")
    assert seen["exclude"] == {"3d_other"}


def test_a_workflow_never_judged_or_needing_several_pictures_is_not_taken(u, tmp_path, monkeypatch):
    ticket, _ = _setup(u, monkeypatch, "Une figurine de personnage")
    multi = _w("3d_multi")
    multi["fields"] = [{"node": "LoadImage", "key": "1.image"}, {"node": "LoadImage", "key": "2.image"}]
    monkeypatch.setattr(M, "list_workflows", lambda: [_w("3d_old"), _w("3d_fresh"), multi])
    monkeypatch.setattr(modeler, "history", lambda rows: [{"workflow": "3d_old"}, {"workflow": "3d_multi"}])
    seen = {}
    monkeypatch.setattr(modeler, "best", lambda wfs, *a, **k: seen.setdefault("names", sorted(w["name"] for w in wfs)) and {"workflow": wfs[0], "score": 1, "why": ""})
    M.choose_again(_ctx(u, tmp_path, ticket, {"workflow": "3d_old"}), "3d_old")
    assert seen["names"] == ["3d_old"]


def _img(path, boxes):
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (512, 512), "white")
    d = ImageDraw.Draw(im)
    for b in boxes:
        d.rectangle(b, fill="black")
    im.save(path)
    return str(path)


def _multi_ctx(u, tmp_path, ticket, image):
    ctx = _ctx(u, tmp_path, ticket, {"workflow": "3d_pixal3d_multi_views"})
    ctx.inputs = {"image": image}
    return ctx


def test_a_multi_view_step_fed_one_single_picture_is_decided_again(u, tmp_path, monkeypatch):
    """26/12 (FIG22, GLB 135): one front picture cut in 4 quarters gave a model cut in two."""
    ticket, _ = _setup(u, monkeypatch, "Une figurine de personnage")
    monkeypatch.setattr(M, "list_workflows", lambda: [_w("3d_pixal3d_multi_views"), _w("3d_new")])
    figure = _img(tmp_path / "one.png", [(200, 40, 320, 470)])  # one figure crossing the middle lines
    assert M.choose_again(_multi_ctx(u, tmp_path, ticket, figure), "3d_pixal3d_multi_views") == ("3d_new", "1.image")


def test_a_multi_view_step_fed_a_clean_2x2_sheet_keeps_its_workflow(u, tmp_path, monkeypatch):
    ticket, _ = _setup(u, monkeypatch, "Une figurine de personnage")
    monkeypatch.setattr(M, "list_workflows", lambda: [_w("3d_pixal3d_multi_views"), _w("3d_new")])
    sheet = _img(tmp_path / "sheet.png", [(90, 40, 170, 220), (340, 40, 420, 220), (90, 300, 170, 480), (340, 300, 420, 480)])
    assert M.choose_again(_multi_ctx(u, tmp_path, ticket, sheet), "3d_pixal3d_multi_views")[1] is None
