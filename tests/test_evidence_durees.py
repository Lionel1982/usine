"""Tests of the processing time (median duration, tokens/s) carried by the bench results into the Models page."""

import json

from usine.evidence import Result, _local
from usine.evidence.bench_import import load_bench, load_bench_many
from usine.evidence.view import models_view


def write(tmp_path, rows, name="resultats.jsonl"):
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return p


def row(model, ok, secs=None, speed=None, **more):
    r = {"modele": model, "ok": ok}
    if secs is not None:
        r["duree_s"] = secs
    if speed is not None:
        r["jetons_s"] = speed
    return r | more


def test_median_duration_and_speed_are_read_per_model(tmp_path):
    p = write(tmp_path, [row("a", True, 10, 50), row("a", False, 30, 70), row("a", True, 1000, 60), row("b", True, 5, 100)])
    by = {r.model: r for r in load_bench(p)}
    assert by["a"].median_s == 30 and by["a"].tokens_s == 60  # median, not the mean pulled up by the 1000 s trial
    assert by["b"].median_s == 5 and by["b"].tokens_s == 100


def test_failed_trials_count_in_the_duration(tmp_path):
    p = write(tmp_path, [row("a", False, 100), row("a", True, 20), row("a", False, 60)])
    assert load_bench(p)[0].median_s == 60


def test_missing_or_invalid_duration_is_none_not_zero(tmp_path):
    p = write(tmp_path, [row("a", True), row("a", False, "vite"), row("a", True, True), row("a", True, -3)])
    r = load_bench(p)[0]
    assert r.trials == 4 and r.median_s is None and r.tokens_s is None


def test_a_trial_without_duration_does_not_lower_the_median(tmp_path):
    p = write(tmp_path, [row("a", True, 40), row("a", True), row("a", True, 60)])
    assert load_bench(p)[0].median_s == 50


def test_duplicate_trials_in_two_files_are_counted_once_for_the_duration_too(tmp_path):
    rows = [row("a", True, 10, t="2026-12-13 10:00:00", ticket="U1", essai=1), row("a", True, 90, t="2026-12-13 10:05:00", ticket="U2", essai=1)]
    r = load_bench_many([write(tmp_path, rows, "x.jsonl"), write(tmp_path, rows, "y.jsonl")])[0]
    assert r.trials == 2 and r.median_s == 50


def test_merging_bench_and_production_weights_the_duration_by_trials():
    merged = _local([Result("m", "coder", "local_bench", 1, 1, median_s=10.0), Result("m", "coder", "local_bench", 3, 3, median_s=50.0)], "coder")
    assert merged["m"].trials == 4 and merged["m"].median_s == 40.0
    one = _local([Result("m", "coder", "local_bench", 1, 1, median_s=10.0), Result("m", "coder", "local_bench", 1, 1)], "coder")
    assert one["m"].median_s == 10.0  # a result without a measured duration is ignored, not counted as zero


def test_claims_have_no_duration(tmp_path):
    assert Result("m", "coder", "claim", 70, 100).median_s is None


def test_models_page_data_carries_the_duration(tmp_path):
    p = write(tmp_path, [row("sel", True, 120, 30) for _ in range(5)] + [row("fast", True, 40, 90) for _ in range(5)])
    v = models_view(tmp_path, p, {"coder": "sel"})
    coder = next(r for r in v["roles"] if r["role"] == "coder")
    assert coder["selected_local"]["median_s"] == 120 and coder["selected_local"]["tokens_s"] == 30
    assert {x["model"]: x["median_s"] for x in coder["top_local"]} == {"sel": 120, "fast": 40}
    per_model = {m["model"]: m for m in v["models"]}
    assert per_model["fast"]["by_role"][0]["median_s"] == 40


def test_a_bench_without_duration_still_gives_the_same_rates(tmp_path):
    v = models_view(tmp_path, write(tmp_path, [{"modele": "a", "ok": True}, {"modele": "a", "ok": False}]), {"coder": "a"})
    sel = next(r for r in v["roles"] if r["role"] == "coder")["selected_local"]
    assert sel["rate"] == 0.5 and sel["trials"] == 2 and sel["median_s"] is None
