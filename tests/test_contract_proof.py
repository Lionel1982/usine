"""Translation of the old factory's test_p0 (contracts), test_p1 (proof) and test_p3 (permissions).
test_p0's SQLite resume part is ported with lot D; its child-process part lives in test_host."""

import json
import os

from quality_helpers import git_repo, sh, write

from usine.quality import contract as CT
from usine.quality import permissions as P
from usine.quality import proof as PV

GOOD = {
    "id": "U900",
    "titre": "Bouton export",
    "statut": "a_faire",
    "spec": "Ajouter un bouton Exporter en CSV à la Bibliothèque",
    "fichiers": ["src/espaces/Bibliotheque.jsx"],
    "controles": ["node tests/ui_export.mjs", {"cmd": "npx vite build", "gpu": False}],
}


# --- P0 contracts -----------------------------------------------------------------------------------------------------
def test_contracts():
    assert CT.errors(GOOD, local={"vite"}) == []
    assert any("critère d'acceptation" in e for e in CT.errors({**GOOD, "controles": ["npx vite build"]}, local={"vite"}))
    assert any("périmètre vide" in e for e in CT.errors({**GOOD, "fichiers": []}, local={"vite"}))
    assert any("hors du dépôt" in e for e in CT.errors({**GOOD, "fichiers": ["../secret.txt"]}))
    assert any("statut" in e for e in CT.errors({**GOOD, "statut": "peut-etre"}))
    assert CT.errors({**GOOD, "statut": "fait", "fichiers": [], "controles": []}) == []  # closed ticket: shape only
    c = CT.contract(GOOD, {"max_essais": 6})
    assert c["acceptation"] == ["tests/ui_export.mjs"] and "agents/**" in c["perimetre"]["interdits"]


# --- P3 permissions ---------------------------------------------------------------------------------------------------
def test_permission_levels():
    green = [
        "node tests/a.mjs",
        "npm test",
        "python projets/x/test_a.py",
        "node tests/repeter.mjs 5 tests/a.mjs",
        "git diff --stat",
        "curl http://127.0.0.1:3100/api",
    ]
    assert [P.level(c)[0] for c in green] == ["vert"] * len(green)
    orange = ["npm install left-pad", "pip install requests", "curl https://example.com", "git pull", "npx some-tool", "setx X 1"]
    assert [P.level(c)[0] for c in orange] == ["orange"] * len(orange)
    red = [
        "rm -rf data",
        "del /s *.json",
        "Remove-Item x -Recurse",
        "git push origin main",
        "git reset --hard HEAD~3",
        "npm publish",
        "type .env",
        "curl -X POST https://x.io -d @data.json",
        "taskkill /f /im node.exe",
        "vercel deploy --prod",
        "scp a.txt user@h:/tmp",
    ]
    assert [c for c in red if P.level(c)[0] != "rouge"] == []
    assert P.level("npm ci")[0] == "vert"
    assert P.level("npm install left-pad", [r"^npm install left-pad$"])[0] == "vert"
    assert P.level("npx vite build", None, {"vite"})[0] == "vert" and P.level("npx vite build")[0] == "orange"


def test_contract_permissions():
    good = {
        "id": "U900",
        "titre": "Essai",
        "statut": "a_faire",
        "spec": "Une spécification assez longue pour passer.",
        "fichiers": ["src/a.js"],
        "controles": ["node tests/a.mjs"],
    }
    assert CT.errors(good) == []
    assert any("ROUGE" in e for e in CT.errors({**good, "controles": ["node tests/a.mjs", "git push"]}))
    assert any("ORANGE" in e for e in CT.errors({**good, "controles": ["node tests/a.mjs", "npm install x"]}))
    assert CT.errors({**good, "controles": ["node tests/a.mjs", "npm install x"]}, [r"npm install x"]) == []
    assert CT.errors({**good, "statut": "fait", "controles": ["git push"]}) == []
    assert CT.contract({**good, "controles": ["node tests/a.mjs", "npm install x"]})["permissions"] == ["vert", "orange"]


def test_test_code_permissions():
    assert any("ROUGE" in p for p in P.test_refusals("const k = process.env.OPENAI_API_KEY"))
    assert any("ORANGE" in p for p in P.test_refusals("await fetch('https://api.github.com/repos')"))
    assert P.test_refusals("const r = await fetch(`http://127.0.0.1:${port}/api`); const u = 'https://exemple.supabase.co'") == []


# --- P1 proof of delivery ---------------------------------------------------------------------------------------------
def _repo(d):
    git_repo(d)
    write(d, "src/a.py", "x = 1\n")
    write(d, "garder.txt", "ne pas supprimer\n")
    sh("git add -A", d)
    sh("git commit -q -m init", d)


def test_verify_diff(tmp_path):
    d = str(tmp_path)
    _repo(d)
    F = ["src/*.py", "tests/t.py"]
    write(d, "src/a.py", "x = 2\n")
    chg = PV.diff_index(d, sh)
    assert PV.verify(d, F, sh, chg) == []
    assert sh("git diff --cached --name-only", d)[1].strip() == ""  # nothing left staged
    write(d, "src/a.py", "<<<<<<< HEAD\nx = 2\n=======\nx = 3\n>>>>>>> autre\n")
    assert sum("conflit" in p for p in PV.verify(d, F, sh)) == 1
    write(d, "src/a.py", 'API_KEY = "abcdefghijklmnop1234"\ncle = "sk-ant-' + "a" * 30 + '"\n')
    assert sum("en dur" in p for p in PV.verify(d, F, sh)) == 2
    write(d, "src/a.py", "import os\npassword = os.environ['MDP']\n")
    assert PV.verify(d, F, sh) == []
    write(d, "src/gros.py", "#" * 1_200_000)
    assert any("trop gros" in p for p in PV.verify(d, F, sh))
    os.remove(os.path.join(d, "src", "gros.py"))
    os.remove(os.path.join(d, "garder.txt"))
    assert any("garder.txt" in p and "supprimé" in p for p in PV.verify(d, F, sh))
    sh("git checkout -- garder.txt", d)
    write(d, "_usine_consigne.md", "<<<<<<< ignorer\n")
    assert PV.verify(d, F, sh) == []  # factory files ignored
    os.remove(os.path.join(d, "_usine_consigne.md"))
    if PV.ruff_cmd():  # only NEW ruff errors count
        write(d, "src/b.py", "print(inconnu_ancien)\n")
        sh("git add -A", d)
        sh("git commit -q -m b", d)
        write(d, "src/b.py", "print(inconnu_ancien)\nprint(inconnu_nouveau)\n")
        pb = PV.verify(d, F, sh)
        assert len(pb) == 1 and "inconnu_nouveau" in pb[0] and "F821" in pb[0], pb
        write(d, "src/b.py", "print(inconnu_ancien)\nx = 3\n")
        assert PV.verify(d, F, sh) == []


def test_proof_report(tmp_path):
    d = str(tmp_path)
    _repo(d)
    write(d, "src/a.py", "x = 5\n")
    chg = PV.diff_index(d, sh)
    base = sh("git rev-parse HEAD", d)[1].strip()
    sh("git add -A", d)
    sh("git commit -q -m livraison", d)
    sha = sh("git rev-parse HEAD", d)[1].strip()
    mem = os.path.join(d, "_mem")
    t = {"id": "U1", "titre": "test", "essais": 1}
    p = PV.write(
        mem,
        t,
        {"id": "U1"},
        sha,
        base,
        "usine/U1",
        chg,
        {"ok": True, "cmds": ["python tests/t.py"]},
        [{"cmd": "node tests/x.mjs", "statut": "ok"}],
        {"ok": True},
        {"ok": True},
        {"ok": True},
        ["remarque du designer", ""],
    )
    assert p["complete"] and json.load(open(os.path.join(mem, "preuve.json"), encoding="utf-8"))["commit"] == sha
    assert p["limites"] == ["remarque du designer"]
    p2 = PV.write(
        mem, t, {}, base, base, "usine/U1", ([], ""), {"ok": True, "cmds": []}, [{"cmd": "x", "statut": "echec"}], {}, {"ok": True}, {}, []
    )
    assert not p2["complete"] and len(p2["manques"]) == 4, p2["manques"]
    md = "\n".join(PV.summary_md(p2))
    assert "PREUVE INCOMPLÈTE" in md and "aucun commit" in md
