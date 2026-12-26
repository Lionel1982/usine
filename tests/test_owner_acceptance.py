"""The elf adventurer (ComfyUI_00114.glb, 26/12): judged "evolution" (one more round) but the owner considers it done. The owner's
acceptance is a recorded decision: files accepted bound to their sha, reserves kept, a success that says it carries reserves."""
from __future__ import annotations

import pytest

from usine import lifecycle as LC
from usine import outcome, owner_acceptance
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus
from usine.engine import GraphError

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _case(u):
    t = u.engine.create_ticket("Aventuriere elfe")
    u.engine.activate(t.id)
    a = u.artifacts.put_bytes("result/image_1.png", PNG, ticket_id=t.id, metadata={"control_state": "inspected"})
    verdict = Task(ticket_id=t.id, title="Verdict", capability="review.verdict", status=TaskStatus.SUCCEEDED,
                   outputs={"decision": "evolution", "round": 1, "upheld": [{"text": "pieds trop petits"}]})
    package = Task(ticket_id=t.id, title="Rassembler", capability="deliver.package", status=TaskStatus.FAILED,
                   status_reason="delivery blocked: relevant artifacts lack an accepted quality control", params={"include": ["result"]})
    panel = Task(ticket_id=t.id, title="Reprise", capability="review.panel", status=TaskStatus.READY)
    for x in (verdict, package, panel):
        u.store.put(x)
    u.engine.refresh(t.id)
    return t, a, package, panel


def test_owner_acceptance_accepts_the_files_keeps_the_reserves_and_counts_as_success_with_reserve(tmp_path):
    u = build(load(tmp_path))
    try:
        t, a, package, panel = _case(u)
        rec = owner_acceptance.accept(u.engine, u.artifacts, t.id, by="the owner", note="globalement reussie")
        assert rec["by"] == "the owner" and "pieds trop petits" in rec["reserves"]
        art = u.artifacts.latest(t.id, "result/image_1.png")
        assert LC.state_of(art.metadata) == LC.ACCEPTED and art.metadata["controlled_by"] == "owner:the owner"
        assert art.metadata["control_sha256"] == art.sha256  # bound to the file that was accepted
        assert [x["to"] for x in art.metadata["lifecycle"]][-2:] == ["validated", "accepted"]
        tasks = {x.id: x for x in u.store.find(Task, ticket_id=t.id)}
        assert tasks[package.id].status == TaskStatus.CANCELLED and tasks[panel.id].status == TaskStatus.CANCELLED
        new = [x for x in tasks.values() if x.capability == "deliver.package" and x.created_by == "owner"]
        assert len(new) == 1 and new[0].params == {"include": ["result"]}
        assert u.store.require(Ticket, t.id).status == TicketStatus.ACTIVE
        # the outcome: a success, labelled as carrying reserves (only once the ticket is done)
        res = outcome.classify("done", deliverables={"produced": 1}, review_decision="evolution", upheld_blocks=1,
                               owner_accepted=owner_acceptance.get(u.store, t.id))
        assert res["outcome"] == "succeeded" and res["success"] and res["with_reserve"] and "r\u00e9serve" in res["reason"]
        # without the owner's decision the same facts are NOT a success
        res2 = outcome.classify("done", deliverables={"produced": 1}, review_decision="evolution", upheld_blocks=1)
        assert not res2["success"]
        # the same decision cannot turn a failed ticket (nothing delivered yet) into a success
        assert not outcome.classify("failed", deliverables={"produced": 1}, owner_accepted={"by": "x"})["success"]
    finally:
        u.close()


def test_a_broken_file_can_never_be_accepted_by_the_owner(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Figurine")
        u.engine.activate(t.id)
        u.artifacts.put_bytes("result/image_1.png", b"ceci n'est pas une image", ticket_id=t.id)
        with pytest.raises(GraphError, match="invalide"):
            owner_acceptance.accept(u.engine, u.artifacts, t.id, by="the owner")
        assert owner_acceptance.get(u.store, t.id) is None
        u.artifacts.put_bytes("result/vide.png", b"", ticket_id=t.id)
        with pytest.raises(GraphError):
            owner_acceptance.accept(u.engine, u.artifacts, t.id, by="the owner")
    finally:
        u.close()


def test_nothing_to_accept_and_running_steps_refuse(tmp_path):
    u = build(load(tmp_path))
    try:
        t = u.engine.create_ticket("Vide")
        u.engine.activate(t.id)
        with pytest.raises(GraphError, match="aucun fichier"):
            owner_acceptance.accept(u.engine, u.artifacts, t.id)
        u.artifacts.put_bytes("result/image_1.png", PNG, ticket_id=t.id)
        u.store.put(Task(ticket_id=t.id, title="En cours", capability="media.image", status=TaskStatus.RUNNING))
        with pytest.raises(GraphError, match="tourne encore"):
            owner_acceptance.accept(u.engine, u.artifacts, t.id)
    finally:
        u.close()


def test_the_agents_count_an_owner_accepted_mission_as_a_success():
    from usine import agent_profiles

    assert agent_profiles._observation_success({"ticket_status": "done", "owner_accepted": True, "criteria_all_satisfied": False,
                                                "review_blocks": ["x"]})
    assert not agent_profiles._observation_success({"ticket_status": "done", "criteria_all_satisfied": False})
    assert not agent_profiles._observation_success({"ticket_status": "failed", "owner_accepted": True})
