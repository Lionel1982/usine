"""Small checks for three changes reviewed from DeepSeek's work (23/12/2026)."""

import re

import pytest

from usine import lines as L
from usine.builtins import decompose as dec
from usine.engine import Engine
from usine.store import Store


@pytest.fixture
def eng(tmp_path):
    return Engine(Store(tmp_path / "usine.db"))


def test_children_inherit_the_attachments_of_the_parent_request(eng):
    req = eng.create_request("Create 2 series from this photo", attachments=["photo.png"])
    parent = eng.intake(req.id, title="Series")
    ids = eng.create_children(
        parent.id,
        [
            {"key": "a", "title": "A", "request": "Create the A series."},
            {"key": "b", "title": "B", "request": "Create the B series."},
        ],
    )
    from usine.contracts import Request, Ticket

    for tid in ids:
        child = eng.store.require(Ticket, tid)
        assert eng.store.get(Request, child.request_id).attachments == ["photo.png"]


def test_children_without_parent_attachments_have_none(eng):
    req = eng.create_request("Create 2 series")
    parent = eng.intake(req.id, title="Series")
    ids = eng.create_children(
        parent.id,
        [{"key": "a", "title": "A", "request": "Create the A series."}, {"key": "b", "title": "B", "request": "Create the B series."}],
    )
    from usine.contracts import Request, Ticket

    child = eng.store.require(Ticket, ids[0])
    assert eng.store.get(Request, child.request_id).attachments == []


def test_decompose_request_tries_three_retries_by_default():
    request = "Create expansions: Elves, Dwarves."

    def child(key, text):
        return {"key": key, "title": key, "request": text}

    bad = {"rationale": "r", "children": [child("elves", "Create the Elves series")]}
    good = {"rationale": "r", "children": [child("elves", "Create the Elves series"), child("dwarves", "Create the Dwarves series")]}
    answers = [bad, bad, bad, good]
    calls = []

    def ask(prompt, schema=None, **kw):
        calls.append(1)
        return answers.pop(0)

    out = dec.decompose_request(request, ask=ask)
    assert len(calls) == 4 and len(out["children"]) == 2


@pytest.mark.parametrize("text", ["on voit tout le corps", "le personnage debout", "a standing man"])
def test_full_body_wording_is_recognised(text):
    assert re.search(L.FULL_BODY, text)
