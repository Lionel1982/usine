"""Improvement proposals stay separate from the candidate deliverable until the Judge arbitrates them."""
from __future__ import annotations

import time

from usine import improvements, meta, review
from usine.adapters.base import RunContext
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, Ticket


def ticket(u):
    t = u.engine.create_ticket("Une île et son phare")
    u.engine.activate(t.id)
    return u.store.require(Ticket, t.id)


def task(tid, name="Produire l'asset manquant", cap="media.image"):
    return Task(ticket_id=tid, title=name, capability=cap, params={"prompt": "fond d'île", "asset_ids": ["asset_bg_island"]})


def propose(u, t, gap="asset_missing:asset_bg_island", **kw):
    return improvements.propose(
        u.store, t.id, gap_key=gap, title=kw.get("title", "Fond de l'île"), objective="Un fond d'île cohérent",
        justification="Le manifeste déclare un asset absent du projet.", task=kw.get("task") or task(t.id),
        criticality=kw.get("criticality", "bloquante"), required=kw.get("required", True),
    )


def test_proposal_created_before_packaging_does_not_create_a_task(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t)
        assert p["status"] == "proposed" and p["criticality"] == "bloquante"
        assert improvements.pending(u.store, t.id) == [p]
        assert u.store.find(Task, ticket_id=t.id) == []
        assert any(e.type == "improvement.proposed" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def test_proposal_created_after_packaging_does_not_touch_the_candidate(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        package = Task(ticket_id=t.id, title="Rassembler le résultat", capability="deliver.package", status=TaskStatus.SUCCEEDED)
        u.store.put(package)
        p = propose(u, t, gap="asset_missing:asset_bg_island", title="Fond de l'île")
        assert p["status"] == "proposed"
        assert [x.capability for x in u.store.find(Task, ticket_id=t.id)] == ["deliver.package"]
        assert not [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "media.image"]
    finally:
        u.close()


def test_judge_can_accept_or_reject_multiple_proposals_independently(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p1 = propose(u, t, gap="asset_missing:asset_bg_island", title="Fond de l'île", criticality="haute", required=False)
        p2 = propose(u, t, gap="asset_missing:asset_key", title="Clé ancienne", criticality="faible", required=False,
                     task=Task(ticket_id=t.id, title="Produire la clé", capability="media.image"))
        p3 = propose(u, t, gap="asset_missing:asset_door", title="Porte", criticality="normale", required=False,
                     task=Task(ticket_id=t.id, title="Produire la porte", capability="media.image"))
        assert len(improvements.pending(u.store, t.id)) == 3
        done = improvements.arbitrate(u.store, t.id, [
            {"id": p1["id"], "accepted": True, "reason": "utile"},
            {"id": p2["id"], "accepted": False, "reason": "pas prioritaire"},
            {"id": p3["id"], "accepted": True, "reason": "utile plus tard"},
        ])
        assert [p["status"] for p in done] == ["accepted", "rejected", "accepted"]
        by = {p["id"]: p for p in improvements.load(u.store, t.id)}
        assert by[p1["id"]]["decision_reason"] == "utile" and by[p2["id"]]["decision_reason"] == "pas prioritaire"
        # Decision B never creates production tasks and never validates a candidate by itself.
        assert u.store.find(Task, ticket_id=t.id) == []
    finally:
        u.close()


def test_blocking_accepted_improvement_schedules_one_coherent_new_version(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        base = Task(ticket_id=t.id, title="Écrire l'application", capability="software.generate", status=TaskStatus.SUCCEEDED)
        tests = Task(ticket_id=t.id, title="Lancer les tests", capability="software.test", depends_on=[base.id], status=TaskStatus.SUCCEEDED)
        package = Task(ticket_id=t.id, title="Rassembler le résultat", capability="deliver.package", depends_on=[tests.id], status=TaskStatus.SUCCEEDED)
        verdict = Task(ticket_id=t.id, title="Juge", capability="review.verdict", depends_on=[package.id], status=TaskStatus.SUCCEEDED)
        u.store.put(base)
        u.store.put(tests)
        u.store.put(package)
        u.store.put(verdict)
        p = propose(u, t, criticality="bloquante")
        improvements.arbitrate(u.store, t.id, [{"id": p["id"], "accepted": True, "reason": "non-conformité obligatoire"}])
        tasks, row = improvements.schedule_accepted(u.store, t.id, after_task_id=verdict.id, round_=1)
        assert row["version"] == 2
        bycap = {x["capability"]: x for x in tasks}
        assert set(bycap) == {"media.image", "deliver.package", "review.panel"}
        asset = bycap["media.image"]
        new_package = bycap["deliver.package"]
        new_review = bycap["review.panel"]
        assert asset["proposal_id"] == p["id"] and asset["delivery_version"] == 2
        assert asset["depends_on"] == [verdict.id]
        assert new_package["depends_on"] == [asset["id"]]
        assert new_package["params"]["improvement_version"] == 2
        assert new_review["depends_on"] == [new_package["id"]]
        # Existing unaffected tasks are reused, not regenerated.
        caps = [x.capability for x in u.store.find(Task, ticket_id=t.id)]
        assert caps.count("software.generate") == 1 and caps.count("software.test") == 1
        assert tasks[0]["wave"] > 0
        p2 = improvements.find(u.store, t.id, p["id"])
        assert p2["status"] == "scheduled" and p2["target_version"] == 2 and p2["task_ids"] == [asset["id"]]
        versions = improvements.versions(u.store, t.id)
        assert [v["version"] for v in versions] == [1, 2]
        assert versions[-1]["proposals"] == [p["id"]]
    finally:
        u.close()


def test_non_blocking_accepted_improvement_is_deferred_without_blocking_delivery(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t, criticality="normale", required=False)
        improvements.arbitrate(u.store, t.id, [{"id": p["id"], "accepted": True, "reason": "agréable mais pas requise"}])
        tasks, row = improvements.schedule_accepted(u.store, t.id, after_task_id="verdict-1", round_=1)
        assert tasks == [] and row is None
        improvements.defer(u.store, t.id, [p["id"]], "cycle ultérieur")
        assert improvements.find(u.store, t.id, p["id"])["status"] == "deferred"
        assert u.store.find(Task, ticket_id=t.id) == []
    finally:
        u.close()


def test_improvement_is_verified_only_after_the_new_review_is_accepted(tmp_path):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t)
        improvements.arbitrate(u.store, t.id, [{"id": p["id"], "accepted": True, "reason": "ok"}])
        tasks, _ = improvements.schedule_accepted(u.store, t.id, after_task_id="verdict-1", round_=1)
        assert improvements.find(u.store, t.id, p["id"])["status"] == "scheduled"
        verified = improvements.verify_scheduled(u.store, t.id, review_task_id=tasks[-1]["id"], version=2)
        assert [x["id"] for x in verified] == [p["id"]]
        assert improvements.find(u.store, t.id, p["id"])["status"] == "verified"
        assert any(e.type == "improvement.verified" for e in u.store.events(ticket_id=t.id))
    finally:
        u.close()


def _verdict_ctx(u, tmp_path, t, monkeypatch, decision):
    v = Task(ticket_id=t.id, title="Juge", capability="review.verdict", params={"round": 1})
    u.store.put(v)

    def asked(ctx, role, prompt, schema, **kw):
        assert schema is review.ARBITRATION_SCHEMA
        return {"decisions": decision}

    monkeypatch.setattr(review, "ask_json", asked)
    return v, RunContext(task=v, inputs={}, run_id="r-test", workdir=tmp_path, artifacts=u.artifacts,
                         deadline=time.monotonic() + 120, settings=u.settings)


def test_judge_accepts_a_blocking_proposal_and_does_not_accept_the_candidate_yet(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t, criticality="bloquante")
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": True, "reason": "obligatoire"}])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "evolution" and result.outputs["version"] == 2
        assert [x["capability"] for x in result.new_tasks] == ["media.image", "deliver.package", "review.panel"]
        assert improvements.find(u.store, t.id, p["id"])["status"] == "scheduled"
        assert [v["version"] for v in improvements.versions(u.store, t.id)] == [1, 2]
        assert not [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "media.image"]  # not added by verdict alone
    finally:
        u.close()


def test_judge_rejects_a_proposal_without_rejecting_the_candidate(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t, criticality="haute", required=False)
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": False, "reason": "hors sujet"}])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "accepted"
        assert not result.new_tasks
        assert improvements.find(u.store, t.id, p["id"])["status"] == "rejected"
        assert improvements.find(u.store, t.id, p["id"])["decision_reason"] == "hors sujet"
        assert improvements.versions(u.store, t.id)[-1]["status"] == "accepted"
    finally:
        u.close()


def test_judge_accepts_non_blocking_improvement_but_defers_it_out_of_this_delivery(tmp_path, monkeypatch):
    u = build(load(tmp_path))
    try:
        t = ticket(u)
        p = propose(u, t, criticality="faible", required=False)
        v, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch, [{"id": p["id"], "accepted": True, "reason": "plus tard"}])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "accepted" and not result.new_tasks
        assert improvements.find(u.store, t.id, p["id"])["status"] == "deferred"
        assert improvements.versions(u.store, t.id)[-1]["status"] == "accepted"
    finally:
        u.close()


def test_integration_fond_de_l_ile_after_packaging_is_arbitrated_before_v2(tmp_path, monkeypatch):
    """The real incident: package is finished, meta notices the missing island, the Judge decides, then V2."""
    from test_meta_planner import host_for, with_missing_asset

    u = build(load(tmp_path))
    try:
        t = ticket(u)
        with_missing_asset(u, t, "asset_bg_island")
        package = Task(ticket_id=t.id, title="Rassembler le résultat", capability="deliver.package",
                       status=TaskStatus.SUCCEEDED)
        u.store.put(package)
        out = meta.evaluate(host_for(u), t.id)
        proposal = out["new_proposal"]
        assert proposal["gap_key"] == "asset_missing:asset_bg_island"
        assert not [x for x in u.store.find(Task, ticket_id=t.id) if x.capability == "media.image"]
        # The Judge's decision B accepts it; Decision A only accepts after V2 has been produced and reviewed.
        verdict, ctx = _verdict_ctx(u, tmp_path, t, monkeypatch,
                                    [{"id": proposal["id"], "accepted": True, "reason": "l'île doit exister"}])
        result = review.verdict(ctx)
        assert result.outputs["decision"] == "evolution"
        assert [x["capability"] for x in result.new_tasks] == ["media.image", "deliver.package", "review.panel"]
        assert result.new_tasks[-1]["depends_on"] == [result.new_tasks[-2]["id"]]
        assert result.new_tasks[-2]["depends_on"] == [result.new_tasks[0]["id"]]
        # V1 and its package remain recorded; the new package is explicitly planned.
        versions = improvements.versions(u.store, t.id)
        assert [v["version"] for v in versions] == [1, 2]
        assert versions[-1]["proposals"] == [proposal["id"]]
        assert improvements.find(u.store, t.id, proposal["id"])["status"] == "scheduled"
        assert "improvements" in meta.summary(u.store, t.id) and "versions" in meta.summary(u.store, t.id)
    finally:
        u.close()
