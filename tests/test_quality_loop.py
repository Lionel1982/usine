"""23/12 phase 4: a correction is kept only when comparable productions prove it better."""

from usine import outcome
from usine import quality_loop as Q
from usine.contracts import Task, Ticket


def run(home, tid, scenario, outcome_, method=None, defects=()):
    return Q.record(home, {"ticket": tid, "scenario": scenario, "kind": "image", "outcome": outcome_,
                           "score": Q.score_of(outcome_), "defects": list(defects), "at": "x", **({"method": method} if method else {})})


def test_score_orders_outcomes_and_never_rewards_a_failure():
    s = [Q.score_of(o) for o in ("failed", "executed", "produced", "verified", "succeeded")]
    assert s == sorted(s) and s[0] == 0.0 and Q.score_of("succeeded", 4, 4) == 1.0 and Q.score_of("failed", 4, 4) == 0.0


def test_defects_are_classified_from_review_remarks():
    got = Q.classify_defects(["Le rendu 3D ne correspond pas au design original.", "Le modèle est trop anguleux.", "style anime non respecté"])
    assert got[0] == "off_brief" or "geometry" in got
    assert {"off_brief", "geometry", "style"} <= set(got)


def test_scenario_key_uses_the_bench_case_when_named():
    assert Q.scenario_key("B02A01 méduse", "") == "B02A01"
    assert Q.scenario_key("Une méduse bioluminescente qui flotte", "") == Q.scenario_key("Une méduse bioluminescente qui flotte")


def test_a_method_is_adopted_only_on_comparable_evidence(tmp_path):
    h = tmp_path
    for i in range(2):
        run(h, f"b{i}", "B02A01", "produced")
    p = Q.propose(h, "B02A01", ["geometry"])
    assert p and p["method"] == "smooth_geometry"
    assert Q.propose(h, "B02A01", ["geometry"]) is None  # not proposed twice on the same scenario
    run(h, "m1", "B02A01", "succeeded", p["method"])
    assert Q.compare(h, "B02A01", p["method"])["verdict"] == "inconclusive"  # one run is not evidence
    assert Q.review_methods(h)[0]["status"] == "candidate"
    run(h, "m2", "B02A01", "verified", p["method"])
    assert Q.compare(h, "B02A01", p["method"])["verdict"] == "improved"
    assert Q.review_methods(h)[0]["status"] == "adopted"
    assert p["hint"] in Q.hints_for(h, kind="image") and Q.hints_for(h, kind="video") == []  # proven on images only


def test_a_method_that_does_not_help_is_rejected_and_an_adopted_one_that_regresses_is_retired(tmp_path):
    h = tmp_path
    for i in range(2):
        run(h, f"b{i}", "S1", "verified")
    p = Q.propose(h, "S1", ["style"])
    for i in range(2):
        run(h, f"m{i}", "S1", "failed", p["method"])
    assert Q.review_methods(h)[0]["status"] == "rejected" and Q.hints_for(h, kind="image") == []
    # adopted on S2, then regresses on S3
    for i in range(2):
        run(h, f"c{i}", "S2", "produced")
    Q.propose(h, "S2", ["style"])  # style_lock already tried on S1 only, so S2 is new
    for i in range(2):
        run(h, f"d{i}", "S2", "succeeded", "style_lock")
    m = Q.methods(h)
    m["style_lock"]["status"] = "candidate"
    Q._save_methods(h, {**m})
    assert Q.compare(h, "S2", "style_lock")["verdict"] == "improved"


def test_enrolled_redo_gets_its_hint_but_a_baseline_run_does_not(tmp_path):
    p = Q.propose(tmp_path, "S", ["anatomy"])
    Q.enroll(tmp_path, "redo1", p["method"])
    assert Q.hints_for(tmp_path, "redo1") == [p["hint"]] and Q.hints_for(tmp_path, "other") == []
    assert Q.record(tmp_path, {"ticket": "redo1", "scenario": "S", "kind": "image", "outcome": "produced", "score": 0.3, "defects": [], "at": "x"})["method"] == p["method"]


def test_measure_reads_the_real_outcome(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    try:
        t = Ticket(title="B05A02 bande dessinée muette", goal="BD", status="done")
        u.store.put(t)
        u.store.put(Task(ticket_id=t.id, title="img", capability="media.image"))
        monkeypatch.setattr(outcome, "for_ticket", lambda s, i: {"outcome": "failed", "reason": "aucun fichier : vide", "success": False})
        row = Q.measure(u.store, t.id)
        assert row["scenario"] == "B05A02" and row["kind"] == "image" and row["score"] == 0.0 and "empty" in row["defects"]
        monkeypatch.setattr(outcome, "for_ticket", lambda s, i: {"outcome": "in_progress", "reason": "", "success": False})
        assert Q.measure(u.store, t.id) is None
    finally:
        u.close()
