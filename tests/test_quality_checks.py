"""Translation of the old factory's test_lot1, test_p2, test_p3 (suite part), test_rapport, test_pause (watch part),
test_resync, test_lot3 (pure part), test_lot4 (1-4), test_regles_0912 and test_regles_1112.
Parts that exercised usine.py itself (model journal, auditor retry, lint, role sheets) are ported with their lots."""

import os
import stat
import sys
import time

import pytest
from quality_helpers import git_repo, sh, write

from usine.quality import checks as FB

C = {"max_essais": 6, "budget_min": 45, "prolongation_max_essais": 4, "prolongation_max_min": 45}


# --- lot 1 --------------------------------------------------------------------------------------------------------
def test_budget_g4():
    assert FB.budget({"essais": 5, "duree_active_s": 100}, C) is None
    assert "6 essais" in (FB.budget({"essais": 6}, C) or "")
    assert "min" in (FB.budget({"essais": 1, "duree_active_s": 45 * 60}, C) or "")
    assert (
        FB.budget({"essais": 6, "prolongation": {"essais": 2, "justification": "erreur qui change à chaque essai", "par": "Opus"}}, C)
        is None
    )
    assert FB.budget({"essais": 6, "prolongation": {"essais": 2, "par": "Opus"}}, C) is not None  # no justification: refused
    assert FB.budget({"essais": 10, "prolongation": {"essais": 99, "justification": "x", "par": "Opus"}}, C) is not None  # capped at 4


def test_token_budget_p2():
    c = {"max_essais": 6, "budget_min": 45}
    assert FB.budget({"essais": 1, "jetons": 500_000}, c) is None
    assert "jetons" in (FB.budget({"essais": 1, "jetons": 1_300_000}, c) or "")
    assert FB.budget({"essais": 1, "jetons": 9_000_000}, {**c, "budget_jetons": 0}) is None


def test_token_budget_can_be_extended_in_writing_and_capped():
    c = {"max_essais": 6, "budget_min": 45, "prolongation_max_jetons": 1_200_000}
    p = {"jetons": 600_000, "justification": "demande de the owner", "par": "the owner"}
    assert FB.budget({"essais": 1, "jetons": 1_500_000, "prolongation": p}, c) is None
    assert FB.budget({"essais": 1, "jetons": 1_500_000, "prolongation": {**p, "par": ""}}, c) is not None
    assert FB.budget({"essais": 1, "jetons": 2_500_000, "prolongation": {**p, "jetons": 9_000_000}}, c) is not None


def test_watch():
    assert FB.watch({"phase": "développeur", "ticket": "U1", "phase_ts": 0}, 26 * 60, 25 * 60) is not None
    assert FB.watch({"phase": "développeur", "phase_ts": 0}, 10 * 60, 25 * 60) is None
    assert FB.watch({"phase": "en pause : le Studio génère", "phase_ts": 0}, 99 * 60, 25 * 60) is None
    assert FB.watch({"phase": "attente", "phase_ts": 0}, 99 * 60, 25 * 60) is None
    # test_pause: a long pause never alerts, a long real phase does
    assert FB.watch({"phase": "en pause (banc)", "phase_ts": time.time() - 3 * 3600}, time.time(), 25 * 60) is None
    assert FB.watch({"phase": "dev", "phase_ts": time.time() - 3 * 3600}, time.time(), 25 * 60)


def test_aider_tokens():
    assert FB.aider_tokens("Tokens: 9.6k sent, 11k received.\nTokens: 500 sent, 20 received.") == (10100, 11020)


def test_regression_suite(tmp_path):
    T = [
        {
            "id": "A",
            "statut": "fait",
            "controles": ["node tests/a.mjs", "npx vite build", {"cmd": "python projets/x/test_g.py", "gpu": True}],
        },
        {"id": "B", "statut": "a_valider", "integre": True, "controles": ["python projets/x/test_b.py", "node tests/a.mjs"]},
        {"id": "C", "statut": "a_valider", "integre": False, "controles": ["node tests/c.mjs"]},
        {"id": "D", "statut": "abandonne", "controles": ["node tests/d.mjs"]},
    ]
    r = str(tmp_path)
    (tmp_path / "package.json").write_text('{"scripts": {"test": "vitest"}}')
    assert FB.regression_suite(T, root=r) == ["npm test", "node tests/a.mjs", "python projets/x/test_b.py"]
    assert FB.regression_suite(T, "B", root=r) == ["npm test", "node tests/a.mjs"]  # the running ticket is excluded
    # test_p3: a red command never enters the suite
    T2 = [{"id": "U1", "statut": "fait", "controles": ["node tests/a.mjs", "node tests/b.mjs && git push"]}]
    assert FB.regression_suite(T2, root=str(tmp_path / "no-node")) == ["node tests/a.mjs"]  # adapted: no package.json, no npm test
    assert FB.regression_suite(T2, root=r) == ["npm test", "node tests/a.mjs"]


def test_missing_test_is_never_green(tmp_path):
    R = FB.run_suite(["node tests/absent.mjs"], str(tmp_path), lambda *a, **k: (0, "ne doit pas être appelé"), cleanup=lambda: None)
    assert R[0][1] == "introuvable"


def test_flaky_test_is_noted(tmp_path):
    calls = []

    def fake(cmd, d, **k):
        calls.append(cmd)
        return (1, "rouge") if len(calls) == 1 else (0, "vert")

    log = str(tmp_path / "tests_instables.jsonl")
    R = FB.run_suite(["npm test"], str(tmp_path), fake, flaky_log=log, cleanup=lambda: None)
    assert R[0][1] == "ok" and "INSTABLE" in R[0][2] and os.path.exists(log)


def test_resync(tmp_path):
    d = str(tmp_path)

    def g(c):
        return sh(c, d)

    git_repo(d)
    write(d, "a.txt", "a\n")
    g("git add a.txt")
    g("git commit -q -m A")
    g("git branch integ")
    g("git checkout -q integ")
    write(d, "test.py", "t\n")
    g("git add test.py")
    g("git commit -q -m B")
    g("git checkout -q main")
    g("git checkout -q -b tk")
    write(d, "travail.py", "w\n")
    assert FB.resync(d, "integ", sh) == (1, "")
    assert os.path.exists(os.path.join(d, "test.py")) and os.path.exists(os.path.join(d, "travail.py"))
    assert FB.resync(d, "integ", sh) == (0, "")
    g("git checkout -q integ")
    write(d, "test.py", "t2\n")
    g("git commit -q -am C")
    g("git checkout -q tk")
    write(d, "test.py", "conflit\n")
    n, note = FB.resync(d, "integ", sh)
    assert n == 1 and "abandonné" in note and open(os.path.join(d, "test.py")).read() == "t2\n"  # integration wins


def test_resync_with_intent_to_add(tmp_path):
    """U24 (28/11): merge refused at every attempt because of a `git add -N` file."""
    d = str(tmp_path)

    def g(c):
        return sh(c, d)

    git_repo(d)
    write(d, "workflows.js", "v1\n")
    g("git add workflows.js")
    g("git commit -q -m A")
    g("git branch integ")
    g("git checkout -q integ")
    write(d, "tests/t.mjs", "test corrige\n")
    g("git add tests")
    g("git commit -q -m B")
    g("git checkout -q main")
    g("git checkout -q -b tk")
    write(d, "workflows.js", "v1\ntravail essai 3\n")
    write(d, "_usine_consigne.md", "consigne\n")
    g("git add -N _usine_consigne.md")
    n, note = FB.resync(d, "integ", sh)
    assert n == 1 and note == "", note
    assert os.path.exists(os.path.join(d, "tests", "t.mjs"))
    assert open(os.path.join(d, "workflows.js")).read() == "v1\ntravail essai 3\n"
    assert os.path.exists(os.path.join(d, "_usine_consigne.md"))


# --- P2: no-progress fingerprint --------------------------------------------------------------------------------------
def test_tree_fingerprint(tmp_path):
    d = str(tmp_path)
    git_repo(d)
    write(d, "a.py", "x = 1\n")
    sh("git add -A", d)
    sh("git commit -q -m i", d)
    a0 = FB.tree_fingerprint(d, sh)
    assert len(a0) == 40
    write(d, "_usine_consigne.md", "retour différent à chaque essai\n")
    assert FB.tree_fingerprint(d, sh) == a0  # factory files ignored
    write(d, "a.py", "x = 2\n")
    a1 = FB.tree_fingerprint(d, sh)
    assert a1 != a0 and FB.tree_fingerprint(d, sh) == a1
    assert sh("git diff --cached --name-only", d)[1].strip() == ""
    write(d, "b.py", "y = 1\n")
    assert FB.tree_fingerprint(d, sh) != a1


# --- 15-minute report (test_rapport) ----------------------------------------------------------------------------------
def test_status_report():
    T = [
        {"id": "U19", "statut": "fait"},
        {"id": "U20", "statut": "a_faire"},
        {"id": "U23", "statut": "fait"},
        {"id": "U24", "statut": "a_faire"},
        {"id": "U15", "statut": "abandonne"},
    ]
    r = FB.status_report({"phase": "en pause (banc)", "ticket": None, "essai": 0}, T, "10:44", 6)
    assert "pause" in r and "banc" in r and "faits : 2 (U19, U23)" in r and "à faire : 2 (U20, U24)" in r and "rien en cours" not in r
    assert "U24 · développeur · essai 2/6" in FB.status_report({"phase": "développeur", "ticket": "U24", "essai": 2}, T, "10:59", 6)
    assert "plus aucun élément validé" in FB.status_report(
        {"phase": "attente", "ticket": None, "essai": 0}, [{"id": "U1", "statut": "fait"}], "11:00", 6
    )


# --- lot 3 (pure part; the real capture is ported with lot H) ---------------------------------------------------------
def test_screen_and_capture_plan():
    assert FB.touches_screen(["src/App.jsx"]) and FB.touches_screen(["web/app.mjs"]) and FB.touches_screen(["index.html"])
    assert not FB.touches_screen(["projets/anim/fl2v.py", "server.js"])
    assert FB.capture_from_plan(
        "Fichiers : `web/app.mjs`\nCapture : `web/index.html` textes : Backlog du Studio | Valider [taille 390x844]"
    ) == {"capture": {"page": "web/index.html", "textes": ["Backlog du Studio", "Valider"], "taille": "390x844"}}
    assert FB.capture_from_plan("Test : `tests/x.mjs`") == {}
    ok, pb, _ = FB.judge_capture({"ok": False, "erreur": "vite build : echec"}, "x.png")
    assert not ok and "vite build" in pb[0]


# --- lot 4 ------------------------------------------------------------------------------------------------------------
def test_downgrade_unverifiable_remarks():
    P = [
        {"gravite": "bloquant", "detail": "src/a.js:3 - `x` redeclaree"},
        {"gravite": "bloquant", "detail": "fichier:16 - probleme - correction"},  # U35: empty remark
        {"gravite": "bloquant", "detail": "src/a.js:1 - `inexistant` mal utilise"},
        {"gravite": "mineur", "detail": "style"},
    ]
    verdict = {P[0]["detail"]: True, P[1]["detail"]: None, P[2]["detail"]: False, P[3]["detail"]: None}
    down = FB.downgrade_remarks(P, lambda d: verdict[d])
    assert [x["gravite"] for x in P] == ["bloquant", "mineur", "mineur", "mineur"]
    assert len(down) == 2 and all(x["detail"].startswith("[non vérifié, rétrogradé]") for x in P[1:3])


def test_remark_is_verifiable(tmp_path):
    d = str(tmp_path)
    write(d, "src/a.js", "let y = 1;\nlet z = 2;\nlet total = 3;\n")
    assert FB.remark_is_verifiable("src/a.js:3 — `total` redeclaree", d) is True
    assert FB.remark_is_verifiable("src/a.js:1 — `inexistant` mal utilise", d) is False
    assert FB.remark_is_verifiable("src/a.js:1 — `tot` partiel", d) is False  # whole names only
    assert FB.remark_is_verifiable("src/a.js:99 — `total`", d) is False
    assert FB.remark_is_verifiable("absent.js:1 — `total`", d) is False
    assert FB.remark_is_verifiable("fichier:16 - probleme - correction", d) is None  # U35
    assert FB.remark_is_verifiable("src/a.js:2 — `x` court", d) is None


@pytest.mark.skipif(os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores read-only files")
def test_lock_out_of_scope(tmp_path):
    d = str(tmp_path)
    git_repo(d)
    for f in ("server.js", "src/espaces/Bib.jsx", "tests/t.mjs", "src/ui/theme.css"):
        write(d, f, "x\n")
    sh("git add -A", d)
    sh("git commit -q -m A", d)
    locked = FB.lock_out_of_scope(d, ["src/espaces/Bib.jsx", "src/ui/*.css"], sh)

    def writable(f):
        return bool(os.stat(os.path.join(d, f)).st_mode & stat.S_IWRITE)

    try:
        assert not writable("server.js") and not writable("tests/t.mjs")
        assert writable("src/espaces/Bib.jsx") and writable("src/ui/theme.css")
        with pytest.raises(PermissionError):
            open(os.path.join(d, "server.js"), "w").write("y")
    finally:
        FB.unlock(locked)
    assert writable("server.js") and writable("tests/t.mjs")


def test_lessons_go_to_quarantine(tmp_path):
    val, prop = str(tmp_path / "pieges.md"), str(tmp_path / "pieges_proposes.md")
    open(val, "w", encoding="utf-8").write("# Pieges\n\n- Lecon validee numero un pour les tests (U1, 01/12)\n")
    assert FB.propose_lesson("Ne pas transformer nom_affiche vide en null dans la route", "U32", val, prop) is True
    assert "nom_affiche" not in open(val, encoding="utf-8").read() and "nom_affiche" in open(prop, encoding="utf-8").read()
    assert FB.propose_lesson("Lecon validee numero un pour les tests", "U2", val, prop) is False
    # 16/12: another ticket learning it again is the proof that validates it
    assert FB.propose_lesson("Ne pas transformer nom_affiche vide en null dans la route", "U3", val, prop) == "promoted"
    assert "nom_affiche" in open(val, encoding="utf-8").read() and "nom_affiche" not in open(prop, encoding="utf-8").read()


def test_purge_archives(tmp_path):
    d = str(tmp_path)
    git_repo(d)
    A = os.path.join(d, "archives")
    for x, f in (("U01", "f.txt"), ("U99", "g.txt"), ("U50", "h.txt")):
        write(A, os.path.join(x, f), "a")
    sh("git add archives/U01 archives/U50", d)
    sh("git commit -q -m A", d)
    old = time.time() - 16 * 86400
    for x in ("U01", "U99"):
        os.utime(os.path.join(A, x), (old, old))
        os.utime(os.path.join(A, x, os.listdir(os.path.join(A, x))[0]), (old, old))
    assert FB.purge_archives(A, 15, d, sh) == ["U01"]
    assert not os.path.exists(os.path.join(A, "U01")) and os.path.exists(os.path.join(A, "U99")) and os.path.exists(os.path.join(A, "U50"))


# --- rules of 09/12 ---------------------------------------------------------------------------------------------------
REGEX_U184 = """import fs from 'node:fs';
const file = fs.readFileSync('src/espaces/GainClaude.jsx', 'utf8');
if (!/className="ui-table"/.test(file)) errors.push('Table class missing');
if (!/Tokens Claude : aucun relevé/.test(file)) errors.push('Tokens null message missing');"""
RENDER = """import { build } from 'esbuild';
await build({ entryPoints: ['src/espaces/GainClaude.jsx'], outfile: 'x.mjs' });
const { VueGain } = await import('./x.mjs');"""


def test_static_tests_refused():
    assert FB.static_test(REGEX_U184, ["src/espaces/GainClaude.jsx"], "tests/a.mjs") != ""
    assert FB.static_test(RENDER, ["src/espaces/GainClaude.jsx"], "tests/a.mjs") == ""
    assert (
        FB.static_test("src = open('projets/3d/c.py').read()\nassert 'def f' in src\n", ["projets/3d/c.py"], "projets/3d/test_c.py") != ""
    )
    assert FB.static_test("import io\nfrom c import f\nassert f() == 1\nopen('x','w')\n", ["projets/3d/c.py"], "projets/3d/test_c.py") == ""
    assert FB.static_test("import fs from 'node:fs'; fs.readFileSync('web/s.css')", ["web/s.css"], "tests/s.mjs") == ""


def test_comment_cheat():
    assert FB.comment_cheat(REGEX_U184, {"v.jsx": "const c = [\n  // className=\"ui-table\"\n  h('table', null)];"}) != []
    assert FB.comment_cheat(REGEX_U184, {"v.jsx": '<table className="ui-table" /> // ok'}) == []
    assert FB.comment_cheat("t.includes('http://exemple.fr/x')", {"a.js": "const u = 'http://exemple.fr/x';"}) == []


def test_duplicate_imports():
    src = "import numpy as np\nfrom io import BytesIO\ndef f(): pass\nimport numpy as np\nfrom io import BytesIO\n"
    assert [n for _, n in FB.duplicate_imports(src)] == ["np", "BytesIO"]
    assert FB.duplicate_imports("import os\nimport json\n") == []


def test_undeclared_setters():
    assert [
        n
        for _, n in FB.undeclared_setters(
            "const [choisi, setChoisi] = useState(null);\nreturn <V onChoisir={setChoisir} onX={setChoisi} />;"
        )
    ] == ["setChoisir"]
    assert (
        FB.undeclared_setters(
            "const [a, setA] = useState(0);\nfunction V({ setB }) { setB(1); }\nconst f = (setC) => setC(2);\nimport { setD } from './x.js';\nsetA(1); g(setD);"
        )
        == []
    )
    assert FB.undeclared_setters("const o = { x: 1 };\no.setFoo(2); // setBar(3)\n") == []


def test_phase1_answer_and_plan_files():
    assert FB.is_phase1_answer({"lire": ["a.py"], "existant_a_reutiliser": [], "etapes": ["x"], "risques": []})
    assert not FB.is_phase1_answer({"titre": "t", "fichiers": ["a.py"], "spec": "s" * 90, "test_contenu": "t" * 90, "etapes": ["x"]})
    inc2 = "## Incrément 2 : intégration\nFichiers : `projets/3d/squelette.py`\n- `armature_auto(fig)` : appelle `detecter_tete`\nTest : `projets/3d/test_squelette.py`\n"
    assert FB.files_matching_plan(["projets/3d/squelette.py", "projets/3d/squelette_auto.py"], inc2) == ["projets/3d/squelette.py"]
    assert FB.files_matching_plan(
        ["projets/ajustement_resolution.py", "projets/3d.py"], "Fichiers : `projets/3d/ajustement_resolution.py`\n"
    ) == ["projets/3d/ajustement_resolution.py"]
    assert FB.files_matching_plan(["a.js"], "") == ["a.js"]
    assert FB.plan_files("Fichiers : `src/Mobile.jsx`\n- texte") == ["src/Mobile.jsx"]
    assert FB.plan_files("Fichiers : `a.js`, `src/b.jsx`") == ["a.js", "src/b.jsx"]
    assert FB.plan_files("pas de ligne") == []


def test_tests_to_validate(tmp_path):
    T = [
        {"id": "U170", "statut": "fait", "controles": ["node tests/gain_claude_route.mjs"]},
        {"id": "U184", "statut": "a_valider", "integre": True, "controles": ["node tests/ui_gain_claude_vue.mjs", "npx vite build"]},
        {"id": "U185", "statut": "a_faire", "controles": ["node tests/ui_gain_claude_default.mjs"]},
    ]
    (tmp_path / "package.json").write_text('{"scripts": {"test": "node tests/a.mjs"}}')
    assert FB.npm_test_files(str(tmp_path)) == ["node tests/a.mjs"]
    assert FB.tests_to_validate(T, "U185", root=str(tmp_path)) == ["node tests/ui_gain_claude_vue.mjs"]
    assert "node tests/gain_claude_route.mjs" in FB.regression_suite(T, "U185", root=str(tmp_path))


def test_unwrap():
    assert FB.unwrap({"faisable": True, "ticket": {"fichiers": ["a.js"], "spec": "s", "test_contenu": "t"}}).get("fichiers") == ["a.js"]
    assert FB.unwrap([{"spec": "s", "fichiers": ["b"]}]).get("fichiers") == ["b"]
    assert FB.unwrap({"faisable": False, "raison": "r"}) == {"faisable": False, "raison": "r"}


# --- rules of 11/12 (U196 / plan T042) --------------------------------------------------------------------------------
def test_functions_missing_from_file(tmp_path):
    d = str(tmp_path)
    write(d, "projets/comfy/workflow_api.py", "def charger(chemin): pass\ndef valider(api): pass\n")
    write(d, "workflows.js", "function lister() {}\n")
    t042 = "## Ce qui existe\n- `projets/comfy/workflow_api.py` : `lister()` lit tous les workflows et retourne une liste.\n- `workflows.js` : module Express qui expose /api/workflows.\n"
    assert FB.functions_missing_from_file(t042, d) == [("lister", "projets/comfy/workflow_api.py")]
    assert FB.functions_missing_from_file("- `projets/comfy/workflow_api.py` : `charger()` et `valider()`.", d) == []
    assert FB.functions_missing_from_file("- `workflows.js` et `projets/comfy/workflow_api.py` : `lister()`.", d) == []
    assert FB.functions_missing_from_file("- `absent.py` : `lister()`.", d) == []


def test_real_service_tests_excluded():
    assert FB.is_real_service_test("tests/x.mjs", "await fetch('http://127.0.0.1:11434/api/generate')")
    assert FB.is_real_service_test("tests/banc_modeles.mjs", "")
    assert not FB.is_real_service_test("tests/ui.mjs", "await fetch(`http://127.0.0.1:${port}/api`)")


def test_failing_node_tests_and_non_importable(tmp_path):
    p = write(str(tmp_path), "script.py", "import sys\nprint(sys.argv[1])\n")
    assert isinstance(FB.non_importable_script(p), str)
    assert isinstance(FB.failing_node_tests("not ok 1 - x\n"), list)
    assert sys.version_info >= (3, 11)
