"""Artifact life cycle: transitions, verdict scope, file modified after validation."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from usine import lifecycle as LC
from usine.contracts import Artifact
from usine.orchestrator import Orchestrator


def test_inspection_is_not_validation():
    md = LC.transition({}, LC.INSPECTED, sha256="a" * 8)
    assert LC.state_of(md) == LC.INSPECTED != LC.VALIDATED


def test_illegal_transition_refused():
    with pytest.raises(LC.TransitionError):
        LC.transition({"control_state": "rejected"}, LC.VALIDATED, sha256="x")
    with pytest.raises(LC.TransitionError):
        LC.transition({}, LC.DELIVERED, sha256="x")  # produced -> delivered


def test_verdict_needs_a_file_hash():
    with pytest.raises(LC.TransitionError):
        LC.transition({}, LC.VALIDATED)


def test_every_transition_is_recorded():
    md = LC.transition({}, LC.INSPECTED, sha256="h1", by="t1", run="r1")
    md = LC.transition(md, LC.VALIDATED, sha256="h1", by="t2", run="r2")
    assert [(h["from"], h["to"]) for h in md["lifecycle"]] == [("produced", "inspected"), ("inspected", "validated")]
    assert md["control_sha256"] == "h1"


def test_legacy_uninspected_is_produced():
    assert LC.state_of({"control_state": "uninspected"}) == LC.PRODUCED
    assert LC.state_of({}) == LC.PRODUCED


def test_modified_file_is_no_longer_validated():
    md = LC.transition({}, LC.VALIDATED, sha256="old")
    assert LC.effective_state(md, "old", "old") == LC.VALIDATED
    assert LC.effective_state(md, "old", "new") == LC.PRODUCED


def _art(i, name, version, state="uninspected", tid="t"):
    return Artifact(id=i, name=name, version=version, ticket_id=tid, sha256="s" + i, metadata={"control_state": state})


def test_scope_is_latest_version_and_reviewed_only():
    arts = [_art("a1", "x.png", 1), _art("a2", "x.png", 2), _art("b1", "y.png", 1)]
    assert {a.id for a in LC.scope_of_verdict(arts)} == {"a2", "b1"}
    assert {a.id for a in LC.scope_of_verdict(arts, ["y.png"])} == {"b1"}


class _Store:
    def __init__(self, arts):
        self.arts, self.puts = arts, []

    def find(self, cls, **kw):
        return self.arts

    def put(self, a):
        self.puts.append(a)


def _orch(arts, monkeypatch):
    monkeypatch.setattr("usine.filetype.invalid_artifact_reason", lambda *_: None)
    store = _Store(arts)
    bus = SimpleNamespace(emit=lambda *a, **k: None)
    arti = SimpleNamespace(path=lambda a: __import__("pathlib").Path("/nonexistent"))
    return SimpleNamespace(engine=SimpleNamespace(store=store, bus=bus), artifacts=arti), store


def test_verdict_does_not_contaminate_other_artifacts(monkeypatch):
    arts = [_art("a1", "front.png", 1), _art("b1", "back.png", 1), _art("a0", "front.png", 0 + 1)]
    arts = [_art("a1", "front.png", 1), _art("b1", "back.png", 1)]
    o, store = _orch(arts, monkeypatch)
    task = SimpleNamespace(id="tsk", ticket_id="t")
    Orchestrator._advance_control_state(o, task, "run1", True, reviewed=["front.png"])
    assert [a.id for a in store.puts] == ["a1"]
    assert LC.state_of(store.puts[0].metadata) == LC.VALIDATED


def test_old_versions_are_never_rejudged(monkeypatch):
    arts = [_art("a1", "x.png", 1), _art("a2", "x.png", 2)]
    o, store = _orch(arts, monkeypatch)
    Orchestrator._advance_control_state(o, SimpleNamespace(id="tsk", ticket_id="t"), "run1", True)
    assert [a.id for a in store.puts] == ["a2"]


def test_refusing_verdict_inspects_but_never_validates(monkeypatch):
    o, store = _orch([_art("a1", "x.png", 1)], monkeypatch)
    Orchestrator._advance_control_state(o, SimpleNamespace(id="tsk", ticket_id="t"), "run1", False)
    assert LC.state_of(store.puts[0].metadata) == LC.INSPECTED


def test_file_modified_since_verdict_is_revoked_then_revalidated(monkeypatch):
    md = LC.transition({}, LC.VALIDATED, sha256="s-old")
    a = Artifact(id="a1", name="x.png", version=1, ticket_id="t", sha256="s-new", metadata=md)
    o, store = _orch([a], monkeypatch)
    Orchestrator._advance_control_state(o, SimpleNamespace(id="tsk", ticket_id="t"), "run2", False)
    # file hash (s-new) != bound hash (s-old): the old validation is void, the file is only inspected now
    assert LC.state_of(store.puts[0].metadata) == LC.INSPECTED
