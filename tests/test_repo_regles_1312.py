"""Rules added by the evening supervision of 13/12. The cases are the real ones of the day (U243 to U249, E173)."""

from pathlib import Path

from usine.quality import checks as C

U244 = """import sys
sys.path.insert(0, 'projets/diagnostic')
import plante as P
assert callable(P.lire_journal_studio), 'lire_journal_studio doit exister'
print('OK')"""

U248 = """import importlib.util, sys
spec = importlib.util.spec_from_file_location('c', 'projets/comfy/cache_workflows.py')
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
c.lister = lambda: [{'nom': 'a'}]
c.mettre_a_jour_cache = lambda: None
try:
    c.verifier_et_mettre_a_jour_cache()
    print('OK')
except Exception as e:
    print(f'ECHEC : {e}')
    sys.exit(1)"""


def test_a_python_test_that_only_checks_callable_is_refused():
    assert "aucune VALEUR" in C.hollow_py_test(U244)


def test_a_python_test_whose_only_proof_is_no_exception_is_refused():
    assert C.hollow_py_test(U248)


def test_type_and_always_true_length_checks_prove_nothing():
    assert C.hollow_py_test("import m\nr = m.f()\nassert isinstance(r, list)\nassert len(r) >= 0\nassert r is not None")


def test_python_tests_that_compare_a_value_are_accepted():
    assert C.hollow_py_test("import m\nassert callable(m.f)\nassert m.f(2) == 4") == ""
    assert C.hollow_py_test("import m, sys\nif m.f(2) != 4:\n    sys.exit(1)") == ""
    assert C.hollow_py_test("import m\nassert m.est_pair(2)") == ""
    assert C.hollow_py_test("import unittest, m\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(m.f())") == ""


def test_a_spec_that_edits_a_file_outside_the_ticket_is_refused():
    spec = (
        "1. Dans projets/comfy/cache_workflows.py, créer la fonction lister_avec_cache().\n"
        "2. Dans workflows.js, modifier setupWorkflows(app, ctx) :\n   - Remplacer l'appel à lister()."
    )
    r = C.spec_inconsistencies(spec, ["projets/comfy/cache_workflows.py"])
    assert len(r) == 1 and "`workflows.js`" in r[0]
    assert C.spec_inconsistencies(spec, ["projets/comfy/cache_workflows.py", "workflows.js"]) == []


def test_a_file_only_cited_or_forbidden_is_not_an_edit_order():
    f = ["src/espaces/Agents.jsx"]
    assert C.spec_inconsistencies("1. Dans Agents.jsx, ajoute l'onglet, comme dans src/espaces/Usine.jsx.", f) == []
    assert C.spec_inconsistencies("Dans server.js, la route /api/x existe déjà : réutilise-la.", f) == []
    assert C.spec_inconsistencies("Ne modifie pas server.js.", f) == []


def test_aider_is_allowed_to_write_in_a_git_ignored_folder():
    src = Path(C.__file__).parents[1] / "repo"
    for name in ("roles.py", "bench.py"):
        assert '"--add-gitignore-files"' in (src / name).read_text(encoding="utf-8"), name
