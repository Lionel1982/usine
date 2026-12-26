"""16/12: a bug of the factory's own code is repaired by the factory, or handed to the workshop. No real model here."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

from usine import atelier, selfheal

ERROR = (
    "TypeError: greet() got an unexpected keyword argument 'loud'\nTraceback (most recent call last):\n"
    '  File "C:\\x\\src\\usine\\caller.py", line 5, in call\n    return greet("a", loud=True)\n'
)


def repo_with_a_bug(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src" / "usine").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src" / "usine" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "usine" / "caller.py").write_text(
        'def greet(name):\n    return name\n\n\ndef call():\n    return greet("a", loud=True)\n', encoding="utf-8"
    )
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    return repo


def fake_usine(tmp_path: Path):
    (tmp_path / "home").mkdir()
    return SimpleNamespace(
        settings=SimpleNamespace(home=tmp_path / "home"), store=SimpleNamespace(get=lambda *_: None), gate=None
    )


def crash():
    return {**selfheal.parse(ERROR), "tasks": [{"task": "tsk_1", "ticket": "tkt_1"}]}


def fix(test_body: str):
    def fixer(usine, c, files, refused):
        fixed = files["src/usine/caller.py"].replace("def greet(name):", "def greet(name, loud=False):")
        return {"src/usine/caller.py": fixed, selfheal.test_path(c): test_body}

    return fixer


PROOF = "from usine.caller import call\n\n\ndef test_call():\n    assert call() == 'a'\n"


def test_only_a_bug_of_our_own_code_is_a_crash():
    assert selfheal.parse(ERROR)["frames"][-1] == ("src/usine/caller.py", 5, "call")
    assert selfheal.parse("out of bounds: x = 1") is None
    assert selfheal.parse(ERROR.replace("TypeError", "ConnectionError")) is None
    assert selfheal.parse(ERROR.replace("src\\usine", "lib\\other")) is None


def test_a_proven_repair_is_committed(tmp_path):
    repo, u = repo_with_a_bug(tmp_path), fake_usine(tmp_path)
    assert selfheal.heal(u, crash(), repo=repo, fixer=fix(PROOF)) == "corrigee"
    assert "loud=False" in (repo / "src" / "usine" / "caller.py").read_text(encoding="utf-8")
    log = subprocess.run(["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True).stdout
    assert "Auto-r" in log
    assert "corrigé" in atelier.subject(u.settings.home, "tkt_1")["verdict"]


def test_a_repair_whose_test_proves_nothing_is_refused_and_handed_over(tmp_path):
    repo, u = repo_with_a_bug(tmp_path), fake_usine(tmp_path)
    empty = "def test_nothing():\n    assert True\n"
    assert selfheal.heal(u, crash(), repo=repo, fixer=fix(empty)) == "abandonnee"
    assert "loud=False" not in (repo / "src" / "usine" / "caller.py").read_text(encoding="utf-8")
    assert atelier.subject(u.settings.home, "tkt_1")["correction"] == "demandee"
    assert atelier.requests_file(u.settings.home).exists()


def test_the_guards_cannot_be_rewritten_and_a_test_is_required():
    c = crash()
    files = {"src/usine/selfheal.py": "A = 1\n", "src/usine/caller.py": "B = 1\n"}
    answer = {"edits": [{"path": "src/usine/selfheal.py", "find": "A = 1", "replace": "A = 2"}]}
    _, problems = selfheal.proposal_problems(files, answer, c)
    assert any("may only change" in p for p in problems) and any("write the test" in p for p in problems)


def test_a_crash_older_than_the_code_is_only_tried_again(tmp_path, monkeypatch):
    u, retried = fake_usine(tmp_path), []
    u.engine = SimpleNamespace(retry_task=lambda task, **kw: retried.append(task))
    monkeypatch.setattr(selfheal, "crashes", lambda store: {"s": {**crash(), "at": 10.0}})
    monkeypatch.setattr(selfheal, "heal", lambda *a: (_ for _ in ()).throw(AssertionError("no repair for an old crash")))
    selfheal.tick(u, lambda: None, "", since=20.0)
    assert retried == ["tsk_1"]


def test_the_proposal_is_really_asked_of_the_model(tmp_path, monkeypatch):
    """16/12: the first live trial died before any model was asked, because every test above replaced the asking."""
    import json

    from usine.builtins import llm

    answer = {
        "summary": "accept loud",
        "edits": [{"path": "src/usine/caller.py", "find": "def greet(name):", "replace": "def greet(name, loud=False):"}],
        "files": [{"path": selfheal.test_path(crash()), "content": PROOF}],
    }
    monkeypatch.setattr(
        llm, "ask_model", lambda *a, **k: SimpleNamespace(text=json.dumps(answer), raw={}, retried_without_format=False)
    )
    files = selfheal.sources(repo_with_a_bug(tmp_path))
    changed = selfheal.ask_fixer(fake_usine(tmp_path), crash(), files, "")
    assert "loud=False" in changed["src/usine/caller.py"] and selfheal.test_path(crash()) in changed


def test_nothing_is_asked_while_the_card_is_taken(tmp_path):
    u = fake_usine(tmp_path)
    u.gate = SimpleNamespace(blocked=lambda: ("media", "video"), unload_ollama=lambda: [])

    def never(*_):
        raise AssertionError("the model must not be asked")

    assert selfheal.heal(u, crash(), repo=repo_with_a_bug(tmp_path), fixer=never) == "attente"
    assert selfheal.state(u.settings.home)[crash()["sig"]]["attempts"] == 0


def test_an_import_from_the_wrong_module_is_pointed_at_the_right_one():
    files = {"src/usine/adapters/base.py": "class RunContext:\n    pass\n", "src/usine/contracts.py": "class Task:\n    pass\n"}
    src = "from usine.context import RunContext\nfrom usine.contracts import RunContext, Task\nfrom usine import contracts\n"
    assert selfheal.right_imports(files, src) == (
        "from usine.adapters.base import RunContext\nfrom usine.adapters.base import RunContext\n"
        "from usine.contracts import Task\nfrom usine import contracts\n"
    )
