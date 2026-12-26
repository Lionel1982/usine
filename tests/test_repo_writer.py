"""Lot F: the writer, the planner's checks and the relaunch (port of usine.py rediger / verifier_plan / increment_suivant /
a_decouper and of relance.py), on a throw-away git repository with fake models."""

import json
import os
import time

import pytest
from quality_helpers import git_repo, sh, write

from usine.repo import relaunch as RL
from usine.repo import writer as W
from usine.repo.factory import Factory

TEST_ADD = (
    "from calc import add\n\n"
    "# acceptance test of the item: the sum of two integers, negative numbers included\n"
    "assert add(2, 3) == 5\nassert add(-1, 1) == 0\nprint('ok')\n"
)
SPEC = "Écrire la fonction add(a, b) dans projets/calc/calc.py : elle renvoie la somme des deux nombres, négatifs compris."


@pytest.fixture
def repo(tmp_path):
    d = str(tmp_path / "repo")
    os.makedirs(d)
    git_repo(d)
    write(d, "README.md", "projet\n")
    write(d, ".gitignore", "__pycache__/\n")
    write(d, "projets/calc/__init__.py", "")
    write(d, "projets/calc/outils.py", "def moyenne(xs):\n    return sum(xs) / len(xs)\n")
    sh("git add -A", d)
    sh("git commit -q -m init", d)
    return d


def make(repo, tmp_path, items, answers=None, **conf):
    bl = tmp_path / "backlog.json"
    bl.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    base = {
        "app": "demo",
        "backlog": str(bl),
        "plan_requis": False,
        "exemples_tickets": [],
        "lier_node_modules": False,
        "pause_reseau_s": 0,
    }
    f = Factory(repo, tmp_path / "home", {**base, **conf})
    f.notes = []
    f._notify = f.notes.append
    answers = answers or {}
    f.calls = []

    def ollama(model, prompt, schema=None, **k):
        f.calls.append(schema)
        a = answers.get(schema)
        if callable(a):
            a = a()
        return json.dumps(a if a is not None else {"verdict": "ok", "problemes": []})

    f.ollama = ollama
    return f


def item(iid="E001", **kw):
    i = {"id": iid, "app": "demo", "statut": "valide", "priorite": "haute", "titre": "Additionner deux nombres", "resume": "add(a, b)"}
    i.update(kw)
    return i


PHASE1 = {"lire": ["projets/calc/outils.py"], "existant_a_reutiliser": [], "etapes": ["écrire add"], "risques": []}


def phase2(**kw):
    r = {
        "faisable": True,
        "titre": "Fonction add",
        "fichiers": ["projets/calc/calc.py"],
        "spec": SPEC,
        "test_chemin": "projets/calc/test_add.py",
        "test_contenu": TEST_ADD,
        "fini_item": True,
    }
    r.update(kw)
    return r


# ------------------------------------------------------------------------------------------------ writer
def test_writer_writes_a_ticket_and_commits_its_failing_test_on_the_ticket_branch(repo, tmp_path):
    f = make(repo, tmp_path, [item()], {"red_phase1": PHASE1, "red_phase2": phase2()})
    assert W.rediger(f, f.tickets())
    (t,) = f.tickets()
    assert t["id"] == "U01" and t["origine"] == "E001" and t["fichiers"] == ["projets/calc/calc.py"]
    assert t["fini_item"] is True and t["statut"] == "a_faire"
    assert t["controles"][0].endswith("projets/calc/test_add.py")
    assert any("-m py_compile projets/calc/calc.py" in c for c in t["controles"])
    c, o = sh("git show usine/U01:projets/calc/test_add.py", repo)
    assert c == 0 and "add(2, 3)" in o
    assert sh("git show usine/integration:projets/calc/test_add.py", repo)[0] != 0  # pending tests stay off the integration
    assert any("U01 écrit par le rédacteur" in n for n in f.notes)
    assert f.calls.count("verdict") == 1  # the auditor was asked


@pytest.mark.parametrize(
    "answer, refusal",
    [
        (phase2(test_contenu="assert 1 + 1 == 2, 'rien a verifier, ce test passe toujours sans le moindre changement'\n"), "PASSE déjà"),
        (
            phase2(
                test_contenu="import re\nsrc = open('projets/calc/calc.py').read()\nassert re.search(r'def add', src)\n# lecture du texte seulement\n"
            ),
            "ne fait que LIRE",
        ),
        (phase2(fichiers=["a.py", "b.py", "c.py", "d.py", "e.py"]), "1 à 4 fichiers"),
        (phase2(test_chemin="test_add.py"), "test_chemin"),
        (phase2(fichiers=["agents/x.py"]), "fichier interdit"),
    ],
)
def test_writer_refusals_count_one_failure_after_three_attempts(repo, tmp_path, answer, refusal):
    f = make(repo, tmp_path, [item()], {"red_phase1": PHASE1, "red_phase2": answer})
    assert W.rediger(f, f.tickets())  # True: retry at once with the next item
    assert f.tickets() == []
    assert W.echecs_red(f) == {"E001": 1}
    log = "".join(open(p, encoding="utf-8").read() for p in _journals(f))
    assert refusal in log
    assert len(os.listdir(W.red_dir(f))) >= 3  # the refused answers are kept


def _journals(f):
    out = []
    for dp, _, fs in os.walk(f.home):
        out += [os.path.join(dp, x) for x in fs if x.endswith(".jsonl")]
    return out


def test_writer_auditor_ko_refuses(repo, tmp_path):
    f = make(
        repo,
        tmp_path,
        [item()],
        {"red_phase1": PHASE1, "red_phase2": phase2(), "verdict": {"verdict": "ko", "problemes": ["teste autre chose"]}},
    )
    assert W.rediger(f, f.tickets())
    assert f.tickets() == [] and W.echecs_red(f) == {"E001": 1}
    assert not os.path.exists(os.path.join(f.DINT, "projets/calc/test_add.py"))  # the refused test is removed


def test_writer_unfeasible_stops_at_once(repo, tmp_path):
    f = make(repo, tmp_path, [item()], {"red_phase1": PHASE1, "red_phase2": {"faisable": False, "raison": "trop flou"}})
    assert W.rediger(f, f.tickets())
    assert f.calls.count("red_phase2") == 1 and W.echecs_red(f) == {"E001": 1}


def test_a_decouper_order_failures_dependencies_and_open_tickets(repo, tmp_path):
    items = [
        item("E001", priorite="moyenne"),
        item("E002", priorite="haute"),
        item("E003", apres=["E001"]),  # E001 not delivered yet
        item("E004", app="autre"),
        item("E005", statut="propose"),
        item("E006"),
        item("E007"),
    ]
    f = make(repo, tmp_path, items, exclus=["E007"])
    W.save_echecs(f, {"E006": 2})
    assert [i["id"] for i, _ in W.a_decouper(f, [])] == ["E002", "E001"]
    L = [{"id": "U01", "origine": "E002", "statut": "a_faire"}]  # a ticket in progress: wait for it
    assert [i["id"] for i, _ in W.a_decouper(f, L)] == ["E001"]
    L = [{"id": "U01", "origine": "E001", "statut": "fait", "fini_item": True}]
    assert "E003" in [i["id"] for i, _ in W.a_decouper(f, L)] and W.deps_ok(items[2], L)
    L = [{"id": "U01", "origine": "E001", "statut": "abandonne", "fini_item": True}]  # 13/12 (E173): abandoned, the item stays open
    assert "E001" in [i["id"] for i, _ in W.a_decouper(f, L)] and not W.deps_ok(items[2], L)


def test_plan_required_and_next_increment(repo, tmp_path):
    f = make(repo, tmp_path, [item()], plan_requis=True)
    assert W.a_decouper(f, []) == []  # no plan: a small model does not cut alone
    plan = "# Plan E001\nExistant : rien\n\n## Incrément 1 : add\nTest : `projets/calc/test_add.py`\n\n## Incrément 2 : sub\nx\n\n## Incrément 3 (Opus) : déploiement\ny\n"
    open(os.path.join(W.plans_dir(f), "E001.md"), "w", encoding="utf-8").write(plan)
    i = item()
    n, txt, tot, _ = W.increment_suivant(f, i, [])
    assert (n, tot) == (1, 3) and "projets/calc/test_add.py" in txt
    T = [{"id": "U01", "statut": "fait"}]
    assert W.increment_suivant(f, i, T)[0] == 2
    T = [
        {"id": "U01", "statut": "decoupe", "redecoupe": ["U02", "U03"]},
        {"id": "U02", "parent": "U01", "statut": "fait"},
        {"id": "U03", "parent": "U01", "statut": "a_faire"},
    ]
    assert W.increment_suivant(f, i, T)[0] == 1  # a split ticket counts when its LAST sub-ticket is delivered
    T[2]["statut"] = "fait"
    assert W.increment_suivant(f, i, T)[0] == 2
    T = [{"id": "U01", "statut": "fait"}, {"id": "U02", "statut": "a_valider", "integre": True}]
    assert W.increment_suivant(f, i, T) is None  # increment 3 is reserved for the supervisor


def test_verifier_plan_checks_without_ai(repo, tmp_path):
    f = make(repo, tmp_path, [item()])
    d = repo
    assert W.verifier_plan(f, "# Plan E001 BLOQUÉ : rien à faire\n", d) == []
    assert any("Incrément 1" in p for p in W.verifier_plan(f, "# Plan\nrien\n", d))
    plan = (
        "# Plan\nExistant : `projets/calc/outils.py` avec `moyenne(xs)`, `projets/calc/absent.py`, `fantome(x)`.\n\n"
        "## Incrément 1 : add\nFichiers : `projets/calc/calc.py`\nTest : `projets/calc/test_add.py`\n"
    )
    pb = W.verifier_plan(f, plan, d)
    assert any("absent.py" in p for p in pb)
    assert any("fantome" in p for p in pb)
    assert not any("moyenne" in p for p in pb)


# ------------------------------------------------------------------------------------------------ relaunch
def _bloque(f, tid, age_s):
    t = f.new_ticket(
        {
            "id": tid,
            "titre": "x",
            "statut": "bloque",
            "etat_final": "BLOCKED",
            "raison_blocage": "r",
            "essais": 6,
            "fichiers": ["a.py"],
            "spec": "s",
            "controles": ["c"],
        }
    )
    p = str(f.tk_dir / f"{tid}.json")
    os.utime(p, (time.time() - age_s, time.time() - age_s))
    return t


def test_watchdog_actions_in_order_then_restart(repo, tmp_path):
    f = make(repo, tmp_path, [], garde_min=60, garde_pas_min=20)
    _bloque(f, "U01", 3 * 3600)
    _bloque(f, "U02", 2 * 3600)
    W.save_echecs(f, {"plan_E1": 2, "E2": 2})
    fe = str(tmp_path / "etat.json")
    etat = {"secours_E1": True}
    assert RL.chien_de_garde(f, etat, fe)  # 1. planner failures reset, second chance reopened
    assert W.echecs_red(f) == {"E2": 2} and "secours_E1" not in etat
    assert not RL.chien_de_garde(f, etat, fe)  # 20 min between two actions
    etat["garde_ts"] = 0
    assert RL.chien_de_garde(f, etat, fe) and W.echecs_red(f) == {}  # 2. writer re-armed
    etat["garde_ts"] = 0
    assert RL.chien_de_garde(f, etat, fe) and etat["arbitre_large"]  # 3. analysts and wide arbiter
    etat["garde_ts"] = 0
    os.makedirs(f.mem_dir / "U02", exist_ok=True)
    (f.mem_dir / "U02" / "tentatives.jsonl").write_text("{}\n", encoding="utf-8")
    assert RL.chien_de_garde(f, etat, fe)  # 4. the latest blocked ticket restarts from zero, whole-file edit
    t2 = next(t for t in f.tickets() if t["id"] == "U02")
    assert t2["statut"] == "a_faire" and t2["essais"] == 0 and t2["_edit_format_suivant"] == "whole" and "etat_final" not in t2
    assert not (f.mem_dir / "U02" / "tentatives.jsonl").exists()
    assert not RL.chien_de_garde(f, etat, fe) and etat["garde_niveau"] == 0  # a ticket moved: the watchdog starts over
    p2 = str(f.tk_dir / "U02.json")
    os.utime(p2, (time.time() - 7200, time.time() - 7200))
    etat.update(garde_ts=0, garde_niveau=4)
    with pytest.raises(SystemExit):  # 5. restart (the launcher starts it again)
        RL.chien_de_garde(f, etat, fe)
    assert sum("Chien de garde" in n for n in f.notes) == 5


def test_watchdog_quiet_while_tickets_move(repo, tmp_path):
    f = make(repo, tmp_path, [])
    f.new_ticket({"id": "U01", "titre": "x", "statut": "a_faire"})
    etat = {"garde_niveau": 3}
    assert not RL.chien_de_garde(f, etat, str(tmp_path / "e.json"))
    assert etat["garde_niveau"] == 0


def test_relaunch_arbiter_validates_two_proposals(repo, tmp_path):
    items = [
        item("E1", statut="propose", priorite="moyenne", cree="2026-12-01"),
        item("E2", statut="propose", priorite="haute", cree="2026-12-05"),
        item("E3", statut="propose", priorite="moyenne", cree="2026-11-01"),
        item("E4", statut="propose", priorite="basse", cree="2026-10-01"),
        item("E5", statut="propose", priorite="haute", app="autre"),
    ]
    f = make(repo, tmp_path, items, chien_de_garde=False)
    assert RL.relancer(f)
    b = json.load(open(f.conf["backlog"], encoding="utf-8"))["items"]
    assert [x["id"] for x in b if x["statut"] == "valide"] == ["E2", "E3"]
    assert any("l'arbitre valide E2" in n for n in f.notes)
    assert not RL.relancer(f)  # once every relance_min minutes
    # no analysts command configured: nothing else runs
    st = json.load(open(f.mem_dir / "_relance" / "etat.json", encoding="utf-8"))
    st["dernier"] = 0
    json.dump(st, open(f.mem_dir / "_relance" / "etat.json", "w", encoding="utf-8"))
    b2 = json.load(open(f.conf["backlog"], encoding="utf-8"))
    for x in b2["items"]:
        x["statut"] = "valide"
    json.dump(b2, open(f.conf["backlog"], "w", encoding="utf-8"))
    assert not RL.relancer(f)


def test_relaunch_planner_second_chance(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path, [item("E1")], chien_de_garde=False)
    W.save_echecs(f, {"plan_E1": 2, "E1": 1})
    seen = []
    monkeypatch.setattr(W, "planifier", lambda f_, i, mod=None, sortie=None: seen.append((i["id"], mod)) or True)
    assert RL.relancer(f)
    assert seen == [("E1", "qwen3-coder:30b")] and W.echecs_red(f) == {}
    W.save_echecs(f, {"plan_E1": 2})
    assert not RL.relancer(f) or seen == [("E1", "qwen3-coder:30b")]  # one second chance per item


def test_when_empty_order(repo, tmp_path, monkeypatch):
    f = make(repo, tmp_path, [])
    f.attendre_studio = lambda: None
    order = []
    monkeypatch.setattr(W, "rediger", lambda f_, L: order.append("rediger") or False)
    monkeypatch.setattr(W, "a_planifier", lambda f_, L: order.append("a_planifier") or [item()])
    monkeypatch.setattr(W, "planifier", lambda f_, i, **k: order.append("planifier") or False)
    assert RL.when_empty(f, [])
    assert order == ["rediger", "a_planifier", "planifier"]
    f.conf["redacteur"] = False
    assert not RL.when_empty(f, [])


# ------------------------------------------------------------------------------------------------ planner
GOOD_PLAN = (
    "# Plan E001 : additionner\nExistant : `projets/calc/outils.py` avec `moyenne(xs)`.\n\n"
    "## Incrément 1 : fonction add\nFichiers : `projets/calc/calc.py` (nouveau)\nTest : `projets/calc/test_add.py`\nadd(a, b) renvoie la somme.\n"
)


def test_planner_refused_then_written_then_writer_follows_the_plan(repo, tmp_path):
    plans = iter(["```markdown\n# Plan\nrien\n```", GOOD_PLAN])
    f = make(
        repo,
        tmp_path,
        [item()],
        {
            "lire": {"lire": ["projets/calc/outils.py"]},
            None: lambda: next(plans),
            "red_phase1": PHASE1,
            "red_phase2": phase2(test_chemin=""),
        },
        plan_requis=True,
    )
    f.ollama_raw = f.ollama
    f.ollama = lambda model, prompt, schema=None, **k: next(plans) if schema is None else f.ollama_raw(model, prompt, schema=schema, **k)
    assert [i["id"] for i in W.a_planifier(f, [])] == ["E001"]
    assert W.planifier(f, item())
    txt = open(os.path.join(W.plans_dir(f), "E001.md"), encoding="utf-8").read()
    assert txt.startswith("# Plan E001") and "planificateur local" in txt
    assert W.a_planifier(f, []) == []  # a plan exists
    assert W.rediger(f, f.tickets())  # the test path comes from the plan, not from the model
    (t,) = f.tickets()
    assert t["titre"].startswith("E001-1 ") and t["controles"][0].endswith("projets/calc/test_add.py") and t["fini_item"] is True


def test_planner_three_refusals_count_a_plan_failure(repo, tmp_path):
    f = make(repo, tmp_path, [item()], {"lire": {"lire": []}})
    f.ollama_raw = f.ollama
    f.ollama = lambda model, prompt, schema=None, **k: (
        "# Plan\nrien\n" if schema is None else f.ollama_raw(model, prompt, schema=schema, **k)
    )
    assert not W.planifier(f, item())
    assert W.echecs_red(f) == {"plan_E001": 1}
