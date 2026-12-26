"""24/12 (B02A01 meduse): a fake GIF registered BEFORE the file-type control existed was validated by the judge and delivered.
The signature check now also applies to artifacts that already exist: review, validation, packaging, outcome."""
from __future__ import annotations

import time

import pytest

from usine import outcome, review
from usine.adapters.base import AdapterError, RunContext
from usine.app import build
from usine.builtins import deliver
from usine.config import load
from usine.contracts import Artifact, Task

FAKE = b"GIF content would be generated here. This is a placeholder for the actual GIF file."  # 83 bytes
REAL_GIF = b"GIF89a" + b"\0" * 40


@pytest.fixture
def world(tmp_path):
    u = build(load(tmp_path))
    t = u.engine.create_ticket("Boucle animée")
    u.engine.activate(t.id)
    page = u.artifacts.put_bytes("app/index.html", b"<html></html>", ticket_id=t.id)
    fake = u.artifacts.put_bytes("app/boucle.gif", FAKE, ticket_id=t.id)  # registered long ago: no run-time control ever saw it
    yield u, t, page, fake, tmp_path
    u.close()


def _ctx(u, task, tmp_path, **params):
    task.params = {**(task.params or {}), **params}
    return RunContext(task=task, inputs={}, run_id="r", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)


def test_the_fake_gif_is_83_bytes_like_the_real_incident():
    assert len(FAKE) == 83


def test_a_review_turns_the_wrong_signature_into_a_fact_blocker(world):
    u, t, page, fake, tmp_path = world
    task = Task(ticket_id=t.id, title="Avis", capability="review.expert")
    defects = review._file_defects(_ctx(u, task, tmp_path))
    assert len(defects) == 1 and defects[0]["fact"] is True and defects[0]["kind"] == "block"
    assert "boucle.gif" in defects[0]["text"] and "pas un GIF" in defects[0]["argument"]


def test_the_judge_cannot_accept_it_even_when_the_experts_say_nothing(world):
    u, t, page, fake, tmp_path = world
    verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict", params={"round": 1, "opinions": []})
    u.store.put(verdict)
    result = review.verdict(_ctx(u, verdict, tmp_path))
    assert result.outputs["decision"] != "accepted"
    assert any("boucle.gif" in b["text"] for b in result.outputs["upheld"])


def test_a_real_gif_is_not_a_defect(world):
    u, t, page, fake, tmp_path = world
    u.artifacts.put_bytes("app/boucle.gif", REAL_GIF, ticket_id=t.id)  # newer version replaces the fake
    task = Task(ticket_id=t.id, title="Avis", capability="review.expert")
    assert review._file_defects(_ctx(u, task, tmp_path)) == []


def test_an_accepted_verdict_validates_the_page_but_rejects_the_fake(world):
    u, t, page, fake, tmp_path = world
    verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict")
    u.store.put(verdict)
    u.orchestrator._advance_control_state(verdict, "run1", accepted=True)
    got = {a.name: a for a in u.store.find(Artifact, ticket_id=t.id)}
    assert got["app/index.html"].metadata["control_state"] == "validated"
    assert got["app/boucle.gif"].metadata["control_state"] == "rejected"
    assert "pas un GIF" in got["app/boucle.gif"].metadata["rejected_reason"]
    assert any(e.type == "artifact.invalid" for e in u.store.events(ticket_id=t.id))


def test_a_verdict_that_did_not_accept_rejects_it_too_and_inspects_the_rest(world):
    u, t, page, fake, tmp_path = world
    verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict")
    u.orchestrator._advance_control_state(verdict, "run1", accepted=False)
    got = {a.name: a.metadata["control_state"] for a in u.store.find(Artifact, ticket_id=t.id)}
    assert got == {"app/index.html": "inspected", "app/boucle.gif": "rejected"}


def test_the_packaging_refuses_a_fake_even_when_it_was_marked_validated(world):
    u, t, page, fake, tmp_path = world
    for a in u.store.find(Artifact, ticket_id=t.id):  # the state of the real incident: everything "validated"
        u.store.put(a.model_copy(update={"metadata": {**a.metadata, "control_state": "validated"}}))
    task = Task(ticket_id=t.id, title="Livrer", capability="deliver.package")
    with pytest.raises(AdapterError) as e:
        deliver.package(_ctx(u, task, tmp_path, include=["app"]))
    assert "fichiers invalides" in str(e.value) and "boucle.gif" in str(e.value)


def test_a_clean_delivery_still_packages(world):
    u, t, page, fake, tmp_path = world
    u.artifacts.put_bytes("app/boucle.gif", REAL_GIF, ticket_id=t.id)
    for a in u.store.find(Artifact, ticket_id=t.id):
        u.store.put(a.model_copy(update={"metadata": {**a.metadata, "control_state": "validated"}}))
    task = Task(ticket_id=t.id, title="Livrer", capability="deliver.package")
    ctx = _ctx(u, task, tmp_path, include=["app"])
    ctx.save_bytes = lambda name, data, **kw: u.artifacts.put_bytes(name, data, ticket_id=t.id, **{k: v for k, v in kw.items() if k in ("filename", "kind", "mime")})
    assert deliver.package(ctx).outputs["files"] == 2


def test_a_done_ticket_with_a_rejected_deliverable_is_never_succeeded(world):
    u, t, page, fake, tmp_path = world
    verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict")
    u.orchestrator._advance_control_state(verdict, "run1", accepted=True)
    facts = outcome.deliverable_facts(u.store.find(Artifact, ticket_id=t.id))
    assert facts["invalid"] == 1
    res = outcome.classify("done", deliverables=facts, criteria_evaluable=True, required_total=1, required_satisfied=1,
                           criteria_met=True, review_decision="accepted")
    assert res["outcome"] == "failed" and "fichiers invalides" in res["reason"] and not res["success"]
