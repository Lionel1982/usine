"""Test paths in a plan when the project allows several test folders (13/12): the Studio's example is
`tests/<name>.mjs or projets/<folder>/test_<name>.py`, which used to switch every correction off. The planner proposed `tests/jobs.test.mjs`,
`src/Mobile.jsx`, or a Python test that already existed, again and again (58 + 58 + 43 refusals in one day). Throwaway folders only."""

import types

import pytest

from usine.repo import writer as WR

EXAMPLE = "tests/<nom>.mjs ou projets/<dossier>/test_<nom>.py"
SINGLE = "regnes-deck/tests/<nom>.mjs"


def test_all_python_files_give_a_python_test_in_their_own_folder():
    assert WR.test_path_for(["projets/3d/camera_vues.py"], EXAMPLE) == ("projets/3d", ".py")


def test_javascript_or_interface_files_give_an_mjs_test_in_the_plain_folder():
    assert WR.test_path_for(["src/espaces/Bibliotheque.jsx", "src/espaces/bibliotheque_logique.js"], EXAMPLE) == ("tests", ".mjs")


def test_a_mix_of_python_and_javascript_is_left_to_the_model():
    assert WR.test_path_for(["projets/3d/a.py", "src/App.jsx"], EXAMPLE) is None


def test_a_python_file_outside_projets_is_left_to_the_model():
    assert WR.test_path_for(["outils/a.py"], EXAMPLE) is None


def test_nothing_recognisable_or_only_wildcards_is_left_to_the_model():
    assert WR.test_path_for([], EXAMPLE) is None
    assert WR.test_path_for(["src/*.js"], EXAMPLE) is None


def test_an_example_without_a_python_form_never_invents_one():
    assert WR.test_path_for(["a.py"], "tests/<nom>.mjs") is None


def _factory(tmp_path, example, motif=None):
    """A factory with the REAL default pattern of the loop (a laxer one accepted `tests/jobs.test.mjs` and hid the very defect under test)."""
    import re

    from usine.repo.factory import DEFAULT_CONF

    pat = motif or DEFAULT_CONF["test_motif"]
    return types.SimpleNamespace(
        conf={"test_exemple": example, "test_motif": pat, "fichiers_interdits": DEFAULT_CONF["fichiers_interdits"]},
        est_test=lambda c: bool(re.fullmatch(f"(?:{pat})", c)),
        interdit=lambda c: bool(re.search(DEFAULT_CONF["fichiers_interdits"], c)),
    )


@pytest.fixture(autouse=True)
def _conf(monkeypatch):
    monkeypatch.setattr(WR, "C", lambda f, k: f.conf[k])


def _plan(files, test):
    return f"## Incrément 1 : titre simple\nFichiers : {files}\nTest : `{test}`\n- corps\n"


def test_a_wrong_test_path_is_replaced_by_a_valid_one_for_a_javascript_increment(tmp_path):
    f = _factory(tmp_path, EXAMPLE)
    out = WR.normaliser_plan(f, _plan("`src/Mobile.jsx`", "tests/jobs.test.mjs"), str(tmp_path), "E129")
    assert "Test : `tests/e129_inc1_titre_simple.mjs`" in out


def test_a_python_test_that_already_exists_gets_a_new_name_in_the_same_folder(tmp_path):
    (tmp_path / "projets" / "3d").mkdir(parents=True)
    (tmp_path / "projets" / "3d" / "test_camera_vues.py").write_text("x", encoding="utf-8")
    (tmp_path / "projets" / "3d" / "camera_vues.py").write_text("x", encoding="utf-8")
    out = WR.normaliser_plan(_factory(tmp_path, EXAMPLE), _plan("`projets/3d/camera_vues.py`", "projets/3d/test_camera_vues.py"), str(tmp_path), "T034")
    assert "projets/3d/test_t034_inc1_titre_simple.py" in out and "test_camera_vues.py`" not in out.split("Test :")[1]


def test_a_valid_new_test_is_left_alone(tmp_path):
    out = WR.normaliser_plan(_factory(tmp_path, EXAMPLE), _plan("`src/a.js`", "tests/mon_test.mjs"), str(tmp_path), "E1")
    assert "Test : `tests/mon_test.mjs`" in out


def test_an_ambiguous_increment_is_not_touched(tmp_path):
    bad = _plan("`projets/3d/a.py`, `src/App.jsx`", "src/Mobile.jsx")
    assert "Test : `src/Mobile.jsx`" in WR.normaliser_plan(_factory(tmp_path, EXAMPLE), bad, str(tmp_path), "E1")


def test_the_single_folder_behaviour_of_regnes_is_unchanged(tmp_path):
    f = _factory(tmp_path, SINGLE, motif=r"(?:[\w-]+/)*tests/[\w-]+\.mjs")
    out = WR.normaliser_plan(f, _plan("`regnes-deck/src/engine.js`", "foo.mjs"), str(tmp_path), "E139")
    assert "Test : `regnes-deck/tests/foo.mjs`" in out


def test_a_generated_python_test_name_always_satisfies_the_loops_own_pattern(tmp_path):
    f = _factory(tmp_path, EXAMPLE)
    out = WR.normaliser_plan(f, _plan("`projets/3d/camera_vues.py`", "projets/3d/mauvais_nom.py"), str(tmp_path), "T034")
    name = out.split("Test : `")[1].split("`")[0]
    assert f.est_test(name) and name.endswith(".py") and name.rsplit("/", 1)[1].startswith("test_")
