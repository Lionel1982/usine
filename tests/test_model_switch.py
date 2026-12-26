"""Tests of usine.model_switch: one line changes, everything else stays byte for byte, a bad result is never written."""

import pytest

from usine import model_switch as S

TOML = '''# Usine configuration. Every path may be relative to this file's folder.

[resources]
cpu_slots = 4

[models]                 # which local model plays which role for the built-in components
planner = "qwen3-coder:30b"
coder = "qwen3-coder:30b"
writer = "qwen3-coder:30b"


# [[projects]]
# id = "commented"

[[projects]]
id = "studio"
name = "Creation Studio"
root = "<WORKDIR>"
[projects.settings.repo]
branche_prefixe = "usine/"
dev_modeles = ["gpt-oss:20b", "qwen3-coder:30b"]   # keep this comment
redacteur_modele = "qwen3-coder:30b"   # keep this one too

[[projects]]
id = "regnes"
name = "Regnes"
root = "<WORKDIR>"
[projects.settings.repo]
boucle_partagee = true
'''


@pytest.fixture
def toml_file(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_text(TOML, encoding="utf-8", newline="")
    return p


def lines_changed(a: str, b: str) -> list[str]:
    """Lines that exist in `b` and not in `a` (a real diff, not a position-by-position comparison: an inserted line shifts the rest)."""
    import difflib

    return [x[1:] for x in difflib.ndiff(a.splitlines(), b.splitlines()) if x.startswith("+ ")]


def lines_removed(a: str, b: str) -> list[str]:
    import difflib

    return [x[2:] for x in difflib.ndiff(a.splitlines(), b.splitlines()) if x.startswith("- ")]


def test_planner_switch_keeps_every_other_line_and_comment_byte_for_byte(toml_file):
    S.apply_switch(toml_file, "planner", "gpt-oss:20b")
    new = toml_file.read_text(encoding="utf-8")
    assert lines_removed(TOML, new) == ['planner = "qwen3-coder:30b"']  # the only line that disappears
    added = lines_changed(TOML, new)
    assert 'planner = "gpt-oss:20b"' in [x.strip() for x in added]
    assert all(('planificateur_modele = "gpt-oss:20b"' in x) or x.strip() == 'planner = "gpt-oss:20b"' for x in added)
    assert "# keep this comment" in new and "# keep this one too" in new and "# Usine configuration" in new


def test_switch_returns_what_changed_and_keeps_a_backup(toml_file):
    r = S.apply_switch(toml_file, "writer", "gpt-oss:20b")
    assert r["changed"]["models.writer"] == ("qwen3-coder:30b", "gpt-oss:20b")
    assert open(r["backup"], encoding="utf-8").read() == TOML


def test_writer_switch_writes_the_key_the_ticket_loop_reads_in_every_loop_project(toml_file):
    r = S.apply_switch(toml_file, "writer", "gpt-oss:20b")
    keys = S.current(toml_file)["loop_keys"]
    assert keys["studio"]["redacteur_modele"] == "gpt-oss:20b" and keys["regnes"]["redacteur_modele"] == "gpt-oss:20b"
    assert r["changed"]["studio.redacteur_modele"] == ("qwen3-coder:30b", "gpt-oss:20b")
    assert "# keep this one too" in toml_file.read_text(encoding="utf-8")


def test_planner_switch_writes_planificateur_modele_for_the_loop(toml_file):
    S.apply_switch(toml_file, "planner", "gpt-oss:20b")
    assert S.current(toml_file)["loop_keys"]["regnes"]["planificateur_modele"] == "gpt-oss:20b"


def test_architect_is_switchable_and_only_the_loop_reads_it(toml_file):
    r = S.apply_switch(toml_file, "architect", "gpt-oss:20b")
    assert "models.architect" not in r["changed"] and "architect" not in S.current(toml_file)["models"]
    assert S.current(toml_file)["loop_keys"]["studio"]["architecte_modele"] == "gpt-oss:20b"


def test_coder_switch_puts_the_model_first_in_the_loop_sequence_and_the_developer_list(toml_file):
    r = S.apply_switch(toml_file, "coder", "qwen3.8-27b-q3km")
    cur = S.current(toml_file)
    assert cur["models"]["coder"] == "qwen3.8-27b-q3km"
    assert cur["developer_models"]["studio"] == ["qwen3.8-27b-q3km", "gpt-oss:20b", "qwen3-coder:30b"]
    assert cur["sequences"]["studio"] == [["qwen3.8-27b-q3km", 4], ["qwen3-coder:30b", 2]]
    assert "studio.sequence_dev" in r["changed"]
    assert "# keep this comment" in toml_file.read_text(encoding="utf-8")


def test_coder_switch_adds_the_list_and_the_sequence_to_a_loop_that_had_none(toml_file):
    S.apply_switch(toml_file, "coder", "gpt-oss:20b")
    cur = S.current(toml_file)
    assert cur["developer_models"]["regnes"] == ["gpt-oss:20b"]
    assert cur["sequences"]["regnes"] == [["gpt-oss:20b", 4], ["qwen3-coder:30b", 2]]


def test_switching_to_the_model_already_in_place_changes_nothing_and_writes_no_backup(toml_file):
    S.apply_switch(toml_file, "planner", "gpt-oss:20b")
    before = toml_file.read_text(encoding="utf-8")
    n_files = len(list(toml_file.parent.iterdir()))
    r = S.apply_switch(toml_file, "planner", "gpt-oss:20b")
    assert r == {"changed": {}, "backup": None}
    assert toml_file.read_text(encoding="utf-8") == before
    assert len(list(toml_file.parent.iterdir())) == n_files


def test_a_model_already_in_the_fallback_list_is_moved_not_duplicated(toml_file):
    S.apply_switch(toml_file, "coder", "qwen3-coder:30b")
    assert S.current(toml_file)["developer_models"]["studio"] == ["qwen3-coder:30b", "gpt-oss:20b"]
    seq = S.current(toml_file)["sequences"]["studio"]
    assert seq[0][0] == "qwen3-coder:30b" and sum(n for _, n in seq) == 6


def test_unknown_model_is_refused_when_a_known_list_is_given(toml_file):
    with pytest.raises(S.SwitchError, match="neither installed"):
        S.apply_switch(toml_file, "planner", "ghost:1b", known={"gpt-oss:20b"})
    assert toml_file.read_text(encoding="utf-8") == TOML


@pytest.mark.parametrize("bad", ["", "a b", 'x"y', "x\ny", "../evil", "a" * 300, "-lead"])
def test_invalid_model_names_are_refused(toml_file, bad):
    with pytest.raises(S.SwitchError):
        S.apply_switch(toml_file, "planner", bad)
    assert toml_file.read_text(encoding="utf-8") == TOML


def test_only_known_roles_can_be_switched(toml_file):
    with pytest.raises(S.SwitchError, match="cannot be switched"):
        S.apply_switch(toml_file, "projects", "gpt-oss:20b")


def test_crlf_files_keep_their_line_endings(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_bytes(TOML.replace("\n", "\r\n").encode("utf-8"))
    S.apply_switch(p, "planner", "gpt-oss:20b")
    raw = p.read_bytes()
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_a_missing_role_line_is_added_inside_models(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_text('[models]\nplanner = "a"\n\n[web]\nport = 1\n', encoding="utf-8")
    S.apply_switch(p, "writer", "b")
    cur = S.current(p)
    assert cur["models"] == {"planner": "a", "writer": "b"} and tomllib_ok(p)


def test_a_file_without_a_models_section_gets_one(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_text('[web]\nport = 1\n', encoding="utf-8")
    S.apply_switch(p, "planner", "a")
    assert S.current(p)["models"] == {"planner": "a"}


def test_bom_is_accepted_on_read(tmp_path):
    p = tmp_path / "usine.toml"
    p.write_bytes(b"\xef\xbb\xbf" + TOML.encode("utf-8"))
    S.apply_switch(p, "planner", "gpt-oss:20b")
    assert S.current(p)["models"]["planner"] == "gpt-oss:20b"


def test_result_that_would_not_parse_is_never_written(toml_file, monkeypatch):
    monkeypatch.setattr(S, "_set_models_line", lambda text, nl, role, model: text + "\nthis is [not toml")
    with pytest.raises(S.SwitchError, match="would not be valid"):
        S.apply_switch(toml_file, "planner", "gpt-oss:20b")
    assert toml_file.read_text(encoding="utf-8") == TOML
    assert not (toml_file.parent / "usine.toml.tmp").exists()


def test_unknown_project_in_the_selection_is_reported(toml_file):
    with pytest.raises(S.SwitchError, match="not found"):
        S.apply_switch(toml_file, "coder", "x", projects=["ghost"])


def tomllib_ok(p):
    import tomllib

    tomllib.loads(p.read_text(encoding="utf-8"))
    return True


@pytest.mark.parametrize(
    "old, model",
    [
        (None, "qwen3.8-27b-q3km"),
        (None, "gpt-oss:20b"),
        (None, "qwen3-coder:30b"),
        ([["qwen3.8-27b-q3km", 6]], "gpt-oss:20b"),
        ([["a", 3], ["b", 2], ["c", 1]], "z"),
        ([["a", 3], ["b", 2], ["c", 1]], "c"),
        (["x", 5, None], "m"),
    ],
)
def test_next_sequence_never_changes_the_total_number_of_attempts(old, model):
    base = [x for x in (old or S.DEFAULT_SEQUENCE) if isinstance(x, list)] or S.DEFAULT_SEQUENCE
    out = S.next_sequence(old, model)
    assert out[0][0] == model and sum(n for _, n in out) == sum(n for _, n in base)


def test_next_sequence_keeps_a_fallback_when_there_is_one():
    assert S.next_sequence(None, "qwen3.8-27b-q3km") == [["qwen3.8-27b-q3km", 4], ["qwen3-coder:30b", 2]]
    assert S.next_sequence([["qwen3.8-27b-q3km", 6]], "gpt-oss:20b") == [["gpt-oss:20b", 4], ["qwen3-coder:30b", 2]]


def test_choosing_the_second_model_of_the_default_leaves_a_single_slot():
    assert S.next_sequence(None, "qwen3-coder:30b") == [["qwen3-coder:30b", 6]]
