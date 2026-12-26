"""Lot I: test_banc.py translated (per-model configuration, wave 1, no GPU nor model) plus the parts of the bench that
need no model: calibration on a throw-away repository, pause of the factory, duplicates, the retrospective's bench check."""

import json
import os
import sys
import threading

import pytest
from quality_helpers import git_repo, sh, write

from usine.repo import bench as BN
from usine.repo.factory import Factory


@pytest.fixture
def b(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    d = str(root)
    git_repo(d)
    write(d, "README.md", "x\n")
    sh("git add -A", d)
    sh("git commit -q -m init", d)
    f = Factory(root, tmp_path / "home", {"lier_node_modules": False})
    return BN.Bench(f)


def test_configs_of_the_file(b):
    ids = [c["id"] for c in b.toutes_configs()]
    assert "gpt-oss-20b" in ids
    cfgs = b.charger_configs(ids)
    assert all(set(BN.CHAMPS) <= set(c) for c in cfgs)


def test_aider_settings(b, tmp_path):
    d = str(tmp_path)
    # 1) nothing imposed (wave 0): no settings file, Ollama model as before
    c0 = b.config_par_defaut("gpt-oss:20b", 900)
    args, env, imp = b.reglages_aider(c0, d)
    assert args == ["--model", "ollama_chat/gpt-oss:20b"] and imp == {} and env["OLLAMA_API_BASE"] == b.ollama
    assert not os.path.exists(os.path.join(d, "_banc_reglages.yml"))
    # 2) imposed values: passed to Aider by a settings file (num_ctx for Ollama)
    c1 = {**c0, "contexte": 16384, "temperature": 0, "max_tokens": 8192, "options": {"top_p": 0.9}}
    args, env, imp = b.reglages_aider(c1, d)
    y = open(os.path.join(d, "_banc_reglages.yml"), encoding="utf-8").read()
    assert "--model-settings-file" in args and imp == {"temperature": 0, "max_tokens": 8192, "num_ctx": 16384, "top_p": 0.9}
    assert "name: ollama_chat/gpt-oss:20b" in y and "num_ctx: 16384" in y and "temperature: 0" in y
    # 3) OpenAI-compatible server (vLLM / llama-server): openai/..., address and dummy key, context not imposed by the client
    c2 = {**c0, "moteur": "openai", "modele": "kat", "endpoint": "http://127.0.0.1:8000/v1", "contexte": 32768, "temperature": 0}
    args, env, imp = b.reglages_aider(c2, d)
    assert args[:2] == ["--model", "openai/kat"] and env["OPENAI_API_BASE"] == "http://127.0.0.1:8000/v1" and "num_ctx" not in imp


def test_incomplete_or_unknown_config_refused(b):
    (b.f.home / "banc_modeles.json").write_text(json.dumps({"configs": [{"id": "x", "moteur": "ollama"}]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="champs manquants"):
        b.charger_configs(["x"])
    with pytest.raises(SystemExit, match="inconnues"):
        b.charger_configs(["absente"])


def _delivered(b, test_now):
    """a ticket delivered by a commit; the test of main is stronger than at delivery"""
    d = b.root
    write(d, "projets/calc/__init__.py", "")
    sh("git add -A", d)
    sh("git commit -q -m base", d)
    write(d, "projets/calc/calc.py", "def add(a, b):\n    return a + b\n")
    write(d, "projets/calc/test_add.py", "from calc import add\nassert add(2, 3) == 5\n")
    sh("git add -A", d)
    sh("git commit -q -m livraison", d)
    livraison = sh("git rev-parse --short HEAD", d)[1].strip()
    write(d, "projets/calc/test_add.py", test_now)
    sh("git add -A", d)
    sh("git commit -q -m renforce", d)
    tk = {
        "id": "U01",
        "titre": "add",
        "spec": "add",
        "fichiers": ["projets/calc/calc.py"],
        "controles": [f'"{sys.executable}" projets/calc/test_add.py'],
    }
    (b.f.tk_dir / "U01.json").write_text(json.dumps(tk), encoding="utf-8")
    b.cas = {"U01": livraison}
    b.f.conf["branche_principale"] = sh("git branch --show-current", d)[1].strip()


def test_calibration_base_red_then_copy_removed(b):
    _delivered(b, "from calc import add\nassert add(2, 3) == 5\nassert add(-1, 1) == 0\n")
    cfg = b.config_par_defaut("m", 60)
    t, d, controles, tests, fichiers = b.preparer(cfg, "U01", 1)
    assert tests == ["projets/calc/test_add.py"] and fichiers == ["projets/calc/calc.py"]
    assert open(os.path.join(d, "projets/calc/calc.py")).read() == ""  # the ticket's file is empty at the base
    assert "add(-1, 1)" in open(os.path.join(d, "projets/calc/test_add.py")).read()  # main's (strengthened) test
    b.retirer_copie(d)
    assert not os.path.exists(d)


def test_calibration_refuses_a_test_green_at_the_base(b):
    _delivered(b, "print('toujours vert')\n")
    with pytest.raises(RuntimeError, match="etalonnage"):
        b.preparer(b.config_par_defaut("m", 60), "U01", 1)


def test_pause_waits_for_the_factory_then_lifted_even_on_error(b, monkeypatch):
    (b.f.home / "etat.json").write_text(json.dumps({"phase": "développeur"}), encoding="utf-8")
    done = threading.Event()

    def pause():
        b.mettre_en_pause(max_min=1, pas_s=0.05)
        done.set()

    th = threading.Thread(target=pause)
    th.start()
    assert not done.wait(0.3) and (b.f.home / "PAUSE").exists()
    (b.f.home / "etat.json").write_text(json.dumps({"phase": "en pause (banc)"}), encoding="utf-8")
    assert done.wait(5)
    monkeypatch.setattr(b, "version_moteur", lambda cfg: "x")
    monkeypatch.setattr(b, "chargements", lambda cfg: {})
    monkeypatch.setattr(b, "liberer", lambda: None)
    monkeypatch.setattr(b, "un_essai", lambda *a: (_ for _ in ()).throw(RuntimeError("panne")))
    L = b.run([b.config_par_defaut("m", 60)], ["U01"], 1)
    assert L[0]["erreur"] == "panne" and not (b.f.home / "PAUSE").exists()
    assert "panne" in open(os.path.join(b.out, "resultats.jsonl"), encoding="utf-8").read()


def test_duplicates(tmp_path):
    write(str(tmp_path), "a.py", "def f():\n    pass\ndef f():\n    pass\ndef g():\n    pass\n")
    write(str(tmp_path), "b.js", "export function h() {}\nfunction h() {}\n")
    assert BN.doublons(str(tmp_path), ["a.py", "b.js", "absent.py"]) == 2


def test_retro_bench_check_finds_the_config_in_the_list(b, monkeypatch):
    seen = []
    monkeypatch.setattr(
        BN.Bench,
        "run",
        lambda self, cfgs, tickets, essais=1, sans_pause=False: (
            seen.append((cfgs[0]["id"], tickets, self.edit_format)) or [{"ok": True}, {"ok": False}]
        ),
    )
    ok, txt = BN.banc_diff(b.f, {"dev_modeles": ["gpt-oss:20b"]})
    assert ok and seen == [("gpt-oss-20b", ["U180", "U186"], "diff")] and "1/2" in txt
    ok, txt = BN.banc_diff(b.f, {"dev_modeles": ["inconnu:1b"]})
    assert not ok and "aucune configuration" in txt
