"""13/12 (U242, R34): a split ticket always ended « test introuvable », because the parent's acceptance test stayed on the parent's
branch while the last sub-ticket was asked to pass it. Real git repository, fake model."""

import json

from quality_helpers import sh, write
from test_repo_loop import PY, TEST_OK, make, repo, ticket  # noqa: F401

from usine.repo import loop as LP
from usine.repo import roles as R
from usine.repo import workspace as WS

TC = "projets/calc/test_calc.py"


def sub_ticket(n, name):
    return {
        "titre": f"partie {n}",
        "fichiers": ["projets/calc/calc.py"],
        "spec": f"Écrire la fonction {name}(a, b) dans projets/calc/calc.py, qui renvoie la somme de a et b, négatifs compris.",
        "test_chemin": f"projets/calc/test_{name}.py",
        "test_contenu": f"import os, sys\nsys.path.insert(0, os.path.dirname(__file__))\nfrom calc import {name}\nassert {name}(2, 3) == 5\n",
    }


def test_the_last_sub_ticket_holds_the_parent_test(repo, tmp_path):  # noqa: F811
    f = make(repo, tmp_path, redecouper=True, python=PY.strip('"'))
    di = WS.integration(f)
    write(di, TC, TEST_OK)
    WS.test_sur_branche(f, "U01", [TC], di, "test de U01")
    t = ticket(f, "U01", controles=[f"{PY} {TC}"], fichiers=["projets/calc/calc.py"])
    d, _ = WS.copie(f, t)
    seen = []

    def ollama(model, prompt, **k):
        seen.append(prompt)
        return json.dumps({"sous_tickets": [sub_ticket(1, "plus"), sub_ticket(2, "somme")]})

    f.ollama = ollama
    assert R.redecouper(f, t, d, f.tickets())
    assert "assert add(2, 3) == 5" in seen[0]  # the model sees the parent's real test, not an unrelated example
    first, last = t["redecoupe"]
    assert sh(f"git cat-file -e usine/{last}:{TC}", repo)[0] == 0
    assert sh(f"git cat-file -e usine/{first}:{TC}", repo)[0] != 0
    tl = next(x for x in f.tickets() if x["id"] == last)
    d, _ = WS.copie(f, tl)
    assert LP.test_introuvable(tl, d) == []
    assert sh("git status --porcelain", di)[1].strip() == ""  # nothing left behind in the integration's copy
