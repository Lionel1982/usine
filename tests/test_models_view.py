"""Tests of the Models page data (usine.evidence.view): roles, incongruities, claims typed by hand, missing files."""

import json

from usine.evidence import Result
from usine.evidence.view import ROLES, load_claims, models_view


def bench(tmp_path, rows):
    p = tmp_path / "resultats.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return p


def trials(model, ok, n):
    return [{"modele": model, "ok": i < ok} for i in range(n)]


def test_coder_role_compares_selected_with_best_local(tmp_path):
    p = bench(tmp_path, trials("sel", 16, 34) + trials("best", 11, 12))
    v = models_view(tmp_path, p, {"coder": "sel"})
    coder = next(r for r in v["roles"] if r["role"] == "coder")
    assert coder["selected_local"]["trials"] == 34 and coder["best_local"]["model"] == "best"
    assert any("clearly beats" in x for x in coder["incongruities"])


def test_roles_without_any_measure_say_so_instead_of_inventing(tmp_path):
    v = models_view(tmp_path, bench(tmp_path, trials("a", 3, 4)), {"planner": "qwen3-coder:30b"})
    planner = next(r for r in v["roles"] if r["role"] == "planner")
    assert planner["selected"] == "qwen3-coder:30b" and planner["measured"] is False
    # the page must say the selected model has no measurement for this role (the exact wording may change)
    assert planner["selected_local"] is None and any("no local measurement" in x for x in planner["incongruities"])


def test_role_with_nothing_chosen_and_nothing_measured_is_listed_plainly(tmp_path):
    v = models_view(tmp_path, bench(tmp_path, trials("a", 3, 4)), {})
    judge = next(r for r in v["roles"] if r["role"] == "judge")
    assert judge == {"role": "judge", "selected": "", "measured": False, "note": "no model chosen and never measured"}


def test_every_known_role_has_a_line(tmp_path):
    v = models_view(tmp_path, None, {})
    assert [r["role"] for r in v["roles"]] == list(ROLES)


def test_missing_bench_file_is_reported_not_fatal(tmp_path):
    v = models_view(tmp_path, tmp_path / "absent.jsonl", {"coder": "x"})
    assert v["notes"] and v["roles"][0]["measured"] is False


def test_claims_file_feeds_the_claim_column_with_its_source(tmp_path):
    (tmp_path / "model_claims.json").write_text(
        json.dumps([{"model": "star", "role": "coder", "successes": 95, "trials": 100, "harness": "swe-bench", "reported_by": "vendor", "source": "https://example.test"}]),
        encoding="utf-8",
    )
    v = models_view(tmp_path, bench(tmp_path, trials("sel", 27, 35)), {"coder": "sel"})
    coder = next(r for r in v["roles"] if r["role"] == "coder")
    assert coder["best_claim"]["model"] == "star" and coder["best_claim"]["reported_by"] == "vendor"
    assert coder["best_claim"]["note"] == "https://example.test"
    assert any("never measured here" in x for x in coder["incongruities"])


def test_broken_claims_file_and_bad_rows_are_ignored(tmp_path):
    (tmp_path / "model_claims.json").write_text("not json", encoding="utf-8")
    assert load_claims(tmp_path) == []
    (tmp_path / "model_claims.json").write_text(json.dumps([{"model": "a"}, {"model": "b", "role": "coder", "successes": 1, "trials": 2}]), encoding="utf-8")
    assert [c.model for c in load_claims(tmp_path)] == ["b"]


def test_per_model_page_lists_each_role_with_its_interval(tmp_path):
    v = models_view(tmp_path, bench(tmp_path, trials("a", 27, 35)), {"coder": "a"})
    a = next(m for m in v["models"] if m["model"] == "a")
    row = a["by_role"][0]
    assert row["role"] == "coder" and row["trials"] == 35 and 0.6 < row["low"] < row["rate"] < row["high"] < 0.9


def test_extra_results_can_be_added_by_the_caller(tmp_path):
    extra = [Result("prod", "planner", "local_production", 3, 12)]
    v = models_view(tmp_path, None, {"planner": "prod"}, extra=extra)
    planner = next(r for r in v["roles"] if r["role"] == "planner")
    assert planner["selected_local"]["trials"] == 12 and planner["selected_local"]["low_sample"] is True


def test_bench_files_take_the_platforms_own_file_first_then_the_legacy_one(tmp_path):
    from usine.evidence.view import BENCH_FILE, bench_files

    own = tmp_path / "home" / "repos" / "p1" / "memoire" / "_banc" / "resultats.jsonl"
    own.parent.mkdir(parents=True)
    own.write_text("{}\n", encoding="utf-8")
    root = tmp_path / "repo"
    legacy = root / BENCH_FILE
    legacy.parent.mkdir(parents=True)
    legacy.write_text("{}\n", encoding="utf-8")
    assert bench_files(tmp_path / "home", [root], ["p1"]) == [own, legacy]
    assert bench_files(tmp_path / "home", [None, tmp_path / "nowhere"], ["p2"]) == []


def test_a_trial_present_in_two_result_files_is_counted_once(tmp_path):
    from usine.evidence.bench_import import load_bench_many

    row = {"t": "2026-12-10 21:53:48", "ticket": "U180", "essai": 2, "modele": "m", "ok": True}
    other = {"t": "2026-12-12 01:41:07", "ticket": "U180", "essai": 1, "modele": "m", "ok": False}
    a = tmp_path / "a.jsonl"
    a.write_text(json.dumps(row) + "\n" + json.dumps(other) + "\n", encoding="utf-8")
    b = tmp_path / "b.jsonl"
    b.write_text(json.dumps(row) + "\n", encoding="utf-8")
    (r,) = load_bench_many([a, b])
    assert (r.successes, r.trials) == (1, 2)


def test_rows_without_a_time_or_a_ticket_are_never_taken_for_duplicates(tmp_path):
    from usine.evidence.bench_import import load_bench_many

    f = tmp_path / "a.jsonl"
    f.write_text("\n".join(json.dumps({"modele": "m", "ok": i < 3}) for i in range(5)) + "\n", encoding="utf-8")
    (r,) = load_bench_many([f])
    assert (r.successes, r.trials) == (3, 5)
