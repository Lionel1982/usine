"""14/12 (the owner): the ticket circuit gets real feedback loops. A failure of the ticket's tests goes through « amélioration
des règles » (rules the developer reads at the next attempt) and, after two failures, through « revue de plan » (the
architect rewrites plan.md). Also: a test that imports a file the ticket may not create is stopped before attempt 1, and
the screen capture is taken on the page that shows the ticket's files (it was « / » = the same picture for every ticket)."""

import json
import os

from quality_helpers import write
from test_repo_loop import PY, TEST_OK, bad, dev, good, make, repo, ticket, with_test  # noqa: F401

from usine.quality import checks as FB
from usine.repo import loop as LP
from usine.repo import roles as R


def journal(f):
    return [json.loads(x) for x in open(f.journal_path, encoding="utf-8")]


def test_failed_tests_give_rules_then_a_plan_review(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path)
    ticket(f)
    with_test(f)
    asked = []

    def ollama(model, prompt, **k):
        asked.append(prompt)
        if "RÈGLES POUR LE PROCHAIN ESSAI" in prompt:
            return json.dumps({"regles": [f"add doit renvoyer a + b (règle {len(asked)})"]})
        if "REVUE DU PLAN" in prompt:
            return json.dumps({"plan_en_cause": True, "raison": "le plan disait soustraire", "etapes": ["renvoyer a + b"]})
        return json.dumps({"problemes": []})

    f.ollama = ollama
    fake = dev([bad, lambda d: bad(d) or write(d, "projets/calc/calc.py", "def add(a, b):\n    return a - b  # 2\n"), good])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "a_valider" and t["essais"] == 3
    ev = journal(f)
    assert [x["essai"] for x in ev if x.get("etape") == "regles"] == [1, 2]
    rp = [x for x in ev if x.get("etape") == "revue_plan"]
    assert len(rp) == 1 and rp[0]["essai"] == 2 and rp[0]["revise"] is True  # after the 2nd failure, not the 1st
    assert len(t["regles"]) == 2 and t["plan_revise"] and t["revues_plan"] == 1
    plan = open(os.path.join(f.memoire(t), "plan.md"), encoding="utf-8").read()
    assert "revu après l'essai 2" in plan and "renvoyer a + b" in plan
    assert "LE PLAN A ÉTÉ REVU" in fake.calls[2]
    # the developer prompt of the next attempt carries the rules and the new plan
    p = R.prompt_developpeur(f, t, str(f.work_dir / "U01"), "")
    assert "RÈGLES APPRISES SUR CE TICKET" in p and "add doit renvoyer a + b" in p and "revu après l'essai 2" in p


def test_rules_and_review_can_be_switched_off(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path, ameliorer_regles=False, revue_plan=False)
    ticket(f)
    with_test(f)
    monkeypatch.setattr(R, "developpeur", dev([bad, good]))
    LP.run(f, once=True)
    assert not [x for x in journal(f) if x.get("etape") in ("regles", "revue_plan")]


def test_test_importing_a_file_the_ticket_may_not_create_is_stopped(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path)
    t = ticket(f, fichiers=["web/a.js"], controles=["node tests/t_a.mjs"])
    from usine.repo.workspace import integration, test_sur_branche

    di = integration(f)
    write(di, "tests/t_a.mjs", "import { a } from '../web/a.js';\nimport { b } from '../web/b.js';\nconsole.log(a, b);\n")
    assert test_sur_branche(f, "U01", ["tests/t_a.mjs"], di, "test")
    fake = dev([good])
    monkeypatch.setattr(R, "developpeur", fake)
    LP.run(f, once=True)
    t = f.tickets()[0]
    assert t["statut"] == "bloque" and t["etat_final"] == "TEST_IMPOSSIBLE" and "web/b.js" in t["raison_blocage"]
    assert "web/a.js" not in t["raison_blocage"]  # the ticket may create a.js
    assert fake.calls == []  # no attempt spent


def test_imports_written_inside_a_test_string_are_not_imports(tmp_path):
    write(str(tmp_path), "tests/t.mjs", "ok(src.includes(\"import X from './X.jsx'\"));\nconst M = await import('../api.js');\n")
    assert FB._local_imports(str(tmp_path), "tests/t.mjs") == ["api.js"]


def test_capture_page_is_found_from_the_ticket_files(tmp_path):
    d = str(tmp_path)
    write(d, "src/coquille/Coquille.jsx", "import Creer from '../espaces/Creer.jsx';\nimport Agents from '../espaces/Agents.jsx';\n"
          "export default () => cur.id === 'creer' ? <Creer /> : cur.id === 'agents' ? <Agents /> : null;\n")
    write(d, "src/espaces/Creer.jsx", "import { mode } from './creer_mode.js';\n")
    write(d, "src/espaces/creer_mode.js", "export const mode = 1;\n")
    write(d, "src/espaces/Agents.jsx", "import Usine from './Usine.jsx';\n")
    write(d, "src/espaces/Usine.jsx", "export default 1;\n")
    write(d, "src/espaces/Orphelin.jsx", "export default 1;\n")
    conf = {"routeur_ecran": {"fichier": "src/coquille/Coquille.jsx", "page": "nouveau/{id}"}, "pages_ecran": {"nouveau": "src/coquille/Coquille.jsx"}}
    assert FB.page_for_files(d, ["src/espaces/creer_mode.js"], conf) == "nouveau/creer"
    assert FB.page_for_files(d, ["src/espaces/Usine.jsx"], conf) == "nouveau/agents"
    assert FB.page_for_files(d, ["src/coquille/Coquille.jsx"], conf) == "nouveau"
    assert FB.page_for_files(d, ["src/espaces/Orphelin.jsx"], conf) is None
    assert FB.page_for_files(d, ["src/espaces/Usine.jsx"], {}) is None


def test_capture_uses_the_found_page_and_says_so(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path, routeur_ecran={"fichier": "src/Coquille.jsx", "page": "nouveau/{id}"})
    write(repo, "src/Coquille.jsx", "import Creer from './Creer.jsx';\nx = cur.id === 'creer' ? <Creer /> : null;\n")
    write(repo, "src/Creer.jsx", "export default 1;\n")
    t = {"id": "U09", "fichiers": ["src/Creer.jsx"], "capture": "Le bouton doit apparaître"}
    seen = {}

    def run(cmd, cwd, timeout, **k):
        seen["cmd"] = cmd
        return 0, json.dumps({"ok": False, "erreur": "pas de navigateur ici"})

    monkeypatch.setattr(R, "run_command", run)
    ok, pb, rem, png = R.capture_ecran(f, t, repo, 1)
    assert seen["cmd"][seen["cmd"].index("--page") + 1] == "nouveau/creer"
    assert "page choisie d'après les fichiers du ticket : nouveau/creer" in rem
    assert t["_capture_page"] == "nouveau/creer"


def test_static_page_is_built_then_captured(repo, tmp_path, monkeypatch):  # noqa: F811
    f = make(repo, tmp_path, ecran_statique={"jeu/ui/": {"page": "index.html", "build": "construire {sortie}"}})
    t = {"id": "R09", "fichiers": ["jeu/ui/app.js"]}
    cmds = []

    def run(cmd, cwd, timeout, **k):
        cmds.append(cmd)
        return 0, json.dumps({"ok": False, "erreur": "x"})

    monkeypatch.setattr(R, "run_command", run)
    R.capture_ecran(f, t, repo, 1)
    assert cmds[0].startswith("construire ") and "usine-ecran-R09-" in cmds[0]
    cap = cmds[1]
    assert cap[cap.index("--page") + 1] == "index.html" and cap[-2:] == ["--mode", "statique"]
    assert cap[cap.index("--racine") + 1] == cmds[0].split(" ", 1)[1]
