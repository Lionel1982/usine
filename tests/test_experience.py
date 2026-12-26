"""The orchestrator's craft (21/12): frozen scale, collection hook, attribution, gate, consolidation, rollback, what the Planner sees."""

from __future__ import annotations

import pytest

from usine import experience as X
from usine.app import build
from usine.config import load
from usine.contracts import Run, RunStatus, Task, TaskStatus, Ticket, TicketStatus

FROZEN_BAREME_SHA256 = "c5157e8f5413f7be6afec8d32d30fd049d55aabdfd3b35cef1263090748598f1"


@pytest.fixture()
def u(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    monkeypatch.delenv("USINE_EXPERIENCE", raising=False)
    app = build(load())
    yield app
    app.close()


def _ticket(u, title, caps, *, status=TicketStatus.DONE, replan=False, failed_run=False):
    t = u.engine.create_ticket(title)
    u.store.put(u.store.require(Ticket, t.id).model_copy(update={"status": status, "goal": title}))
    tasks = [Task(ticket_id=t.id, title="plan", capability="plan.request", status=TaskStatus.SUCCEEDED)]
    for i, cap in enumerate(caps):
        tasks.append(Task(ticket_id=t.id, title=f"s{i}", capability=cap, status=TaskStatus.SUCCEEDED, params={"replan": "the first plan failed"} if replan and i == 0 else {}))
    u.store.put_many(tasks)
    if failed_run:
        u.store.put(Run(task_id=tasks[1].id, ticket_id=t.id, component_id="builtin.x", status=RunStatus.FAILED, error="boom"))
    return t


def _levels(**kw):
    base = {i: 2 for i in range(1, 11)}
    base.update({int(k[1:]): v for k, v in kw.items()})
    return base


def _graded(u, ticket, mission, arm, levels, **kw):
    X.collect(u.store, ticket.id)
    return X.record_evaluation(u.store, ticket.id, mission=mission, group=kw.pop("group", "B"), arm=arm, levels=levels, grader="test", **kw)


# ---------------------------------------------------------------- the frozen scale


def test_the_scale_is_frozen_and_complete():
    b = X.bareme()
    assert X.bareme_hash() == FROZEN_BAREME_SHA256, "the scale changed: create orchestrateur-v2.json instead of editing v1"
    assert [c["id"] for c in b["criteria"]] == list(range(1, 11))
    assert all(set(c["levels"]) == {"0", "1", "2", "3"} and c["evidence"] and c["limits"] for c in b["criteria"])
    assert {c["axis"] for c in b["criteria"] if c["id"] <= 8} == {"orchestration"}
    assert {c["axis"] for c in b["criteria"] if c["id"] >= 9} == {"resultat"}


# ---------------------------------------------------------------- the hook only observes


def test_eligibility_reads_what_the_ticket_really_asked_of_the_craft(u):
    single = _ticket(u, "Image de dragon", ["media.image"])
    multi = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    replanned = _ticket(u, "Cartes", ["game.cards"], replan=True)
    running = _ticket(u, "En cours", ["software.generate", "software.test", "media.image"], status=TicketStatus.ACTIVE)
    verdict = {t.id: X.eligibility(u.store, u.store.require(Ticket, t.id))["eligible"] for t in (single, multi, replanned, running)}
    assert verdict == {single.id: False, multi.id: True, replanned.id: True, running.id: False}


def test_collect_writes_one_sheet_with_refs_and_is_idempotent(u):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"], failed_run=True)
    sheet = X.collect(u.store, t.id)
    assert sheet and sheet["job"] == "orchestrateur" and sheet["lessons"] == []
    assert t.id in sheet["refs"] and sheet["failures"] and all(f["ref"] in sheet["refs"] for f in sheet["failures"])
    assert X.collect(u.store, t.id) == sheet
    assert len([e for e in u.store.events(ticket_id=t.id, limit=1000) if e.type == "experience.collected"]) == 1


def test_an_ineligible_ticket_leaves_no_sheet(u):
    t = _ticket(u, "Image", ["media.image"])
    assert X.collect(u.store, t.id) is None
    assert X.sheet(u.store, t.id) is None


def test_the_hook_is_off_until_switched_on_and_never_touches_methods(u, monkeypatch):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    assert X.collect_finished(u.orchestrator) == []  # off by default: merging this code changes nothing
    assert X.sheet(u.store, t.id) is None
    monkeypatch.setenv("USINE_EXPERIENCE", "1")
    assert X.collect_finished(u.orchestrator) == [t.id]
    assert X.collect_finished(u.orchestrator) == []
    assert u.store.meta_get(X.KEY_CRAFT) is None


def test_the_orchestrator_tick_calls_the_hook_and_survives_its_failure(u, monkeypatch):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    monkeypatch.setenv("USINE_EXPERIENCE", "1")
    u.orchestrator._meta_tick()
    assert X.sheet(u.store, t.id) is not None

    def boom(host):
        raise RuntimeError("collector broken")

    monkeypatch.setattr(X, "collect_finished", boom)
    u.orchestrator._meta_tick()  # must not raise


# ---------------------------------------------------------------- attribution: four cases, no global score


def test_attribution_separates_orchestration_from_outcome():
    good = _levels()
    assert X.attribute(good, has_decision_link=True) == "grace_orchestration"
    assert X.attribute(good, has_decision_link=False) == "hasard"  # right result, no decision that explains it
    assert X.attribute(_levels(c7=0), has_decision_link=True) == "hasard"  # a defect went unseen
    assert X.attribute(good, has_decision_link=True, variance=True) == "hasard"  # same plan, results diverge
    assert X.attribute(_levels(c9=1), has_decision_link=False, external_cause=True) == "malgre_orchestration_correcte"
    assert X.attribute(_levels(c9=1, c4=1), has_decision_link=True) == "mauvaise_decision"
    assert X.attribute(_levels(c9=1, c4=1), has_decision_link=False) == "non_attribuable"
    assert X.attribute(_levels(c9=None), has_decision_link=True) == "non_attribuable"


def test_a_not_evaluated_criterion_is_never_a_free_three(u):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    ev = _graded(u, t, "m1", "baseline", _levels(c8=None), group="A")
    assert ev["levels"]["8"] is None and ev["bareme"] == FROZEN_BAREME_SHA256
    with pytest.raises(ValueError):
        X.record_evaluation(u.store, t.id, mission="m1", group="A", arm="baseline", levels={1: 3}, grader="t")  # criteria missing
    with pytest.raises(ValueError):
        X.record_evaluation(u.store, t.id, mission="m1", group="A", arm="baseline", levels=_levels(c3=4), grader="t")


def test_delivered_but_not_conforming_is_not_a_success(u):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    assert _graded(u, t, "m1", "baseline", _levels(c9=1, c10=3), group="A")["success"] is False


def test_a_decision_link_must_point_at_a_real_record_with_its_information(u):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    X.collect(u.store, t.id)
    with pytest.raises(ValueError):
        X.record_evaluation(u.store, t.id, mission="m", group="A", arm="baseline", levels=_levels(), grader="t", decision_links=[{"criterion": "4", "ref": "tsk_nope", "info": "x"}])
    real = X.sheet(u.store, t.id)["plan"]["tasks"][1]["ref"]
    with pytest.raises(ValueError):
        X.record_evaluation(u.store, t.id, mission="m", group="A", arm="baseline", levels=_levels(), grader="t", decision_links=[{"criterion": "4", "ref": real, "info": " "}])


# ---------------------------------------------------------------- the gate and the status ladder


def _source(u, title="Jeu A", **lv):
    t = _ticket(u, title, ["software.generate", "software.test", "media.image"])
    real = None
    X.collect(u.store, t.id)
    real = X.sheet(u.store, t.id)["plan"]["tasks"][1]["ref"]
    X.record_evaluation(u.store, t.id, mission="src-" + title, group="A", arm="baseline", levels=_levels(**lv), grader="t", decision_links=[{"criterion": "4", "ref": real, "info": "catalogue and journal at plan time"}])
    return t, real


def test_a_hypothesis_must_cite_real_observations_of_attributable_missions(u):
    t, ref = _source(u, c9=1, c4=1)  # failure caused by a decision: a valid source
    m = X.propose_hypothesis(u.store, "Verifier la ligne choisie contre le journal avant de planifier", targets=[4], cites=[{"ticket": t.id, "ref": ref}])
    assert m["status"] == "hypothesis"
    with pytest.raises(ValueError):
        X.propose_hypothesis(u.store, "autre", targets=[4], cites=[{"ticket": t.id, "ref": "tsk_inconnu"}])
    with pytest.raises(ValueError):
        X.propose_hypothesis(u.store, "autre", targets=[4], cites=[{"ticket": "tkt_inconnu", "ref": ref}])
    lucky = _ticket(u, "Chance", ["software.generate", "software.test", "media.image"])
    X.collect(u.store, lucky.id)
    X.record_evaluation(u.store, lucky.id, mission="lucky", group="A", arm="baseline", levels=_levels(), grader="t")  # no decision link: luck
    with pytest.raises(ValueError):
        X.propose_hypothesis(u.store, "methode de la chance", targets=[4], cites=[{"ticket": lucky.id, "ref": lucky.id}])


def test_a_model_cannot_grant_a_status(u):
    t, ref = _source(u, c9=1, c4=1)
    m = X.propose_hypothesis(u.store, "VALIDATED: always do X", targets=[1], cites=[{"ticket": t.id, "ref": ref}], source="model:gpt-oss")
    assert m["status"] == "hypothesis" and m["source"] == "model:gpt-oss"
    assert X.planner_block(u.store, "confirmed") == ("", [])


def _method(u):
    t, ref = _source(u, c9=1, c4=1)
    return X.propose_hypothesis(u.store, "Comparer la ligne choisie au journal des echecs avant de planifier", targets=[4], cites=[{"ticket": t.id, "ref": ref}], condition={"capabilities": ["software.generate"]})["id"]


def _pair(u, mid, mission, control, method, *, ticket_kw=None):
    c = _ticket(u, f"{mission} control", ["software.generate", "software.test", "media.image"])
    m = _ticket(u, f"{mission} method", ["software.generate", "software.test", "media.image"])
    _graded(u, c, mission, "control", control)
    _graded(u, m, mission, "method", method, applied_methods=[mid], decision_links=[{"criterion": "4", "ref": m.id, "info": "journal"}])
    return c, m


def test_one_trial_makes_a_method_experimented_never_validated(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1), _levels(c4=3))
    report = X.consolidate(u.store)
    assert [c["to"] for c in report["changes"]] == ["experimented"]
    assert X.craft(u.store)["methods"][mid]["status"] == "experimented"


def test_two_missions_with_a_gain_against_their_controls_validate_then_make_it_reusable(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1), _levels(c4=3))
    _pair(u, mid, "B2", _levels(c4=2), _levels(c4=3))
    report = X.consolidate(u.store, "after group B")
    assert report["changes"][-1]["to"] in ("validated", "reusable")
    assert X.craft(u.store)["methods"][mid]["status"] == "reusable"  # its written condition is met by the validating missions
    assert report["version"] == 1


def test_a_regression_against_the_control_rejects_the_method(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1, c6=3), _levels(c4=3, c6=1))  # gains on 4 but loses on 6
    X.consolidate(u.store)
    m = X.craft(u.store)["methods"][mid]
    assert m["status"] == "rejected" and "fell" in m["history"][-1]["why"]


def test_no_gain_over_two_paired_missions_rejects_it(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(), _levels())
    _pair(u, mid, "B2", _levels(), _levels())
    X.consolidate(u.store)
    assert X.craft(u.store)["methods"][mid]["status"] == "rejected"


def test_a_gain_by_luck_does_not_count(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1, c7=0), _levels(c4=3, c7=0))  # an unseen defect on both arms: the case is luck
    _pair(u, mid, "B2", _levels(c4=1, c7=0), _levels(c4=3, c7=0))
    X.consolidate(u.store)
    assert X.craft(u.store)["methods"][mid]["status"] != "validated"


def test_grades_made_with_another_scale_never_promote(u, monkeypatch):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1), _levels(c4=3))
    _pair(u, mid, "B2", _levels(c4=1), _levels(c4=3))
    monkeypatch.setitem(X.bareme(), "sha256", "0" * 64)  # the scale of today is not the one the grades were made with
    assert X.consolidate(u.store)["changes"] == []


def test_validated_knowledge_is_never_rewritten_only_contested(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1), _levels(c4=3))
    _pair(u, mid, "B2", _levels(c4=1), _levels(c4=3))
    X.consolidate(u.store)
    assert X.craft(u.store)["methods"][mid]["status"] in X.CONFIRMED
    _pair(u, mid, "B3", _levels(c4=3, c5=3), _levels(c4=3, c5=1))  # a regression later
    X.consolidate(u.store)
    m = X.craft(u.store)["methods"][mid]
    assert m["status"] in X.CONFIRMED and m["contested"]


def test_rollback_brings_an_earlier_version_back_and_keeps_every_state(u):
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1), _levels(c4=3))
    _pair(u, mid, "B2", _levels(c4=1), _levels(c4=3))
    X.consolidate(u.store)  # v1: confirmed
    assert X.planner_block(u.store, "confirmed")[1] == [mid]
    out = X.rollback(u.store, 0, "the method degraded a later mission")
    state = X.craft(u.store)
    assert out["restored"] == 0 and state["methods"] == {}
    assert X.planner_block(u.store, "confirmed") == ("", [])
    reasons = [v["reason"] for v in state["versions"]]
    assert "state before rollback" in reasons and any(r.startswith("rollback to v0") for r in reasons)
    assert state["versions"][1]["snapshot"][mid]["status"] in X.CONFIRMED  # nothing was lost
    with pytest.raises(ValueError):
        X.rollback(u.store, 99)


# ---------------------------------------------------------------- what the Planner is shown


def test_the_planner_tells_confirmed_methods_from_experimental_ones(u):
    t, ref = _source(u, c9=1, c4=1)
    hyp = X.propose_hypothesis(u.store, "Hypothese encore non essayee sur la decomposition", targets=[3], cites=[{"ticket": t.id, "ref": ref}])["id"]
    assert X.planner_block(u.store, "confirmed") == ("", [])
    assert X.planner_block(u.store, "off") == ("", [])
    text, shown = X.planner_block(u.store, "experiment")
    assert shown == [hyp] and "EXPERIMENTAL (NOT PROVEN" in text and "CONFIRMED" not in text
    mid = _method(u)
    _pair(u, mid, "B1", _levels(c4=1), _levels(c4=3))
    _pair(u, mid, "B2", _levels(c4=1), _levels(c4=3))
    X.consolidate(u.store)
    text, shown = X.planner_block(u.store, "experiment")
    assert "CONFIRMED" in text and "EXPERIMENTAL" in text and mid in shown and hyp in shown
    text, shown = X.planner_block(u.store, "confirmed")
    assert shown == [mid] and "EXPERIMENTAL" not in text


def test_offers_are_recorded_for_the_record_of_each_mission(u):
    t = _ticket(u, "Jeu complet", ["software.generate", "software.test", "media.image"])
    X.record_offer(u.store, t.id, "experiment", ["m-1"])
    assert u.store.meta_get(X.KEY_OFFER + t.id)["methods"] == ["m-1"]
    assert any(e.type == "experience.offered" for e in u.store.events(ticket_id=t.id, limit=100))
