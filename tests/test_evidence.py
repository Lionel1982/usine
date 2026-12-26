"""Tests of usine.evidence: confidence intervals, ranking on the lower bound, incongruity flags, and the bench import."""

import json

import pytest

from usine.evidence import MIN_SAMPLE, Result, compare, top_two, wilson_interval
from usine.evidence.bench_import import load_bench, work_success_note


def local(model, ok, n, role="coder"):
    return Result(model, role, "local_bench", ok, n)


def claim(model, ok, n, by="vendor", role="coder"):
    return Result(model, role, "claim", ok, n, harness="swe-bench", reported_by=by)


def test_wilson_matches_known_values():
    lo, hi = wilson_interval(27, 35)
    assert (round(lo, 2), round(hi, 2)) == (0.61, 0.88)
    assert wilson_interval(0, 0) == (0.0, 1.0)
    # floating point: the upper bound at 10 of 10 is 0.9999999999999999, never exactly 1.0
    assert wilson_interval(10, 10)[1] == pytest.approx(1.0) and wilson_interval(0, 10)[0] == 0.0


def test_wilson_rejects_impossible_counts():
    with pytest.raises(ValueError):
        wilson_interval(5, 4)


def test_small_perfect_sample_does_not_beat_a_large_good_one():
    results = [local("tiny", 4, 4), local("big", 27, 35)]
    assert top_two(results, "coder")["local"][0].model == "big"


def test_low_sample_flag():
    assert local("m", 4, 4).low_sample and not local("m", MIN_SAMPLE, MIN_SAMPLE).low_sample
    assert not claim("m", 70, 100).low_sample  # a claim has no local sample size


def test_selected_model_without_measure_is_reported():
    c = compare([local("other", 10, 12)], "coder", "unmeasured")
    assert any("no local measurement" in x for x in c.incongruities)


def test_clearly_worse_selected_model_is_reported():
    results = [local("sel", 16, 34), local("best", 11, 12)]
    assert any("clearly beats" in x for x in compare(results, "coder", "sel").incongruities)


def test_close_models_are_not_reported_as_better():
    results = [local("sel", 27, 35), local("other", 25, 30)]
    assert not any("beats" in x for x in compare(results, "coder", "sel").incongruities)


def test_claimed_best_never_measured_here_asks_for_a_rebench():
    results = [local("sel", 27, 35), claim("star", 95, 100)]
    c = compare(results, "coder", "sel")
    assert c.best_claim_local is None and any("never measured here" in x and "re-bench" in x for x in c.incongruities)


def test_claim_that_fails_locally_is_not_flagged_as_better():
    results = [local("sel", 27, 35), local("star", 3, 12), claim("star", 95, 100)]
    c = compare(results, "coder", "sel")
    assert c.best_claim_local is not None and not any("also beats" in x for x in c.incongruities)


def test_two_columns_are_independent():
    results = [local("a", 27, 35), local("b", 11, 12), claim("c", 95, 100), claim("d", 80, 100)]
    cols = top_two(results, "coder")
    assert [r.model for r in cols["local"]] == ["b", "a"] and [r.model for r in cols["claims"]] == ["c", "d"]


def test_roles_do_not_mix():
    results = [local("a", 27, 35, role="coder"), local("a", 1, 10, role="planner")]
    assert compare(results, "planner", "a").selected_local.trials == 10


def test_bench_and_production_are_merged_by_summing():
    results = [local("a", 10, 20), Result("a", "coder", "local_production", 5, 10)]
    assert compare(results, "coder", "a").selected_local.trials == 30


# ------------------------------------------------------------------ bench import


def write(path, rows, bom=False):
    text = "\n".join(json.dumps(r) for r in rows)
    path.write_text(("\ufeff" if bom else "") + text, encoding="utf-8")


def test_bench_import_sums_per_model_and_reads_a_bom(tmp_path):
    f = tmp_path / "resultats.jsonl"
    write(f, [{"modele": "a", "ok": True}, {"modele": "a", "ok": False}, {"modele": "b", "ok": True}], bom=True)
    got = {r.model: (r.successes, r.trials) for r in load_bench(f)}
    assert got == {"a": (1, 2), "b": (1, 1)}


def test_bench_import_skips_rows_without_model_or_verdict_and_bad_lines(tmp_path):
    f = tmp_path / "resultats.jsonl"
    f.write_text('{"modele": "a", "ok": true}\nnot json\n{"ok": true}\n{"modele": "a"}\n', encoding="utf-8")
    assert [(r.model, r.trials) for r in load_bench(f)] == [("a", 1)]


def test_bench_results_are_local_bench_for_the_coder_role(tmp_path):
    f = tmp_path / "r.jsonl"
    write(f, [{"modele": "a", "ok": True}])
    r = load_bench(f)[0]
    assert r.source == "local_bench" and r.role == "coder"


def test_call_journals_are_not_counted_as_work_success():
    assert "not counted" in work_success_note()
