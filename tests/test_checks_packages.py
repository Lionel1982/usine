import json

from usine.quality import checks as FB


def _proj(tmp_path, deps=None, installed=()):
    (tmp_path / "package.json").write_text(json.dumps({"dependencies": deps or {}, "devDependencies": {"esbuild": "1"}}), encoding="utf-8")
    for p in installed:
        (tmp_path / "node_modules" / p).mkdir(parents=True)
    return str(tmp_path)


def test_missing_packages_of_a_js_test(tmp_path):
    d = _proj(tmp_path, {"express": "4"}, installed=["@scope/outil"])
    src = """import request from 'supertest';
import express from 'express';
import { build } from 'esbuild';
import fs from 'node:fs';
import path from 'path';
import { demarrerServeur } from './aide_serveur.mjs';
import x from '@scope/outil/sous';
const { expect } = require("chai");
const m = await import('jest-mock');
export { y } from 'mocha';
"""
    assert FB.missing_packages(src, d) == ["supertest", "chai", "jest-mock", "mocha"]


def test_not_a_node_project_says_nothing(tmp_path):
    assert FB.missing_packages("import a from 'supertest';", str(tmp_path)) == []


def test_dedupe_identical_imports():
    src = "import A from './A.jsx';\nimport B from './B.jsx';\nimport A from './A.jsx'\nimport { c } from './c.js';\nconst A2 = 1;\n"
    new, removed = FB.dedupe_identical_imports(src)
    assert removed == ["import A from './A.jsx'"]
    assert new == "import A from './A.jsx';\nimport B from './B.jsx';\nimport { c } from './c.js';\nconst A2 = 1;\n"
    assert (
        FB.dedupe_identical_imports("import A from './A.jsx';\nimport A from './autre.jsx';\n")[1] == []
    )  # not identical: left to the model


def test_strip_comments_ignores_comment_marks_inside_strings():
    """U217 (12/12): accept="audio/*" opened a fake comment up to the next */ and erased real JSX"""
    src = '<input accept="audio/*" />\n<div data-testid="vrai">{x}</div>\ntry { a() } catch { /* rien */ }\nconst u = "http://x"; // note\n'
    bare = FB.strip_comments(src)
    assert 'data-testid="vrai"' in bare and "rien" not in bare and "note" not in bare and '"http://x"' in bare
    assert FB.comment_cheat("ok(s.includes('data-testid=\"vrai\"'))", {"a.jsx": src}) == []
    assert FB.comment_cheat("ok(s.includes('data-testid=\"faux\"'))", {"a.jsx": src + '// data-testid="faux"\n'}) == [
        'a.jsx : `data-testid="faux"`'
    ]
