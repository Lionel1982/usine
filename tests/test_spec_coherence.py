"""Spec coherence (13/12): a spec that contradicts its own files is refused when the ticket is written, not after three attempts.
The cases are the real ones: U232 (asks for src/ui/theme.js, the ticket only holds Backlog.jsx), U238 (reads a file inside a component)."""

from usine.quality.checks import python_imported_by_node_test as PYT
from usine.quality.checks import spec_inconsistencies as S

BROWSER = ("src/",)
U232 = (
    "1. Dans src/espaces/Backlog.jsx, supprime les imports `node:fs` et `node:path`.\n"
    "2. Déplace les fonctions `identifierStyles()` dans un nouveau module serveur : crée ou utilise `src/ui/theme.js`.\n"
    "4. Dans `src/espaces/Backlog.jsx` :\n   - Importe `identifierStyles` depuis `../ui/theme.js`.\n"
)
U238 = (
    "1. Dans src/espaces/Backlog.jsx, ajoute une fonction nommée `identifierStyles()` qui lit le fichier `src/ui/theme.css`.\n"
    "2. Exporte cette fonction.\n"
)


def test_u232_creates_a_file_outside_the_ticket():
    r = S(U232, ["src/espaces/Backlog.jsx"], "", BROWSER)
    assert len(r) == 1 and "src/ui/theme.js" in r[0]


def test_u232_passes_once_the_file_is_in_the_ticket():
    assert S(U232, ["src/espaces/Backlog.jsx", "src/ui/theme.js"], "", BROWSER) == []


def test_u238_reads_the_disk_inside_a_browser_file():
    r = S(U238, ["src/espaces/Backlog.jsx"], "", BROWSER)
    assert len(r) == 1 and "LIRE" in r[0] and "src/ui/theme.css" in r[0]


def test_reading_a_file_in_a_server_module_is_fine():
    assert S("1. Dans server.js, ajoute `lireStyles()` qui lit le fichier `src/ui/theme.css`.", ["server.js"], "", BROWSER) == []


def test_the_ticket_own_test_may_be_created():
    spec = "2. Créer le test tests/regnes_en_ligne_config.mjs qui importe les fonctions."
    assert S(spec, ["regnes-deck/src/en_ligne/config.js"], "tests/regnes_en_ligne_config.mjs", BROWSER) == []


def test_a_second_file_of_the_same_name_in_tests_is_refused():
    r = S("4. Créez le fichier `tests/gpu_bail.js` dans le répertoire `tests`.", ["gpu_bail.js"], "tests/gpu_bail_part1.mjs", ())
    assert len(r) == 1 and "tests/gpu_bail.js" in r[0]


def test_the_short_name_of_the_ticket_file_is_the_same_file():
    assert S("Créer le module `fl2v.py` qui expose charger_modele.", ["projets/anim/fl2v.py"], "", ()) == []


def test_a_prohibition_is_not_a_creation():
    assert S("- Ne pas créer de fichiers supplémentaires (src/ui/effets.js).", ["src/rituels.js"], "", BROWSER) == []


def test_an_import_written_in_the_spec_is_not_a_creation():
    assert S("Crée la fonction qui importe depuis ./defaults.js le tableau.", ["src/config/validate.js"], "", BROWSER) == []


def test_plan_and_test_lines_are_ignored():
    spec = "Increment 1 du plan E045 (2e lot, agents/usine/plans/E082.md).\nTest : `tests/ui_creer.mjs`\nFichiers : `src/a.js`"
    assert S(spec, ["src/a.js"], "tests/ui_creer.mjs", BROWSER) == []


def test_a_jsx_file_is_a_browser_file_even_outside_the_declared_folders():
    r = S("Ajoute `f()` qui lit le fichier `data/x.json`.", ["widgets/Carte.jsx"], "", ())
    assert len(r) == 1


def test_only_the_first_path_after_the_verb_counts():
    spec = "Créer src/Mobile.jsx : la page /mobile (PWA déjà en place : public/sw.js)."
    assert S(spec, ["src/Mobile.jsx"], "", ()) == []


def test_empty_spec_and_no_files_do_not_crash():
    assert S("", [], "", ()) == []
    assert S("Crée `a/b.js`.", [], "", ()) != []


def test_a_test_or_plan_line_that_names_a_new_file_is_not_a_creation_order():
    # « Test : tests/x.mjs » and « Increment N du plan » only NAME files; the creation verb of the same line is not an order
    spec = "Test : créer `tests/ui_nouveau.mjs` pour le plan.\nFichiers : créer `src/autre.js`\nIncrement 1 : crée agents/usine/plans/E1.md"
    assert S(spec, ["src/a.js"], "", BROWSER) == []


# --- fs in a browser file written in the spec itself (U197, U198) -----------------------------------------------------------------

def test_a_spec_that_writes_import_fs_in_a_screen_file_is_refused():
    spec = "Dans src/espaces/bibliotheque_logique.js, on ajoute l'import fs, la fonction tailleFichier qui retourne fs.statSync(f).size."
    r = S(spec, ["src/espaces/bibliotheque_logique.js"], "", BROWSER)
    assert len(r) == 1 and "module Node" in r[0]


def test_import_of_node_fs_with_quotes_is_refused():
    r = S("1. Ajoute `import fs from 'node:fs';` en haut du fichier.", ["src/espaces/X.js"], "", BROWSER)
    assert len(r) == 1 and "module Node" in r[0]


def test_fs_in_a_server_module_is_fine():
    assert S("Dans server.js, ajoute `import fs from 'node:fs'` et fs.statSync(f).size.", ["server.js"], "", BROWSER) == []


def test_the_word_fs_inside_another_word_is_not_node_fs():
    assert S("Ajoute `etfs.length` et un tableau lfs.map(x => x) dans src/a.js.", ["src/a.js"], "", BROWSER) == []


def test_the_fs_refusal_and_the_read_refusal_do_not_double():
    spec = "Dans src/espaces/B.jsx, ajoute f() qui lit le fichier `src/ui/theme.css` avec fs.promises.readFile()."
    assert len(S(spec, ["src/espaces/B.jsx"], "", BROWSER)) == 1


# --- a node test that imports Python (U126, U202) -----------------------------------------------------------------------------------

def test_a_mjs_test_that_imports_a_js_twin_of_a_python_file_is_refused():
    t = "import { ajouter_type_rendu } from '../projets/3d/modele_3d.js';\nconsole.log(1);"
    r = PYT("tests/test_type_rendu.mjs", t, ["projets/3d/modele_3d.py"])
    assert "node ne sait pas importer du Python" in r


def test_a_mjs_test_that_imports_a_py_file_is_refused():
    assert PYT("tests/t.mjs", "import x from '../helpers/media.py';", ["helpers/media.py"])


def test_a_mjs_test_that_launches_the_interpreter_is_fine():
    t = "import { spawnSync } from 'node:child_process';\nimport x from '../projets/3d/modele_3d.js';"
    assert PYT("tests/t.mjs", t, ["projets/3d/modele_3d.py"]) == ""


def test_a_python_test_or_a_js_ticket_is_never_refused_by_this_rule():
    assert PYT("projets/3d/test_x.py", "import modele_3d", ["projets/3d/modele_3d.py"]) == ""
    assert PYT("tests/t.mjs", "import { f } from '../src/a.js';", ["src/a.js"]) == ""
    assert PYT("tests/t.mjs", "import { f } from '../src/a.js';", ["src/a.js", "projets/x.py"]) == ""
    assert PYT("tests/t.mjs", "x", []) == ""
