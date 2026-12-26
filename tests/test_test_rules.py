"""Test rules added on 13/12: a test that only checks existence, and a node test that imports a DOM-touching UI file or a name
that is not exported. The cases are the real tests written by the local model that night (R04, R13, R27, R28, R29)."""

from usine.quality import checks as C

R28 = """import { test, assert, fin } from './_outils_test.mjs';
import { SPECIALS } from '../src/cards.js';
const s = SPECIALS.find(c => c.id === 'sauvetage');
assert(s !== undefined, 'La carte sauvetage doit exister');
assert(s.icon === '🦸', 'icone');
fin('t.mjs');"""

R13 = """import { lancerPartieBot } from '../src/bal.js';
const result = lancerPartieBot({}, 2, 12345);
test('existe', () => assert(typeof lancerPartieBot === 'function'));
test('retourne un objet', () => assert(typeof result === 'object' && result !== null));
fin('t.mjs');"""

PLAYS = """import { createGame, applyAction } from '../src/engine.js';
const s = createGame({ players: ['a', 'b'] });
const before = s.players[0].points;
const after = applyAction(s, { type: 'play', cards: [] });
assert(after.players[0].points === before + 3, 'la combinaison rapporte 3 points');
assert(after.log.length > 0, 'le journal est rempli');"""


def test_existence_only_is_refused():
    assert C.existence_only_test(R28)
    assert C.existence_only_test(R13)


def test_one_assertion_on_a_computed_value_is_enough_to_accept():
    assert C.existence_only_test(PLAYS) == ""
    mixed = R28 + "\nassert(computeCost(s) === 12 + extra, 'cost');"
    assert C.existence_only_test(mixed) == ""
    assert C.existence_only_test("assert(f(a) === g(b), 'x');") == ""


def test_a_constant_after_a_call_to_the_project_code_is_accepted():
    t = (
        "import { createGame, applyAction } from '../src/engine.js';\n"
        "const s = createGame({ players: ['a', 'b'] });\n"
        "const a = applyAction(s, { type: 'play' });\n"
        "assert(a.players[0].points === 3, 'points');"
    )
    assert C.existence_only_test(t) == ""


def test_a_type_check_never_counts_as_proof_even_after_a_call():
    t = (
        "import { lancer } from '../src/bal.js';\n"
        "const r = lancer({}, 2, 1);\n"
        "assert(typeof lancer === 'function', 'x');\n"
        "assert(typeof r === 'object', 'y');"
    )
    assert C.existence_only_test(t)


def test_a_test_without_any_assertion_is_not_this_rules_business():
    assert C.existence_only_test("console.log('hello')") == ""
    assert C.existence_only_test("") == ""


def test_the_message_tells_the_model_what_to_do():
    msg = C.existence_only_test(R28)
    assert "JOUER" in msg and "VALEUR" in msg


def _tree(tmp_path, ui_src, engine_src="export function createGame() { return {}; }\n"):
    (tmp_path / "pkg" / "ui").mkdir(parents=True)
    (tmp_path / "pkg" / "src").mkdir()
    (tmp_path / "pkg" / "tests").mkdir()
    (tmp_path / "pkg" / "ui" / "app.js").write_text(ui_src, encoding="utf-8")
    (tmp_path / "pkg" / "src" / "engine.js").write_text(engine_src, encoding="utf-8")
    return str(tmp_path)


UI_WITH_DOM = "const app = document.getElementById('app');\nfunction scard(c) { return c.id; }\n"
UI_PURE = "export function scard(c) { return c.id; }\n"


def test_importing_a_ui_file_that_touches_the_dom_and_exports_nothing_is_refused(tmp_path):
    d = _tree(tmp_path, UI_WITH_DOM)
    t = "const { scard } = await import('../ui/app.js');\nassert(scard({id: 1}) === 1);"
    t_static = "import { scard } from '../ui/app.js';\nassert(scard({id: 1}) === 1);"
    assert C.dom_or_unexported_import("pkg/tests/t.mjs", t, d)
    assert C.dom_or_unexported_import("pkg/tests/t.mjs", t_static, d)


def test_a_ui_file_that_exports_and_has_no_dom_at_load_is_accepted(tmp_path):
    d = _tree(tmp_path, UI_PURE)
    t = "import { scard } from '../ui/app.js';\nassert(scard({id: 1}) === 1);"
    assert C.dom_or_unexported_import("pkg/tests/t.mjs", t, d) == ""


def test_importing_a_name_the_file_does_not_export_is_refused(tmp_path):
    d = _tree(tmp_path, UI_PURE)
    t = "import { createGame, startGame } from '../src/engine.js';\nassert(startGame);"
    msg = C.dom_or_unexported_import("pkg/tests/t.mjs", t, d)
    assert "startGame" in msg and "createGame" not in msg


def test_a_test_that_brings_its_own_dom_is_left_alone(tmp_path):
    d = _tree(tmp_path, UI_WITH_DOM)
    t = "import { JSDOM } from 'jsdom';\nconst { scard } = await import('../ui/app.js');"
    assert C.dom_or_unexported_import("pkg/tests/t.mjs", t, d) == ""


def test_python_tests_and_missing_files_are_ignored(tmp_path):
    d = _tree(tmp_path, UI_WITH_DOM)
    assert C.dom_or_unexported_import("pkg/tests/t.py", "import x", d) == ""
    assert C.dom_or_unexported_import("pkg/tests/t.mjs", "import { a } from '../src/missing.js';", d) == ""
    assert C.dom_or_unexported_import("pkg/tests/t.mjs", "import { a } from 'node:assert';", d) == ""
