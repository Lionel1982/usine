"""Ready-made material handed to the agents, built by code (16/12, the owner: « tout ce qui peut être fait par code doit être
fait par code »): the list of the functions that already exist (the developer and the writer rewrote them) and a test
skeleton to fill in (every ticket test was written from a blank page)."""

from __future__ import annotations

import ast
import os
import re

JS_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
_JS = (
    re.compile(r"^export\s+(?:default\s+)?(?:async\s+)?function\s*\*?\s*([\w$]+)\s*\(", re.M),
    re.compile(r"^(?:async\s+)?function\s*\*?\s*([\w$]+)\s*\(", re.M),
    re.compile(r"^(?:export\s+)?(?:const|let)\s+([\w$]+)\s*=\s*(?:async\s*)?(?=\([^;\n]*=>)\(", re.M),
    re.compile(r"^export\s+(?:default\s+)?(?:const|let|class)\s+([\w$]+)()", re.M),
    re.compile(r"^(?:module\.)?exports\.([\w$]+)\s*=()", re.M),
)
_IMPORT = re.compile(r"""(?:from\s+|require\(\s*|import\(\s*)['"](\.{1,2}/[^'"]+)['"]""")


def _text(root: str, rel: str) -> str:
    try:
        with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as h:
            return h.read(200_000)
    except OSError:
        return ""


def _args(text: str, start: int) -> str:
    """The parameters from just after « ( » to its matching « ) » (defaults and destructuring hold parentheses too)."""
    depth = 1
    for i in range(start, min(len(text), start + 400)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if not depth:
            return " ".join(text[start:i].split())
    return " ".join(text[start : start + 80].split())


def signatures(rel: str, text: str) -> list[str]:
    """Top-level functions and classes of one source file, as `name(args)`."""
    out: dict[str, str] = {}
    if rel.endswith(".py"):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return []
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out[n.name] = f"{n.name}({', '.join(a.arg for a in n.args.posonlyargs + n.args.args + n.args.kwonlyargs)})"
            elif isinstance(n, ast.ClassDef):
                out[n.name] = f"class {n.name}"
    elif rel.endswith(JS_EXT):
        for rx in _JS:
            for m in rx.finditer(text):
                if m[0].endswith("("):
                    args = _args(text, m.end())
                    out.setdefault(m[1], f"{m[1]}({args if len(args) <= 60 else args[:57] + '...'})")
                else:
                    out.setdefault(m[1], m[1])
    return list(out.values())


def inventaire(root: str, fichiers: list[str], limite: int = 3000) -> str:
    """One line per file: the ticket's files first, then what they import, then their neighbours. Bounded."""
    voulus = [f.replace("\\", "/") for f in fichiers if f and "*" not in f]
    for rel in list(voulus):
        for cible in _IMPORT.findall(_text(root, rel)):
            p = os.path.normpath(os.path.join(os.path.dirname(rel), cible)).replace("\\", "/")
            voulus += [p + e for e in ("", ".js", ".mjs", ".jsx", ".ts") if os.path.isfile(os.path.join(root, p + e))][:1]
    for d in {os.path.dirname(f) for f in voulus[: len(fichiers)]}:
        try:
            noms = sorted(os.listdir(os.path.join(root, d) if d else root))
        except OSError:
            continue
        voulus += [f"{d}/{n}" if d else n for n in noms if n.endswith((*JS_EXT, ".py")) and "test" not in n.lower()]
    lignes, taille = [], 0
    for rel in dict.fromkeys(voulus):
        s = signatures(rel, _text(root, rel))
        if not s:
            continue
        ligne = f"- {rel} : {', '.join(s)}"[: 1500 if rel in fichiers else 600]
        if taille + len(ligne) > limite:
            break
        lignes.append(ligne)
        taille += len(ligne) + 1
    return "\n".join(lignes)


_PY = """import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "<chemin relatif vers le code>"))


class TestTicket(unittest.TestCase):
    def test_comportement(self):
        from <module> import <fonction>  # importé DANS le test : rouge tant que le code n'existe pas

        self.assertEqual(<fonction>(<entrée>), <valeur attendue>)


if __name__ == "__main__":
    unittest.main()
"""
_MJS = """import assert from 'node:assert/strict';

const m = await import('<chemin relatif vers le module>'); // le vrai code, jamais une copie
assert.equal(typeof m.<fonction>, 'function', '<fonction> est exportée');
assert.deepEqual(m.<fonction>(<entrée>), <valeur attendue>, '<ce que ce cas prouve>');
console.log('OK');
"""
_HARNAIS = """import { test, fin, assert } from './_outils_test.mjs';

await test('<ce que ce cas prouve>', async () => {
  const m = await import('<chemin relatif vers le module>'); // le vrai code, jamais une copie
  assert.deepEqual(m.<fonction>(<entrée>), <valeur attendue>);
});

fin('<nom du fichier de test>');
"""


def modele_test(root: str, test_chemin: str) -> str:
    """The skeleton for a test at this path: the project's own `_modele<ext>` in the test folder if it has one, else ours;
    then the helpers already in that folder (files starting with « _ »)."""
    ext = os.path.splitext(test_chemin or "")[1] or ".mjs"
    dossier = os.path.dirname(test_chemin or "").replace("\\", "/")
    ici = os.path.join(root, dossier)
    corps = _text(root, f"{dossier}/_modele{ext}")
    if not corps and ext == ".py":
        corps = _PY
    elif not corps and ext in (".mjs", ".js"):
        corps = _HARNAIS if os.path.isfile(os.path.join(ici, "_outils_test.mjs")) else _MJS
    if not corps:
        return ""
    try:
        aides = sorted(n for n in os.listdir(ici) if n.startswith("_") and not n.startswith(("__", "_modele")))
    except OSError:
        aides = []
    liste = [f"- ./{n} : {', '.join(s)}" for n in aides if (s := signatures(n, _text(ici, n)))]
    return corps.rstrip() + ("\n\nAides déjà écrites dans ce dossier (importe-les, ne les réécris pas) :\n" + "\n".join(liste)[:1200] if liste else "")
