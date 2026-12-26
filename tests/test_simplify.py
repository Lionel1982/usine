"""Simplification du code : règles nano-skill, mesures, décision, processus isolé avec le moteur de vérification NVIDIA."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from usine import simplify, skill_docs
from usine.builtins import software

N = 30
LIVE_TOOL = Path(__file__).resolve().parents[2] / "usine-platform" / ".home" / "sandbox" / "nanolize" / simplify.PIN[:12]
ROOT = Path(__file__).resolve().parents[1]


def _project(root: Path) -> None:
    """Un petit projet git : six fonctions qui répètent le même bloc, et leurs tests."""
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    body = "\n\n".join(
        f"def total_{i}(rows):\n    out = 0\n    for row in rows:\n        if row is None:\n            continue\n        if not isinstance(row, (int, float)):\n"
        f"            raise TypeError('bad row')\n        out = out + row * {i + 1}\n    result = out\n    return result\n" for i in range(N)
    )
    (root / "src" / "calc.py").write_text(body, encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent / 'src'))\nimport calc\n"
        "def test_all():\n    for i in range(30):\n        assert getattr(calc, f'total_{i}')([1, None, 2]) == 3 * (i + 1)\n"
        "def test_type():\n    import pytest\n    with pytest.raises(TypeError):\n        calc.total_0(['x'])\n", encoding="utf-8")
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "init"]):
        subprocess.run(["git", *cmd], cwd=root, check=True, capture_output=True)


SIMPLE = (
    "def _total(rows, k):\n    out = 0\n    for row in rows:\n        if row is None:\n            continue\n        if not isinstance(row, (int, float)):\n"
    "            raise TypeError('bad row')\n        out += row * k\n    return out\n\n"
    + "\n".join(f"def total_{i}(rows):\n    return _total(rows, {i + 1})\n" for i in range(N))
)

needs_tool = pytest.mark.skipif(not (os.environ.get("USINE_NANOLIZE_TOOL") or LIVE_TOOL.exists()), reason="nanolize non installé (usine nano-setup)")


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.setenv("USINE_NANOLIZE_TOOL", os.environ.get("USINE_NANOLIZE_TOOL") or str(LIVE_TOOL))


def test_nano_rules_reach_every_code_writing_prompt():
    assert simplify.RULES in software.SYSTEM
    assert "no abstraction before a second caller" in software.SYSTEM
    assert "Apache" in (ROOT / "src/usine/nano_skill/NOTICE.md").read_text(encoding="utf-8")
    assert "Reuse Ladder" in (ROOT / "src/usine/nano_skill/SKILL.md").read_text(encoding="utf-8")


def test_skills_parse_and_name_the_new_capabilities():
    for name in ("nano-coding", "simplifier-un-projet"):
        doc = skill_docs.parse((ROOT / "examples/skills" / name / "SKILL.md").read_text(encoding="utf-8"))
        assert doc.name == name and doc.status == "approved"
    assert skill_docs.parse((ROOT / "examples/skills/simplifier-un-projet/SKILL.md").read_text(encoding="utf-8")).tools == ["code.measure", "code.simplify"]


def test_components_and_taxonomy_declare_the_capabilities():
    import tomllib

    from usine import capability_taxonomy

    for cid, cap in (("code-measure", "code.measure"), ("code-simplifier", "code.simplify")):
        m = tomllib.loads((ROOT / f"src/usine/components/builtin.{cid}.toml").read_text(encoding="utf-8"))
        assert m["capabilities"][0]["name"] == cap
        module, _, fn = m["execution"]["config"]["callable"].partition(":")
        assert callable(getattr(__import__(module, fromlist=[fn]), fn))
    assert "code.simplify" in open(capability_taxonomy.__file__, encoding="utf-8").read()


def test_measure_counts_duplication_and_separates_tests(tmp_path, monkeypatch):
    monkeypatch.delenv("USINE_NANOLIZE_TOOL", raising=False)
    _project(tmp_path)
    m = simplify.measure(tmp_path)
    assert m["files"] == 1 and m["test_files"] == 1
    assert m["tokens_source"].startswith("estimé")  # sans outil installé, la mesure se dit estimée
    assert m["duplication"] > 0.5 and simplify.worth_it(m)
    small = tmp_path / "small"
    small.mkdir()
    (small / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    assert simplify.worth_it(simplify.measure(small)) == ""


def test_dependencies_ignore_stdlib_and_local_modules(tmp_path):
    (tmp_path / "util.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("import os, json, util\nimport requests\nfrom numpy import array\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname="a"\ndependencies=["requests>=2"]\n', encoding="utf-8")
    d = simplify.measure(tmp_path)["dependencies"]
    assert d["importees"] == ["numpy", "requests"] and d["declarees"] == ["requests"] and d["count"] == 2


def test_decision_never_rewards_fewer_lines_alone():
    before = {"tokens": 1000, "code_lines": 100, "dependencies": {"count": 1}}
    ok = {"status": "checks_passed", "issues": []}
    assert simplify.decide(before, {"tokens": 900, "code_lines": 80, "dependencies": {"count": 1}}, ok)[0] == "accepted"
    assert simplify.decide(before, {"tokens": 1000, "code_lines": 40, "dependencies": {"count": 1}}, ok)[0] == "neutral"  # moins de lignes, mêmes tokens
    assert simplify.decide(before, {"tokens": 900, "code_lines": 80, "dependencies": {"count": 2}}, ok)[0] == "rejected"
    assert simplify.decide(before, {"tokens": 10, "code_lines": 1, "dependencies": {"count": 1}}, {"status": "unverified", "issues": [{"code": "original_tests_changed", "paths": ["t.py"]}]})[0] == "rejected"
    assert simplify.decide(before, {"tokens": 10, "code_lines": 1, "dependencies": {"count": 1}}, None)[0] == "rejected"


def test_triage_ranks_scopes_and_skips_small_ones(tmp_path):
    _project(tmp_path)
    (tmp_path / "src" / "tiny.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    t = simplify.triage(tmp_path)
    assert [x["scope"] for x in t] == ["src/calc.py"] and t[0]["gain_max_tokens"] > 0


def test_default_checks_pick_the_tests_of_the_scope(tmp_path):
    _project(tmp_path)
    c = simplify.default_checks(tmp_path, ["src/calc.py"], "py")
    assert c[0]["argv"][-1] == "tests/test_calc.py" and c[0]["compare"] == "exit"
    assert simplify.parse_check("python -m pytest -q", "py")["argv"][0] == "py"


def test_no_checks_no_simplification(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        simplify.open_job(tmp_path / "home", tmp_path, ["a.py"])


def _author(text: str, extra: dict | None = None):
    def write(job):
        cand = Path(job["dir"]) / "cand"
        (cand / "src" / "calc.py").write_text(text, encoding="utf-8")
        for rel, content in (extra or {}).items():
            (cand / rel).write_text(content, encoding="utf-8")
        return 321
    return write


@needs_tool
def test_real_simplification_is_verified_measured_and_isolated(tool, tmp_path):
    proj, home = tmp_path / "proj", tmp_path / "home"
    _project(proj)
    before_bytes = (proj / "src" / "calc.py").read_bytes()
    rep = simplify.run(home, proj, ["src/calc.py"], _author(SIMPLE), python=sys.executable)
    assert rep["verdict"] == "accepted", rep
    assert rep["mesures"]["tokens"]["ecart"] < 0 and rep["tokens_source"].startswith("mesuré")
    assert rep["verification"]["statut"] == "checks_passed" and rep["tokens_agent"]["valeur"] == 321
    assert (proj / "src" / "calc.py").read_bytes() == before_bytes  # l'original n'est jamais touché
    assert (proj / ".git").exists() and subprocess.run(["git", "branch", "--list", rep["branche"]], cwd=proj, capture_output=True, text=True).stdout.strip()
    assert (Path(home) / "simplify" / "jobs" / rep["id"] / "report.md").exists()
    assert simplify.lessons(home)["tokens_gagnes"] > 0
    simplify.discard(home, rep["id"])
    assert not subprocess.run(["git", "branch", "--list", rep["branche"]], cwd=proj, capture_output=True, text=True).stdout.strip()


@needs_tool
def test_real_regression_and_edited_tests_are_rejected(tool, tmp_path):
    proj, home = tmp_path / "proj", tmp_path / "home"
    _project(proj)
    broken = simplify.run(home, proj, ["src/calc.py"], _author(SIMPLE.replace("out += row * k", "out += row")), python=sys.executable)
    assert broken["verdict"] == "rejected" and broken["verification"]["statut"] != "checks_passed"
    cheat = simplify.run(home, proj, ["src/calc.py"], _author(SIMPLE.replace("raise TypeError('bad row')", "pass"), {"tests/test_calc.py": "def test_all():\n    pass\n"}), python=sys.executable)
    assert cheat["verdict"] == "rejected" and "original_tests_changed" in " ".join(cheat["verification"]["problemes"])
    assert not (home / "simplify" / "jobs" / cheat["id"] / "cand").exists()  # rien à garder : copies retirées, rapport gardé
    assert simplify.lessons(home)["verdicts"]["rejected"] == 2


@needs_tool
def test_nothing_runs_without_measurable_interest_or_a_passing_baseline(tool, tmp_path):
    proj, home = tmp_path / "proj", tmp_path / "home"
    _project(proj)
    (proj / "src" / "tiny.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    assert simplify.run(home, proj, ["src/tiny.py"], _author("x"))["verdict"] == "skipped"
    bad = [{"name": "boom", "argv": [sys.executable, "-c", "raise SystemExit(3)"], "compare": "exit", "timeout": 60}]
    assert simplify.run(home, proj, ["src/calc.py"], _author(SIMPLE), bad)["verdict"] == "blocked"


@needs_tool
def test_project_without_git_is_copied_not_touched(tool, tmp_path):
    proj, home = tmp_path / "proj", tmp_path / "home"
    _project(proj)
    shutil.rmtree(proj / ".git", onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
    rep = simplify.run(home, proj, ["src/calc.py"], _author(SIMPLE), python=sys.executable)
    assert rep["verdict"] == "accepted" and not (proj / ".git").exists()
    assert "total_0" in (proj / "src" / "calc.py").read_text(encoding="utf-8") and "_total" not in (proj / "src" / "calc.py").read_text(encoding="utf-8")


@needs_tool
def test_code_simplify_step_uses_the_local_coder_and_the_nvidia_check(tool, tmp_path, monkeypatch):
    """Le composant code.simplify, avec un faux modèle local : il écrit dans la copie isolée, la vérification tranche."""
    from types import SimpleNamespace

    proj, home = tmp_path / "proj", tmp_path / "home"
    _project(proj)
    seen = {}

    def fake_ask_json(ctx, role, prompt, schema, system="", retries=1, check=None, **_):
        ans = {"files": [{"path": "src/calc.py", "content": SIMPLE}], "summary": "factorisé"}
        seen.update(role=role, system=system, problem=check(ans), outside=check({"files": [{"path": "evil.py", "content": "x=1"}], "summary": ""}))
        return ans

    monkeypatch.setattr("usine.builtins.llm.ask_json", fake_ask_json)
    ctx = SimpleNamespace(params={"root": str(proj), "scope": ["src/calc.py"], "python": sys.executable}, settings=SimpleNamespace(home=home))
    res = simplify.simplify_step(ctx)
    assert res.outputs["verdict"] == "accepted" and seen["role"] == "coder" and seen["problem"] is None
    assert "outside the scope" in seen["outside"] and simplify.RULES in seen["system"]
    assert "_total" not in (proj / "src" / "calc.py").read_text(encoding="utf-8")


def test_tick_measures_changed_projects_and_only_proposes(tmp_path):
    from types import SimpleNamespace

    from usine.contracts import Project

    proj, home = tmp_path / "proj", tmp_path / "home"
    _project(proj)
    sent = []
    host = SimpleNamespace(home=home, engine=SimpleNamespace(store=SimpleNamespace(find=lambda cls: [Project(id="demo", name="demo", root=str(proj))]),
                                                              bus=SimpleNamespace(emit=lambda *a, **k: sent.append(a))))
    simplify._last_tick[0] = 0
    assert simplify.collect_finished(host)[0]["project"] == "demo"
    proposal = json.loads((home / "simplify" / "proposals.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert proposal["candidats"][0]["scope"] == "src/calc.py" and sent and not (home / "simplify" / "jobs").exists()
    simplify._last_tick[0] = 0
    assert simplify.collect_finished(host) == []  # code inchangé : ni nouvelle mesure ni nouvelle proposition
    assert len((home / "simplify" / "proposals.jsonl").read_text(encoding="utf-8").splitlines()) == 1
