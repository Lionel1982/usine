"""Writer reliability (16 Dec 2026): 459 refusals in the journal, 37 tickets written for 145 abandons.

Four changes, each tested here before the code (they must fail today):
1. the abandon event says WHY (dominant cause + count per cause);
2. the phase-2 prompt is bounded before the call (46 'prompt longer than context' refusals);
3. a truncated or looping answer lowers the next call's budget and asks for a SHORT answer;
4. the same guard refusal twice gives the third attempt the exact reason and a valid example test of the repo.
The model is scripted: no GPU, no network.
"""

import json
import os

import pytest
from quality_helpers import git_repo, sh, write

from usine.repo import writer as W
from usine.repo import writer_reliability as WR
from usine.repo.factory import Factory

TEST_ADD = (
    "from calc import add\n\n"
    "# acceptance test of the item: the sum of two integers, negative numbers included\n"
    "assert add(2, 3) == 5\nassert add(-1, 1) == 0\nprint('ok')\n"
)
SPEC = "Écrire la fonction add(a, b) dans projets/calc/calc.py : elle renvoie la somme des deux nombres, négatifs compris."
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


@pytest.fixture
def repo(tmp_path):
    d = str(tmp_path / "repo")
    os.makedirs(d)
    git_repo(d)
    write(d, "README.md", "projet\n")
    write(d, ".gitignore", "__pycache__/\n")
    write(d, "projets/calc/__init__.py", "")
    write(d, "projets/calc/outils.py", "def moyenne(xs):\n    return sum(xs) / len(xs)\n")
    write(d, "tests/exemple_valide.mjs", "import assert from 'node:assert';\nassert.equal(1 + 1, 2);\nconsole.log('ok');\n")
    sh("git add -A", d)
    sh("git commit -q -m init", d)
    return d


def make(repo, tmp_path, script, **conf):
    """script: list of answers (dict -> JSON, str -> raw text, Exception -> raised), consumed in order for phase 2;
    phase 1 and the auditor always answer fine. Every call is recorded in f.calls as (schema, max_tokens, ctx, prompt)."""
    bl = tmp_path / "backlog.json"
    bl.write_text(json.dumps({"items": [{"id": "E001", "app": "demo", "statut": "valide", "priorite": "haute", "titre": "Additionner", "resume": "add(a, b)"}]}), encoding="utf-8")
    base = {"app": "demo", "backlog": str(bl), "plan_requis": False, "exemples_tickets": [], "lier_node_modules": False, "pause_reseau_s": 0}
    f = Factory(repo, tmp_path / "home", {**base, **conf})
    f.notes = []
    f._notify = f.notes.append
    f.calls = []
    answers = list(script)

    def ollama(model, prompt, schema=None, max_tokens=3000, ctx=32768, **k):
        f.calls.append((schema, max_tokens, ctx, prompt))
        if schema == "red_phase1":
            return json.dumps(PHASE1)
        if schema == "red_phase2":
            a = answers.pop(0) if answers else phase2()
            if isinstance(a, Exception):
                raise a
            return a if isinstance(a, str) else json.dumps(a)
        return json.dumps({"verdict": "ok", "problemes": []})

    f.ollama = ollama
    return f


def events(f, etape):
    out = []
    for dp, _, fs in os.walk(f.home):
        for x in fs:
            if x.endswith(".jsonl"):
                for line in open(os.path.join(dp, x), encoding="utf-8"):
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("etape") == etape:
                        out.append(e)
    return out


# ------------------------------------------------------------------ 1. the abandon says why


def test_classify_refusal_groups_the_real_messages():
    assert WR.refusal_cause("reponse illisible ou coupee : Unterminated string starting at: line 1 column 40 (char 39)") == "json_coupe"
    assert WR.refusal_cause('reponse illisible ou coupee : ollama HTTP 500: {"error":"prediction aborted, token repeat limit reached"}') == "repetition"
    assert WR.refusal_cause("reponse illisible ou coupee : ollama HTTP 400: the prompt is longer than the context length") == "contexte_plein"
    assert WR.refusal_cause("le test lui-même ne compile pas :\nSyntaxError") == "test_ne_compile_pas"
    assert WR.refusal_cause("le test ne fait que LIRE le texte des fichiers") == "test_lit_le_texte"
    assert WR.refusal_cause("tests/x.mjs existe déjà : choisis un autre nom") == "test_existe_deja"
    assert WR.refusal_cause("auditeur : le test attend un autre nom de fonction") == "auditeur"
    assert WR.refusal_cause("quelque chose d'inconnu") == "autre"


def test_the_abandon_event_names_the_dominant_cause_and_counts_each_cause(repo, tmp_path):
    f = make(repo, tmp_path, [phase2(test_contenu="assert 1 + 1 == 2, 'rien a verifier, ce test passe toujours sans le moindre changement'\n")] * 3)
    assert W.rediger(f, f.tickets())
    (ev,) = events(f, "redacteur_abandon")
    assert ev["cause"] == "test_passe_deja" and ev["causes"] == {"test_passe_deja": 3} and ev["echecs"] == 1


def test_the_abandon_cause_counts_mixed_refusals(repo, tmp_path):
    cut = '{"titre": "Fonction add", "spec": "une chaine qui ne se termine'
    f = make(repo, tmp_path, [cut, cut, phase2(fichiers=["a.py", "b.py", "c.py", "d.py", "e.py"])])
    assert W.rediger(f, f.tickets())
    (ev,) = events(f, "redacteur_abandon")
    assert ev["cause"] == "json_coupe" and ev["causes"] == {"json_coupe": 2, "trop_de_fichiers": 1}


# ------------------------------------------------------------------ 2. the prompt is bounded before the call


def test_fit_prompt_leaves_a_prompt_that_fits_untouched():
    parts = {"fixed": "x" * 1000, "files_read": "y" * 1000, "repo_files": "z" * 1000}
    assert WR.fit_prompt(parts, budget_chars=10000) == parts


def test_fit_prompt_shrinks_the_files_read_first_then_the_repo_listing_and_never_the_fixed_part():
    parts = {"fixed": "x" * 4000, "files_read": "y" * 20000, "repo_files": "z" * 6000}
    out = WR.fit_prompt(parts, budget_chars=10000)
    assert out["fixed"] == parts["fixed"]
    assert sum(len(v) for v in out.values()) <= 10000
    assert len(out["files_read"]) < len(parts["files_read"])
    parts2 = {"fixed": "x" * 4000, "files_read": "y" * 500, "repo_files": "z" * 20000}
    out2 = WR.fit_prompt(parts2, budget_chars=10000)
    assert sum(len(v) for v in out2.values()) <= 10000 and out2["files_read"] == parts2["files_read"]


def test_fit_prompt_says_what_it_cut():
    out = WR.fit_prompt({"fixed": "x" * 100, "files_read": "y" * 20000, "repo_files": ""}, budget_chars=5000)
    assert "coupé" in out["files_read"]


def test_a_huge_file_does_not_make_the_phase_2_prompt_exceed_the_context(repo, tmp_path):
    write(repo, "projets/calc/gros.py", "# ligne\n" * 40000)
    sh("git add -A", repo)
    sh("git commit -q -m gros", repo)
    f = make(repo, tmp_path, [phase2()])
    f.ollama_phase1 = None
    orig = f.ollama

    def ollama(model, prompt, schema=None, **k):
        if schema == "red_phase1":
            return json.dumps({**PHASE1, "lire": ["projets/calc/gros.py", "projets/calc/outils.py"]})
        return orig(model, prompt, schema=schema, **k)

    f.ollama = ollama
    assert W.rediger(f, f.tickets())
    prompts = [c[3] for c in f.calls if c[0] == "red_phase2"]
    assert prompts and all(len(p) <= WR.prompt_budget_chars(32768, 16000) for p in prompts)


def test_the_budget_follows_the_context_and_the_answer_size():
    assert WR.prompt_budget_chars(32768, 16000) < WR.prompt_budget_chars(32768, 6000)
    assert WR.prompt_budget_chars(32768, 16000) > 20000


# ------------------------------------------------------------------ 3. truncated or looping answer: shorter next time


def test_a_cut_answer_lowers_the_budget_of_the_next_call_and_asks_for_a_short_answer(repo, tmp_path):
    cut = '{"titre": "Fonction add", "spec": "une chaine qui ne se termine'
    f = make(repo, tmp_path, [cut, phase2()])
    assert W.rediger(f, f.tickets())
    phase2_calls = [c for c in f.calls if c[0] == "red_phase2"]
    assert len(phase2_calls) == 2
    assert phase2_calls[1][1] < phase2_calls[0][1]
    assert "COURTE" in phase2_calls[1][3] or "courte" in phase2_calls[1][3]


def test_a_looping_answer_is_not_asked_the_same_way_again(repo, tmp_path):
    from usine.adapters.base import AdapterError

    loop = AdapterError('ollama HTTP 500: {"error":"prediction aborted, token repeat limit reached"}')
    f = make(repo, tmp_path, [loop, phase2()])
    assert W.rediger(f, f.tickets())
    phase2_calls = [c for c in f.calls if c[0] == "red_phase2"]
    assert len(phase2_calls) == 2
    assert phase2_calls[1][3] != phase2_calls[0][3] and "répét" in phase2_calls[1][3]


def test_shrunk_budget_never_goes_below_a_floor():
    assert WR.next_max_tokens(16000, "json_coupe") < 16000
    assert WR.next_max_tokens(2500, "json_coupe") >= 2000
    assert WR.next_max_tokens(16000, "test_ne_compile_pas") == 16000


# ------------------------------------------------------------------ 4. the same refusal twice: precise reason + a valid example


def test_after_the_same_guard_refusal_twice_the_third_attempt_gets_an_example_test_of_the_repo(repo, tmp_path):
    bad = phase2(test_contenu="assert 1 + 1 == 2, 'rien a verifier, ce test passe toujours sans le moindre changement'\n")
    f = make(repo, tmp_path, [bad, bad, phase2()], exemples_tests=["tests/exemple_valide.mjs"])
    assert W.rediger(f, f.tickets())
    third = [c for c in f.calls if c[0] == "red_phase2"][2][3]
    assert "EXEMPLE DE TEST VALIDE" in third and "node:assert" in third


def test_no_example_is_added_after_a_single_refusal_or_for_a_different_cause(repo, tmp_path):
    a = phase2(test_contenu="assert 1 + 1 == 2, 'rien a verifier, ce test passe toujours sans le moindre changement'\n")
    b = phase2(fichiers=["a.py", "b.py", "c.py", "d.py", "e.py"])
    f = make(repo, tmp_path, [a, b, phase2()], exemples_tests=["tests/exemple_valide.mjs"])
    assert W.rediger(f, f.tickets())
    third = [c for c in f.calls if c[0] == "red_phase2"][2][3]
    assert "EXEMPLE DE TEST VALIDE" not in third


def test_repeated_cause_is_detected():
    assert WR.repeated_cause(["test_passe_deja", "test_passe_deja"]) == "test_passe_deja"
    assert WR.repeated_cause(["test_passe_deja", "trop_de_fichiers"]) == ""
    assert WR.repeated_cause(["json_coupe"]) == ""
    assert WR.repeated_cause([]) == ""
