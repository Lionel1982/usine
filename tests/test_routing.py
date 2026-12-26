"""Routing by task category (13/12): the table written by the old factory has French column names, the platform's English ones. Reading
used to fail on the first and routing silently did nothing for the Studio. Every test uses a throwaway database."""

import sqlite3

import pytest

from usine import routing as R

ENGLISH = (
    "CREATE TABLE model_performance (category TEXT, model TEXT, attempts INTEGER, successes INTEGER, rate REAL, mean_s INTEGER, "
    "since TEXT, updated TEXT, PRIMARY KEY (category, model))"
)
FRENCH = (
    "CREATE TABLE model_performance (categorie TEXT, modele TEXT, essais INTEGER, reussites INTEGER, taux REAL, duree_moy_s INTEGER, "
    "depuis TEXT, maj TEXT, PRIMARY KEY (categorie, modele))"
)
ROWS = [
    ("ui", "gpt-oss:20b", 293, 75, 0.256, 169, "2026-11-28", "2026-12-12"),
    ("ui", "qwen3-coder:30b", 39, 2, 0.051, 348, "2026-11-28", "2026-12-12"),
    ("js", "gpt-oss:20b", 179, 28, 0.156, 440, "2026-11-28", "2026-12-12"),
    ("js", "qwen3-coder:30b", 15, 4, 0.267, 496, "2026-11-28", "2026-12-12"),
]


def _db(tmp_path, schema, rows=ROWS):
    p = tmp_path / "usine.db"
    cx = sqlite3.connect(p)
    cx.execute(schema)
    cx.executemany("INSERT INTO model_performance VALUES (?,?,?,?,?,?,?,?)", rows)
    cx.commit()
    cx.close()
    return p


@pytest.mark.parametrize("schema", [ENGLISH, FRENCH], ids=["english", "french"])
def test_table_reads_either_schema(tmp_path, schema):
    rows = R.table(_db(tmp_path, schema))
    assert len(rows) == 4 and rows[0][:2] == ("js", "qwen3-coder:30b")  # per category, best rate first
    assert {r[1] for r in rows} == {"gpt-oss:20b", "qwen3-coder:30b"}


@pytest.mark.parametrize("schema", [ENGLISH, FRENCH], ids=["english", "french"])
def test_choose_prefers_a_clearly_better_model_on_either_schema(tmp_path, schema):
    db = _db(tmp_path, schema)
    # js: qwen3-coder 26.7 % on 15 attempts against 15.6 % on 179 for the default: gap 11 points < margin 15 -> no change
    assert R.choose("js", ["gpt-oss:20b", "qwen3-coder:30b"], "gpt-oss:20b", db) is None
    assert R.choose("js", ["gpt-oss:20b", "qwen3-coder:30b"], "gpt-oss:20b", db, margin=0.10) == "qwen3-coder:30b"


@pytest.mark.parametrize("schema", [ENGLISH, FRENCH], ids=["english", "french"])
def test_choose_never_prefers_a_model_measured_on_too_few_attempts(tmp_path, schema):
    db = _db(tmp_path, schema)
    assert R.choose("js", ["gpt-oss:20b", "qwen3-coder:30b"], "gpt-oss:20b", db, min_attempts=20, margin=0.01) is None


def test_the_default_model_must_itself_be_measured(tmp_path):
    assert R.choose("ui", ["gpt-oss:20b", "qwen3-coder:30b"], "qwen3.8-27b-q3km", _db(tmp_path, FRENCH)) is None


def test_a_missing_database_or_table_is_not_an_error(tmp_path):
    assert R.table(tmp_path / "absent.db") == []
    assert R.choose("ui", ["a"], "a", tmp_path / "absent.db") is None


def test_record_still_writes_the_french_table_by_position_and_read_back_matches(tmp_path):
    db = _db(tmp_path, FRENCH, rows=[])
    R.record({("ui", "m"): [10, 4, 1000]}, "2026-12-13", db)
    assert R.table(db) == [("ui", "m", 10, 4, 0.4, 100)]


def test_a_failure_to_read_does_not_hide_that_it_failed_in_choose_only(tmp_path):
    p = tmp_path / "usine.db"
    p.write_bytes(b"not a database at all, just text\n" * 20)
    assert R.choose("ui", ["a"], "a", p) is None  # choose keeps its "never raises" contract
    with pytest.raises(sqlite3.DatabaseError):
        R.table(p)  # but reading the table now reports a real failure instead of hiding it
