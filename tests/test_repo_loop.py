"""The old factory's ticket loop on a real throw-away git repository: success with proof and integration, out-of-scope
files, same error 3 times, budget, impossible test, mechanical restarts, regression, start-up resume, lint (test_lint,
python part), states (test_p0 part 2). The developer and the models are replaced by fakes; git, checks, lint,
verifier and proof are real."""

import json
import os
import sys

import pytest
from quality_helpers import git_repo, sh, write

from usine.repo import guards as G
from usine.repo import loop as LP
from usine.repo import roles as R
from usine.repo import states as ET
from usine.repo.factory import Factory

PY = f'"{sys.executable}"'
TEST_OK = "from calc import add\nassert add(2, 3) == 5\nassert add(-1, 1) == 0\nprint('ok')\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    d = str(root)
    git_repo(d)
    write(d, "README.md", "projet\n")
    write(d, ".gitignore", "__pycache__/\n")
    write(d, "projets/calc/__init__.py", "")
    sh("git add -A", d)
    sh("git commit -q -m init", d)
    return d


def make(repo, tmp_path, **conf):
    base = {
        "simplifier": False,
        "redecouper": False,
        "architecte": False,
        "pieges": False,
        "relances_mecaniques": 2,
        "pause_reseau_s": 0,
        "lier_node_modules": False,
    }
    f = Factory(repo, tmp_path / "home", {**base, **conf})
    f.notes = []
    f._notify = f.notes.append
    f.ollama = lambda model, prompt, **k: json.dumps({"problemes": []})  # reviewer: nothing to say
    return f


def ticket(f, tid="U01", **kw):
    t = {
        "id": tid,
        "titre": "Addition",
        "statut": "a_faire",
        "essais": 0,
        "spec": "Écrire add(a, b) dans projets/calc/calc.py qui renvoie la somme.",
        "fichiers": ["projets/calc/calc.py"],
        "controles": [f"{PY} projets/calc/test_calc.py"],
        "fusion": "a_valider",
    }
    t.update(kw)
    return f.new_ticket(t)


def with_test(f, tid="U01", content=TEST_OK):
    """the acceptance test lives on the ticket's branch (test_sur_branche), as the writer does it"""
    from usine.repo.workspace import integration, test_sur_branche

    di = integration(f)
    write(di, "projets/calc/test_calc.py", content)
    assert test_sur_branche(f, tid, ["projets/calc/test_calc.py"], di, "test")


def dev(actions):
    """fake developer: actions[k-1](d) writes files for attempt k; returns (code, output)"""
    calls = []

    def fake(f, t, d, retour):
        calls.append(retour)
        r = actions[min(len(calls), len(actions)) - 1](d)
        f.last_model = "faux"
        return r if isinstance(r, tuple) else (0, "fait")

    fake.calls = calls
    return fake


def good(d):
    write(d, "projets/calc/calc.py", "def add(a, b):\n    return a + b\n")


def bad(d):
    write(d, "projets/calc/calc.py", "def add(a, b):\n    return a - b\n")


def test_success_with_proof_and_integration(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path)
    t = ticket(f)
    with_test(f)
    monkeypatch.setattr(R, "developpeur", dev([good]))
    LP.run(f, once=True)
    t = json.load(open(t["_f"], encoding="utf-8"))
    assert t["statut"] == "a_valider" and t["integre"] is True and t["essais"] == 1
    proof = json.load(open(os.path.join(f.memoire(t), "preuve.json"), encoding="utf-8"))
    assert proof["complete"] and proof["controles"]["ok"]
    assert (
        "SUCCEEDED" in open(os.path.join(f.memoire(t), "rapport.md"), encoding="utf-8").read()
        or "NEEDS_HUMAN_REVIEW" in open(os.path.join(f.memoire(t), "rapport.md"), encoding="utf-8").read()
    )
    # the code and its test reached the integration branch, not main
    assert sh("git show usine/integration:projets/calc/calc.py", repo)[0] == 0
    assert sh("git show usine/integration:projets/calc/test_calc.py", repo)[0] == 0
    assert sh("git show main:projets/calc/calc.py", repo)[0] != 0
    assert ET.last_state("U01", "statut:", db=f.db) == "statut:a_valider"


def test_out_of_scope_file_is_undone_and_reported(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)

    def sneaky(d):
        good(d)
        write(d, "README.md", "réécrit\n")
        write(d, "autre.py", "x = 1\n")

    fake = dev([sneaky, good])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, once=True)
    t = f.tickets()[0]
    d = str(f.work_dir / "U01")
    assert open(os.path.join(d, "README.md"), encoding="utf-8").read() == "projet\n"
    assert not os.path.exists(os.path.join(d, "autre.py"))
    assert t["statut"] == "a_valider"
    assert any(x.get("etape") == "hors_perimetre" for x in map(json.loads, open(f.journal_path, encoding="utf-8")))


def test_out_of_scope_file_with_spaces_is_one_file(repo, tmp_path, monkeypatch):
    """U216 (11/12): the model wrote its reasoning as a file name; it was split on spaces and never removed"""
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    nom = "We need to find where to insert. Search for x in calc.py"

    def sneaky(d):
        good(d)
        write(d, nom, "x\n")

    monkeypatch.setattr(R, "developpeur", dev([sneaky, good]))
    LP.run(f, once=True)
    d = str(f.work_dir / "U01")
    assert not os.path.exists(os.path.join(d, nom))
    ev = [x for x in map(json.loads, open(f.journal_path, encoding="utf-8")) if x.get("etape") == "hors_perimetre"]
    assert ev and ev[0]["fichiers"] == [nom]


def test_same_error_three_times_blocks(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    fake = dev([bad])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "bloque" and t["etat_final"] == "BLOCKED" and t["essais"] == 3
    assert "CONTRÔLES EN ÉCHEC" in fake.calls[1] and "AUCUN CHANGEMENT" in fake.calls[2]  # attempt 3 is told nothing changed
    assert any("même erreur 3 fois" in n for n in f.notes)


def test_budget_needs_human_review(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path, max_essais=2)
    ticket(f)
    with_test(f)
    n = {"i": 0}

    def varying(d):
        n["i"] += 1
        write(d, "projets/calc/calc.py", f"def add(a, b):\n    return a - b - {n['i']}\n")

    monkeypatch.setattr(R, "developpeur", dev([varying]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "bloque" and t["etat_final"] == "NEEDS_HUMAN_REVIEW" and "budget" in t["raison_blocage"]


def test_missing_module_twice_is_impossible(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f, content="import bpy_absent_module\nfrom calc import add\nassert add(1, 1) == 2\n")
    monkeypatch.setattr(R, "developpeur", dev([good]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["etat_final"] == "TEST_IMPOSSIBLE" and t["essais"] == 2


def test_mechanical_failure_is_restarted_without_counting(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    fake = dev([lambda d: (1, "litellm.APIConnectionError: Connection refused"), good])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "a_valider" and t["essais"] == 1 and t["relances_mecaniques"] == 1 and len(fake.calls) == 2


def test_regression_of_a_delivered_ticket(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    monkeypatch.setattr(R, "developpeur", dev([good]))
    LP.run(f, once=True)
    t1 = f.tickets()[0]
    t1["statut"] = "fait"
    f.sauver(t1)
    # second ticket: allowed to touch calc.py, and its first attempt breaks add()
    t2 = ticket(
        f,
        "U02",
        titre="Soustraction",
        fichiers=["projets/calc/calc.py"],
        controles=[f"{PY} projets/calc/test_sub.py"],
        spec="Ajouter sub(a, b) dans calc.py, sans casser add.",
    )
    from usine.repo.workspace import integration, test_sur_branche

    di = integration(f)
    write(di, "projets/calc/test_sub.py", "from calc import sub\nassert sub(5, 3) == 2\n")
    test_sur_branche(f, "U02", ["projets/calc/test_sub.py"], di, "test U02")

    def breaks(d):
        write(d, "projets/calc/calc.py", "def add(a, b):\n    return 0\n\n\ndef sub(a, b):\n    return a - b\n")

    def fixes(d):
        write(d, "projets/calc/calc.py", "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n")

    fake = dev([breaks, fixes])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, ticket="U02")
    t2 = json.load(open(t2["_f"], encoding="utf-8"))
    assert "RÉGRESSION" in fake.calls[1]
    assert t2["statut"] == "a_valider" and t2["essais"] == 2


def test_resume_after_crash_gives_the_attempt_back(repo, tmp_path):
    f = make(repo, tmp_path)
    t = ticket(f, essais=2)
    ET.attempt_start("U01", 2, "abc", db=f.db)  # the factory died during attempt 2
    LP.reprendre(f)
    t = json.load(open(t["_f"], encoding="utf-8"))
    assert t["essais"] == 1 and len(t["reprises"]) == 1
    assert ET.resume(db=f.db) == []


def test_states_and_resume(tmp_path):
    """test_p0 part 2"""
    db = str(tmp_path / "u.db")
    ET.attempt_start("U1", 1, "abc", db=db)
    ET.transition("U1", 1, "phase:développeur", db=db)
    ET.attempt_start("U1", 2, "def", db=db)  # attempt 1 ended normally
    ET.attempt_start("U2", 1, "123", db=db)
    ET.attempt_end("U2", "a_valider", db=db)
    R_ = ET.resume(db=db)
    assert [(x["ticket"], x["essai"], x["commit_depart"]) for x in R_] == [("U1", 2, "def")]
    assert ET.resume(db=db) == [] and ET.history("U1", db=db)[-1]["etat"] == "reprise"
    ET.transition("U3", 1, "statut:a_faire", db=db)
    ET.transition("U3", 1, "phase:x", db=db)
    assert ET.last_state("U3", "statut:", db=db) == "statut:a_faire"


def test_lint_python(repo, tmp_path):
    """test_lint (python part): duplicate def -> file:line; imports pasted again (U187)."""
    f = make(repo, tmp_path)
    write(repo, "x.py", "def f():\n    return 1\ndef f():\n    return 2\n")
    ok, txt = G.lint(f, {"fichiers": ["x.py"]}, repo)
    assert not ok and "x.py:3" in txt
    write(repo, "y.py", "import json\nfrom io import BytesIO\ndef f():\n    return json.dumps(1)\nimport json\nfrom io import BytesIO\n")
    ok, txt = G.lint(f, {"fichiers": ["y.py"]}, repo)
    assert not ok and "y.py:5" in txt and "y.py:6" in txt
    write(repo, "z.py", "def g():\n    return 1\n")
    assert G.lint(f, {"fichiers": ["z.py"]}, repo)[0]


NM_ESBUILD = os.environ.get("USINE_TEST_NODE_MODULES", r"<WORKDIR>\node_modules")


@pytest.mark.skipif(not os.path.isdir(os.path.join(NM_ESBUILD, ".bin")), reason="no node_modules with esbuild here")
def test_lint_javascript_with_esbuild(repo, tmp_path):
    """test_lint (esbuild part): a correct .js and a .js in JSX pass (real case of 30/11: --loader=jsx refused every .js);
    a variable declared twice is refused with file:line; a class required by the test written only in a comment (U184)."""
    import subprocess

    nm = os.path.join(repo, "node_modules")
    if os.name == "nt":
        r = subprocess.run(f'cmd /c mklink /J "{nm}" "{NM_ESBUILD}"', shell=True, capture_output=True)
        if r.returncode != 0:
            try:
                os.symlink(NM_ESBUILD, nm, target_is_directory=True)
            except OSError as e:
                pytest.skip(f"node_modules non liables dans cet environnement Windows : {e}")
    else:
        os.symlink(NM_ESBUILD, nm)
    write(repo, ".gitignore", "__pycache__/\nnode_modules\n")
    try:
        f = make(repo, tmp_path)
        write(
            repo,
            "src/ui/bon.js",
            "import React from 'react';\nexport const X = 1;\nexport function B() { return React.createElement('b', null, X); }\n",
        )
        write(repo, "src/ui/jsx.js", "export function C() { return <i>ok</i>; }\n")
        ok, txt = G.lint(f, {"fichiers": ["src/ui/bon.js", "src/ui/jsx.js"]}, repo)
        assert ok, txt
        write(repo, "src/ui/double.js", "let a = 1;\nlet a = 2;\nexport default a;\n")
        ok, txt = G.lint(f, {"fichiers": ["src/ui/double.js"]}, repo)
        assert not ok and "double.js:2" in txt.replace("\\", "/") and "already been declared" in txt
        write(
            repo,
            "tests/t.mjs",
            "import fs from 'node:fs';\nif (!/className=\"ui-table\"/.test(fs.readFileSync('src/ui/v.jsx','utf8'))) process.exit(1);\n",
        )
        write(repo, "src/ui/v.jsx", 'export function V() {\n  // className="ui-table"\n  return <table />;\n}\n')
        tk = {"fichiers": ["src/ui/v.jsx"], "controles": ["node tests/t.mjs"]}
        ok, txt = G.lint(f, tk, repo)
        assert not ok and "ui-table" in txt and "commentaire" in txt
        write(repo, "src/ui/v.jsx", 'export function V() {\n  return <table className="ui-table" />; // le tableau\n}\n')
        ok, txt = G.lint(f, tk, repo)
        assert ok, txt
    finally:
        if os.name == "nt":
            os.rmdir(nm)  # the junction only


def test_signature_ignores_numbers_and_paths():
    a = G.signature("CONTRÔLES EN ÉCHEC :\n-> code 1\nC:\\Temp\\x123\\a.py line 12: AssertionError at 10:31:02")
    b = G.signature("CONTRÔLES EN ÉCHEC :\n-> code 1\nC:\\Temp\\y999\\a.py line 40: AssertionError at 11:02:59")
    assert a == b and G.signature("autre erreur") != a


def test_environment_failure():
    assert G.echec_environnement("ModuleNotFoundError: No module named 'bpy'", ["projets/3d/x.py"]) == "bpy"
    assert G.echec_environnement("ModuleNotFoundError: No module named 'squelette'", ["projets/3d/squelette.py"]) == ""


def test_file_state_and_developer_prompt(repo, tmp_path):
    f = make(repo, tmp_path, exemples={})
    write(repo, "projets/calc/calc.py", "def add(a, b):\n    return a + b\n")
    assert "EXISTE DÉJÀ" in R.etat_fichier(repo, "projets/calc/calc.py") and "`add`" in R.etat_fichier(repo, "projets/calc/calc.py")
    assert R.etat_fichier(repo, "projets/calc/nouveau.py").endswith("(nouveau)")
    t = {
        "id": "U9",
        "titre": "x",
        "spec": "s",
        "fichiers": ["projets/calc/calc.py"],
        "controles": [{"cmd": "python projets/calc/test_g.py", "gpu": True}],
    }
    p = R.prompt_developpeur(f, t, repo, "CONTRÔLES EN ÉCHEC : boom")
    assert "NE LE LANCE PAS" in p and "ESSAI PRÉCÉDENT : ÉCHEC" in p and "# TICKET U9" in p


def test_accepted_example_only_for_screens(repo, tmp_path):
    """test_lot4 part 5: a screen ticket gets an accepted example, a server ticket does not."""
    write(repo, "exemples/Agents.jsx", "export function Agents() { return <Carte titre='x' /> }\n")
    f = make(repo, tmp_path, exemples={"src/espaces/": "exemples/Agents.jsx"})
    ex = R.exemple_accepte(f, {"fichiers": ["src/espaces/Bibliotheque.jsx"]})
    assert "EXEMPLE DE CODE ACCEPTÉ" in ex and "Carte titre=" in ex
    assert R.exemple_accepte(f, {"fichiers": ["workflows.js"]}) == ""


def test_role_sheets_and_common_rules(repo, tmp_path):
    """test_lot2: every role sheet exists with its sections, and the common rules come first."""
    f = make(repo, tmp_path)
    sections = ["## Mission", "## Entrées", "## Sortie attendue", "## Règles", "## Critères de réussite", "## Erreurs passées"]
    for r in ["planificateur", "redacteur", "developpeur", "relecteur", "auditeur_ticket", "designer", "rapporteur"]:
        txt = (f.consignes_dir / f"{r}.md").read_text(encoding="utf-8")
        assert not [s for s in sections if s not in txt], r
    write(
        repo,
        "agents/REGLES-COMMUNES.md",
        "# Règles\n\n## Usine de développement\n- Le Studio est le framework\n- Périmètre strict\n\n## Agents d'images\n- _rejets\n",
    )
    c = f.consigne("developpeur")
    assert c.index("Le Studio est le framework") < c.index("## Mission") and "_rejets" not in c


def test_cli_repo_status(repo, tmp_path, capsys):
    from usine.cli import main

    home = tmp_path / "uh"
    home.mkdir()
    (home / "usine.toml").write_text(
        f'[[projects]]\nid = "calc"\nname = "Calc"\nroot = "{repo.replace(chr(92), "/")}"\n[projects.settings.repo]\nmax_essais = 4\n',
        encoding="utf-8",
    )
    main(["--home", str(home), "repo", "status", "calc"])
    out = capsys.readouterr().out
    assert "tickets folder" in out and (home / "repos" / "calc" / "tickets").is_dir()


def test_mutations_prove_the_suite(repo, tmp_path, monkeypatch):
    """mutations.py: an expected mutation must be detected; a known hole is documented, not failed."""
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    monkeypatch.setattr(R, "developpeur", dev([good]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    t["statut"] = "fait"
    f.sauver(t)
    from usine.repo import mutations as MU

    ok, md = MU.run(
        f,
        [
            {
                "id": "M1",
                "fichier": "projets/calc/calc.py",
                "avant": "return a + b",
                "apres": "return a * b",
                "quoi": "addition fausse",
                "attendu": "detecte",
            },
            {"id": "M2", "fichier": "README.md", "avant": "projet", "apres": "autre", "quoi": "texte du README", "attendu": "trou"},
        ],
    )
    assert ok, md
    assert "| M1 | addition fausse | détectée | détectée |" in md and "| M2 | texte du README | trou connu | NON détectée |" in md
    ok, md = MU.run(f, [{"id": "M3", "fichier": "README.md", "avant": "projet", "apres": "autre", "quoi": "x", "attendu": "detecte"}])
    assert not ok and "M3" in md.splitlines()[-1]


def test_factory_with_the_real_gpu_gate(tmp_path):
    """11/12 trial on the Studio: the factory read gate.comfy_url, which the real GpuGate does not have (crash before the
    first attempt). The real gate, without ComfyUI configured, must leave the factory working."""
    from usine.host import GpuGate

    root = tmp_path / "r"
    root.mkdir()
    gate = GpuGate("http://127.0.0.1:9", None, tmp_path / "leases")
    f = Factory(root, tmp_path / "home", {}, gate=gate)
    assert f.studio_occupe() is False
    f.attendre_studio()
    f.liberer_comfy()
    assert f.assurer_comfy() is False


def test_audit_retried_once_instead_of_redoing_the_development(repo, tmp_path):
    """test_lot1 (audit part): a first failed auditor call is retried (after freeing the card) instead of a new development"""
    f = make(repo, tmp_path)
    calls = []
    freed = []

    def ollama(model, prompt, **k):
        calls.append(model)
        if len(calls) == 1:
            raise RuntimeError("HTTP 500")
        return json.dumps({"problemes": []})

    f.ollama = ollama
    f.liberer_gpu = lambda: freed.append(1)
    write(repo, "m.py", "a = 1\n")
    sh("git add m.py", repo)
    sh("git commit -q -m A", repo)
    write(repo, "m.py", "a = 2\n")
    ok, txt = R.relecteur(f, {"id": "T0", "spec": "mettre a à 2", "fichiers": ["m.py"]}, repo)
    assert ok and len(calls) == 2 and freed == [1], txt
    calls.clear()
    f.ollama = lambda model, prompt, **k: (_ for _ in ()).throw(RuntimeError("HTTP 500"))
    ok, txt = R.relecteur(f, {"id": "T0", "spec": "mettre a à 2", "fichiers": ["m.py"]}, repo)
    assert not ok and "AUDIT INDISPONIBLE" in txt


def test_discord_webhook_of_the_old_factory(tmp_path):
    """the old factory posted to its Discord channel through data/discord_webhook.txt (username "Usine locale")"""
    import http.server
    import threading

    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = tmp_path / "r"
    (root / "data").mkdir(parents=True)
    (root / "data" / "discord_webhook.txt").write_text(f"http://127.0.0.1:{srv.server_port}/hook\n", encoding="utf-8")
    f = Factory(root, tmp_path / "home", {})
    f.discord("📝 U01 écrit")
    srv.shutdown()
    assert got == [{"content": "📝 U01 écrit", "username": "Usine locale"}]


def test_environment_failure_playwright_browser():
    assert G.echec_environnement("browserType.launch: Executable doesn't exist at C:\\x\\chrome.exe", []) == "navigateur Playwright"


def test_js_test_importing_a_package_the_project_lacks_is_blocked_at_once(repo, tmp_path, monkeypatch):
    """U194 (11/12): `supertest` was never installed; 286 k tokens went into code that could not be judged"""
    write(repo, "package.json", json.dumps({"name": "p", "type": "module", "dependencies": {}}))
    sh("git add -A", repo)
    sh("git commit -q -m pkg", repo)
    f = make(repo, tmp_path)
    ticket(f, controles=["node tests/t.mjs"])
    from usine.repo.workspace import integration, test_sur_branche

    di = integration(f)
    write(di, "tests/t.mjs", "import request from 'supertest';\nconsole.log(request);\n")
    assert test_sur_branche(f, "U01", ["tests/t.mjs"], di, "test")
    monkeypatch.setattr(R, "developpeur", dev([good]))
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "bloque" and t["etat_final"] == "TEST_IMPOSSIBLE" and t["essais"] == 1
    assert "supertest" in t["raison_blocage"]
    a = [json.loads(x) for x in open(f.home / "a_analyser.jsonl", encoding="utf-8")]
    assert a[0]["ticket"] == "U01" and "supertest" in a[0]["note"]


def test_repair_does_not_relaunch_a_ticket_whose_budget_is_spent(repo, tmp_path):
    """U217 (11/12): relaunched by the repair with 1.49 M tokens spent, it blocked again at once"""
    f = make(repo, tmp_path)
    c = f"{PY} projets/calc/test_calc.py"
    ticket(f, statut="bloque", raison_blocage="budget : 1490 k jetons consommés (budget 1200 k)", jetons=1_490_000)
    with_test(f)
    L = f.tickets()
    LP.reparer_rouges(f, [(c, "echec", "AssertionError")], L)
    t = f.tickets()[0]
    assert t["statut"] == "bloque" and t["priorite"] == 0 and t.get("analyse_demandee")
    assert (f.home / "a_analyser.jsonl").exists()
    LP.reparer_rouges(f, [(c, "echec", "AssertionError")], f.tickets())  # asked once only
    assert len(open(f.home / "a_analyser.jsonl", encoding="utf-8").readlines()) == 1


def test_identical_import_written_twice_is_fixed_by_the_lint(repo, tmp_path):
    f = make(repo, tmp_path)
    t = ticket(f, fichiers=["src/a.jsx"])
    d = str(tmp_path / "w")
    sh(f'git worktree add -q "{d}" -b w', repo)
    write(d, "src/a.jsx", "import B from './b.jsx';\nimport B from './b.jsx';\nexport default B;\n")
    assert G.dedoublonner_imports(f, t, d) == ["src/a.jsx : import B from './b.jsx';"]
    assert open(os.path.join(d, "src/a.jsx"), encoding="utf-8").read() == "import B from './b.jsx';\nexport default B;\n"


def test_missing_test_file_blocks_before_any_attempt(repo, tmp_path, monkeypatch):
    """U20 (11/12): 6 attempts on « can't open file projets/anim/test_fl2v_cli.py »"""
    f = make(repo, tmp_path)
    ticket(f)  # its control runs projets/calc/test_calc.py, never written
    fake = dev([good])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "bloque" and t["etat_final"] == "TEST_IMPOSSIBLE" and "test_calc.py" in t["raison_blocage"]
    assert fake.calls == [] and t["essais"] == 0
    assert (f.home / "a_analyser.jsonl").exists()


def test_copy_is_brought_up_to_date_with_the_integration(repo, tmp_path):
    """U216 (11-12/12): a test corrected on the integration after the copy was made stayed old there and blamed the
    ticket; refreshing the test alone then failed on older code: the whole integration is merged when it is safe"""
    from usine.repo.workspace import copie, integration

    f = make(repo, tmp_path)
    di = integration(f)
    write(di, "projets/calc/autre.py", "V = 1\n")
    write(di, "projets/calc/test_autre.py", "from autre import V\nassert V == 1\n")
    sh("git add -A", di)
    sh('git commit -q -m "v1"', di)
    t = ticket(f)
    d, _ = copie(f, t)
    write(di, "projets/calc/autre.py", "V = 2\n")
    write(di, "projets/calc/test_autre.py", "from autre import V\nassert V == 2\n")
    sh("git add -A", di)
    sh('git commit -q -m "v2"', di)
    write(d, "projets/calc/calc.py", "x = 1\n")  # work in progress of the developer
    write(d, "_usine_ordre.txt", "consigne\n")
    sh("git add -N .", d)
    venus = LP.rafraichir_tests(f, t, d, [])
    assert sorted(venus) == ["projets/calc/autre.py", "projets/calc/test_autre.py"]
    assert open(os.path.join(d, "projets/calc/autre.py"), encoding="utf-8").read() == "V = 2\n"
    assert open(os.path.join(d, "projets/calc/calc.py"), encoding="utf-8").read() == "x = 1\n"
    assert os.path.exists(os.path.join(d, "_usine_ordre.txt"))
    assert LP.rafraichir_tests(f, t, d, []) == []  # up to date


def test_copy_merge_keeps_work_in_progress_on_a_file_the_integration_also_changed(repo, tmp_path):
    from usine.repo.workspace import copie, integration

    f = make(repo, tmp_path)
    di = integration(f)
    write(di, "projets/calc/calc.py", "# en-tete\n\n\n\n\ndef add(a, b):\n    pass\n")
    sh("git add -A", di)
    sh('git commit -q -m "base"', di)
    t = ticket(f)
    d, _ = copie(f, t)
    write(di, "projets/calc/calc.py", "# en-tete v2\n\n\n\n\ndef add(a, b):\n    pass\n")  # elsewhere in the file
    sh("git add -A", di)
    sh('git commit -q -m "v2"', di)
    write(d, "projets/calc/calc.py", "# en-tete\n\n\n\n\ndef add(a, b):\n    return a + b\n")
    assert LP.rafraichir_tests(f, t, d, []) == ["projets/calc/calc.py"]
    assert (
        open(os.path.join(d, "projets/calc/calc.py"), encoding="utf-8").read() == "# en-tete v2\n\n\n\n\ndef add(a, b):\n    return a + b\n"
    )
    assert sh("git stash list", d)[1].strip() == ""


def test_copy_is_left_as_it_was_when_the_work_does_not_fit_the_new_version(repo, tmp_path):
    from usine.repo.workspace import copie, integration

    f = make(repo, tmp_path)
    di = integration(f)
    t = ticket(f)
    d, _ = copie(f, t)
    head = sh("git rev-parse HEAD", d)[1].strip()
    write(di, "projets/calc/calc.py", "def add(a, b):\n    return 0\n")
    sh("git add -A", di)
    sh('git commit -q -m "autre version"', di)
    write(d, "projets/calc/calc.py", "def add(a, b):\n    return a + b\n")
    assert LP.rafraichir_tests(f, t, d, []) == []
    assert "a + b" in open(os.path.join(d, "projets/calc/calc.py"), encoding="utf-8").read()
    assert sh("git rev-parse HEAD", d)[1].strip() == head and sh("git stash list", d)[1].strip() == ""


def test_fichier_ignore_par_git_bloque_avant_tout_essai(repo, tmp_path):
    """14/12 (U244): a ticket whose file .gitignore hides is stopped at once, not after 3 « AUCUN CHANGEMENT »."""
    write(repo, ".gitignore", "__pycache__/\nsecret/*\n")
    sh("git add -A", repo)
    sh("git commit -q -m ignore", repo)
    f = make(repo, tmp_path)
    t = {"id": "UX", "fichiers": ["secret/a.py", "projets/calc/calc.py", "tests/*.py"]}
    assert LP.fichiers_ignores_par_git(f, t, repo) == ["secret/a.py"]
