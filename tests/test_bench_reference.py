"""Reference bench, pure part (13/12): case file, the tests that touch a ticket, the second verdict, the report.
No git, no model, no GPU: the trials themselves are exercised on the real repository, not here."""

import json

import pytest

from usine.repo import bench_reference as BR


def _cases(tmp_path, cases):
    p = tmp_path / "cas.json"
    p.write_text(json.dumps({"cas": cases}), encoding="utf-8")
    return p


def test_load_cases_returns_ticket_to_delivery_commit(tmp_path):
    p = _cases(tmp_path, [{"ticket": "U34", "commit_livraison": "f35a960"}, {"ticket": "U54", "commit_livraison": "a924844"}])
    assert BR.load_cases(p) == {"U34": "f35a960", "U54": "a924844"}


def test_a_file_without_cases_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no case"):
        BR.load_cases(_cases(tmp_path, []))


def test_a_case_without_a_delivery_commit_is_refused_rather_than_skipped(tmp_path):
    with pytest.raises(ValueError, match="no delivery commit"):
        BR.load_cases(_cases(tmp_path, [{"ticket": "U34"}]))


def test_tests_touching_finds_imports_by_file_name_only():
    src = {
        "tests/a.mjs": "import { x } from '../src/espaces/ReglagesWorkflows.jsx';",
        "tests/b.mjs": "import { y } from '../src/autre.js';",
        "tests/c.mjs": "const t = 'ReglagesWorkflows';",
    }
    assert BR.tests_touching(src, ["src/espaces/ReglagesWorkflows.jsx"]) == ["tests/a.mjs", "tests/c.mjs"]


def test_wildcard_files_do_not_match_everything():
    assert BR.import_stems(["src/*.js", "src/a.js"]) == ["a"]


def test_a_small_case_is_never_narrowed():
    tests = [f"tests/t{i}.mjs" for i in range(5)]
    assert BR.narrow_tests(tests, "anything") == tests


def test_a_large_case_is_narrowed_by_the_tickets_own_words():
    tests = [f"tests/t{i}.mjs" for i in range(30)] + ["tests/backlog_api.mjs", "tests/backlog_lock.mjs"]
    out = BR.narrow_tests(tests, "E082-2 Brancher /api/backlog dans server.js", limit=25)
    assert out == ["tests/backlog_api.mjs", "tests/backlog_lock.mjs"]


def test_a_large_case_with_no_matching_word_is_cut_not_dropped():
    tests = [f"tests/t{i}.mjs" for i in range(40)]
    assert len(BR.narrow_tests(tests, "zzzz", limit=25)) == 25


def test_regression_verdict_flags_a_test_that_was_green_and_turned_red():
    v = BR.regression_verdict({"a": True, "b": True, "c": False}, {"a": True, "b": False, "c": False})
    assert v["ok"] is False and v["broken"] == ["b"]


def test_a_test_red_before_and_after_is_not_blamed_on_the_model():
    v = BR.regression_verdict({"a": True, "c": False}, {"a": True, "c": False})
    assert v["ok"] is True and v["broken"] == []


def test_a_test_that_vanished_counts_as_broken():
    assert BR.regression_verdict({"a": True}, {})["broken"] == ["a"]


def _row(model, ticket, a, b, broken=()):
    return {"modele": model, "ticket": ticket, "essai": 1, "ok_ticket": a, "ok_regression": b, "casses": list(broken), "duree_s": 60}


def test_summary_counts_each_verdict_and_lists_the_disagreements():
    rows = [_row("m", "U1", True, True), _row("m", "U2", True, False, ["tests/x.mjs"]), _row("m", "U3", False, False)]
    s = BR.summarize(rows)["m"]
    assert (s["trials"], s["ok_ticket"], s["ok_regression"], s["ok_both"]) == (3, 2, 1, 1)
    assert s["disagree"] == [{"ticket": "U2", "essai": 1, "ok_ticket": True, "ok_regression": False, "broken": ["tests/x.mjs"]}]


def test_wilson_interval_is_wide_for_few_trials_and_empty_is_unknown():
    assert BR.wilson(0, 0) == (0.0, 1.0)
    lo, hi = BR.wilson(7, 9)
    assert 0.4 < lo < 0.6 and 0.9 < hi <= 1.0


def test_report_says_overlapping_intervals_do_not_separate_models():
    rows = [_row("a", f"U{i}", i < 7, i < 7) for i in range(9)] + [_row("b", f"U{i}", i < 5, i < 5) for i in range(9)]
    text = BR.report(rows, {"n_cases": 9, "graine": 1, "empreinte_des_strates": "abc"})
    assert "do not separate two models" in text and "seed 1" in text and "| a | 9 |" in text


def test_report_names_where_the_verdicts_disagree():
    rows = [_row("m", "U2", True, False, ["tests/x.mjs"])]
    text = BR.report(rows)
    assert "U2" in text and "breaks tests/x.mjs" in text


def test_an_empty_report_says_so():
    assert "No trial" in BR.report([])
