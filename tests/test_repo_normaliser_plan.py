"""12/12: normaliser_plan puts right the mechanical refusals of the plan check (Règnes E071 to E076)."""
import re

from usine.repo import writer as W


class FakeF:
    conf = {
        "test_exemple": "regnes-deck/tests/<nom>.mjs",
        "test_motif": r"regnes-deck/tests/[\w-]+\.mjs",
        "fichiers_interdits": r"^(?!regnes-deck/)|^regnes-deck/(public/|dist/|tests/t\d\d_)|package(-lock)?\.json$",
    }

    def est_test(self, c):
        return bool(re.fullmatch(self.conf["test_motif"], c))

    def interdit(self, c):
        return bool(re.search(self.conf["fichiers_interdits"], c))


def depot(tmp_path):
    (tmp_path / "regnes-deck/tests").mkdir(parents=True)
    (tmp_path / "regnes-deck/src").mkdir(parents=True)
    (tmp_path / "regnes-deck/tests/t04_cartes.mjs").write_text("")
    (tmp_path / "regnes-deck/src/cartes.js").write_text("")
    return str(tmp_path)


PLAN = """## Incrément 1 : Données
Fichiers : `regnes-deck/src/cartes.js`, `regnes-deck/src/neuf.js`
Test : `regnes-deck/tests/t04_cartes.mjs` vérifie X
## Incrément 2 : Bots
Fichiers : `regnes-deck/src/cartes.js`
Test : `tests/bots.mjs` vérifie Y
## Incrément 3 : Doublon
Fichiers : `regnes-deck/src/cartes.js`
Test : `regnes-deck/tests/bots.mjs` vérifie Z
"""


def test_normaliser(tmp_path):
    f, di = FakeF(), depot(tmp_path)
    out = W.normaliser_plan(f, PLAN, di, "E074")
    tests = re.findall(r"Test : `([^`]+)`", out)
    assert len(set(tests)) == 3
    assert all(f.est_test(t) and not f.interdit(t) for t in tests)
    assert "regnes-deck/tests/t04_cartes.mjs" not in tests
    assert "`regnes-deck/src/neuf.js` (nouveau)" in out
    assert "cartes.js` (nouveau)" not in out


def test_idempotent(tmp_path):
    f, di = FakeF(), depot(tmp_path)
    une = W.normaliser_plan(f, PLAN, di, "E074")
    assert W.normaliser_plan(f, une, di, "E074") == une


def test_fichier_interdit_reste_refuse(tmp_path):
    f, di = FakeF(), depot(tmp_path)
    plan = "## Incrément 1 : X\nFichiers : `package.json`\nTest : `regnes-deck/tests/a.mjs` v\n"
    assert "(nouveau)" not in W.normaliser_plan(f, plan, di, "E1")


def test_deja_livre_detecte_option_existante(tmp_path):
    """E130: `maxCopies` was already in defaults.js, the plan still announced adding it."""
    f = FakeF()
    (tmp_path / "regnes-deck/src/config").mkdir(parents=True)
    (tmp_path / "regnes-deck/src/config/defaults.js").write_text("export const D = { maxCopies: null };")
    plan = "## Incrément 1 : X\nFichiers : `regnes-deck/src/config/defaults.js`\n- Ajouter `decksSpeciaux.maxCopies = 2` dans D.\n"
    pb = W.deja_livre(f, plan, str(tmp_path))
    assert len(pb) == 1 and "maxCopies" in pb[0] and "existe déjà" in pb[0]


def test_deja_livre_ignore_fonction_et_option_nouvelle(tmp_path):
    f = FakeF()
    (tmp_path / "regnes-deck/src").mkdir(parents=True)
    (tmp_path / "regnes-deck/src/engine.js").write_text("export function createGame() {}")
    fonction = "## Incrément 1 : X\nFichiers : `regnes-deck/src/engine.js`\n- Dans `createGame`, ajouter `verifierDoublons(a)`.\n"
    nouvelle = "## Incrément 1 : X\nFichiers : `regnes-deck/src/engine.js`\n- Ajouter `decksSpeciaux.zzNouvelleOption = 3`.\n"
    assert W.deja_livre(f, fonction, str(tmp_path)) == []
    assert W.deja_livre(f, nouvelle, str(tmp_path)) == []


def test_test_js_hors_dossier_reecrit_en_mjs(tmp_path):
    """16/12 (retro): several test folders, mixed files: a `.js` test still goes to tests/<name>.mjs."""

    class Studio(FakeF):
        conf = {
            "test_exemple": "tests/<nom>.mjs ou projets/<dossier>/test_<nom>.py",
            "test_motif": r"tests/[\w-]+\.mjs|projets/\w+/test_\w+\.py",
            "fichiers_interdits": r"package(-lock)?\.json$",
        }

    plan = (
        "## Incrément 1 : Cache\n"
        "Fichiers : `projets/comfy/cache.py` (nouveau), `server.js` (nouveau)\n"
        "Test : `projets/comfy/test_cache_workflow.js` vérifie le cache\n"
    )
    f = Studio()
    test = re.findall(r"Test : `([^`]+)`", W.normaliser_plan(f, plan, str(tmp_path), "E005"))[0]
    assert test.startswith("tests/e005_inc1_") and test.endswith(".mjs") and f.est_test(test)


def test_chemins_completes(tmp_path):
    """17/12: `Bibliotheque.jsx` cited as existing was refused while src/espaces/Bibliotheque.jsx is there."""
    listes = ["src/espaces/Bibliotheque.jsx", "agents/_archives/x/Bibliotheque.jsx", "src/Mobile.jsx", "a/index.js", "b/index.js"]
    for x in listes:
        (tmp_path / x).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / x).write_text("")

    class G(FakeF):
        root = str(tmp_path)

        def sh(self, cmd, cwd):
            return 0, "\n".join(listes)

    plan = (
        "Existe : `Bibliotheque.jsx`, `src/espaces/Mobile.jsx`, `index.js`, `Neuf.jsx`\n"
        "## Incrément 1 : X\nFichiers : `Mobile.jsx`, `lib/Bibliotheque.jsx`\nTest : `tests/Mobile.jsx` v\n"
    )
    out = W.completer_chemins(G(), plan, str(tmp_path))
    assert "Existe : `src/espaces/Bibliotheque.jsx`, `src/Mobile.jsx`, `index.js`, `Neuf.jsx`" in out
    assert "Fichiers : `src/Mobile.jsx`, `lib/Bibliotheque.jsx`" in out
    assert "Test : `tests/Mobile.jsx`" in out
    neuf = "## Incrément 1 : X\nFichiers : `Mobile.jsx` (nouveau)\n"
    assert W.completer_chemins(G(), neuf, str(tmp_path)) == neuf
