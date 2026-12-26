"""11/12 (U210, U198 : analyses demandées par the owner) : imports relatifs faux et fichiers temporaires écrits dans le dépôt
par les tests du rédacteur. Cas réels rejoués sans IA."""

from usine.quality import checks as FB

U210 = (
    "import fs from 'node:fs';\n"
    "import { importerJsx, rendre } from '../outils_jsx.mjs';\n"
    "const { OngletReferencesVisuelles } = await importerJsx('src/espaces/OngletReferencesVisuelles.jsx');\n"
)


def _depot(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "outils_jsx.mjs").write_text("export async function importerJsx() {}\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.js").write_text("export const a = 1\n", encoding="utf-8")
    return str(tmp_path)


def test_u210_import_outils_jsx_corrige(tmp_path):
    d = _depot(tmp_path)
    tx, manquants = FB.fix_test_relative_imports("tests/sous_ticket_ref_vis_1.mjs", U210, ["src/espaces/OngletReferencesVisuelles.jsx"], d)
    assert "from './outils_jsx.mjs'" in tx
    assert manquants == []


def test_import_bon_inchange(tmp_path):
    d = _depot(tmp_path)
    src = "import { importerJsx } from './outils_jsx.mjs';\nimport { a } from '../src/a.js';\n"
    assert FB.fix_test_relative_imports("tests/x.mjs", src, [], d) == (src, [])


def test_fichier_du_ticket_pas_encore_ecrit_accepte(tmp_path):
    d = _depot(tmp_path)
    src = "import { b } from '../src/b.js';\nconst m = await import('../src/c.js');\n"
    assert FB.fix_test_relative_imports("tests/x.mjs", src, ["src/b.js", "src/c.js"], d) == (src, [])


def test_mauvais_dossier_du_fichier_du_ticket_corrige(tmp_path):
    d = _depot(tmp_path)
    tx, manquants = FB.fix_test_relative_imports("tests/x.mjs", "import { b } from '../b.js';\n", ["src/espaces/b.js"], d)
    assert "from '../src/espaces/b.js'" in tx and manquants == []


def test_import_introuvable_signale(tmp_path):
    d = _depot(tmp_path)
    _, manquants = FB.fix_test_relative_imports("tests/x.mjs", "import { z } from '../lib/zzz.js';\n", ["src/b.js"], d)
    assert manquants == ["../lib/zzz.js"]


def test_u198_ecriture_dans_le_depot_refusee():
    src = "const tmp1 = path.join(racine, 'tests', 'tmpfile1.txt');\nfs.writeFileSync(tmp1, 'abcde');\n"
    assert "os.tmpdir" in FB.test_writes_in_repo(src)


def test_lecture_seule_acceptee():
    assert FB.test_writes_in_repo("const s = fs.readFileSync(new URL('./fixtures/a.json', import.meta.url));") == ""
