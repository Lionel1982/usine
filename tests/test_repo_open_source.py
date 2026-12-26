"""16/12: two mechanisms taken from open source agents (OpenHands): a loop detector that also sees an error coming back
between other ones, and lessons scoped to the files they name (OpenHands « path rules »)."""

from test_repo_loop import make, repo  # noqa: F401

from usine.repo import guards as G
from usine.repo import roles as R


def test_same_error_three_times_is_a_loop():
    assert G.is_looping(["a", "a", "a"])
    assert G.is_looping(["x", "a", "a", "a"])


def test_error_coming_back_between_other_errors_is_a_loop():
    assert G.is_looping(["a", "b", "a", "b", "a"])  # ping-pong: fixing one breaks the other
    assert G.is_looping(["a", "a", "b", "a"])


def test_progressing_attempts_are_not_a_loop():
    assert not G.is_looping([])
    assert not G.is_looping(["a", "a"])
    assert not G.is_looping(["a", "b", "a", "b"])
    assert not G.is_looping(["a", "a", "b", "c"])  # the old error is gone
    assert not G.is_looping(["a", "a", "b", "c", "d", "a"])  # too old to count


LESSONS = [
    "Ne redéclare jamais une variable déjà déclarée.",
    "Dans server.js, ajoute les routes avant la route générique.",
    "Ne modifie pas d'autres routes dans `workflows.js`.",
    "Avec Three.js ou Node.js, vérifie les imports.",
    "Le fichier de test doit être en .mjs.",
]


def test_lessons_naming_other_files_are_left_out():
    kept = G.lessons_for(LESSONS, "fichiers : src/api/server.js", 25)
    assert kept == [LESSONS[0], LESSONS[1], LESSONS[3], LESSONS[4]]
    assert G.lessons_for(LESSONS, "projets/calc/calc.py", 25) == [LESSONS[0], LESSONS[3], LESSONS[4]]


def test_the_limit_applies_after_the_selection():
    assert G.lessons_for(LESSONS, "workflows.js", 2) == [LESSONS[0], LESSONS[2]]


def test_developer_prompt_only_carries_lessons_that_concern_the_ticket(repo, tmp_path):  # noqa: F811
    f = make(repo, tmp_path, pieges=True, pieges_max=2)
    f.pieges.parent.mkdir(parents=True, exist_ok=True)
    # the oldest lesson is general: the two newer ones name a file this ticket does not touch
    f.pieges.write_text("- Lecon generale ancienne.\n- Piege de server.js.\n- Piege de workflows.js.\n", encoding="utf-8")
    t = {"id": "U9", "titre": "x", "spec": "s", "fichiers": ["projets/calc/calc.py"], "controles": []}
    p = R.prompt_developpeur(f, t, repo, "")
    assert "Lecon generale ancienne." in p and "server.js" not in p and "workflows.js" not in p
