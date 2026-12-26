"""Simplification du code : nano-skill (écrire peu) et nanolize (simplifier l'existant), de NVIDIA Research (Apache-2.0).

Ce qui vient de NVIDIA : les règles nano-skill (`nano_skill/SKILL.md`, copie intacte), le compteur de tokens
(`nanolize count-tokens`, tiktoken cl100k_base) et le moteur de vérification (`nanolize baseline` / `verify`, qui rejoue des
vérifications explicites sur l'original puis sur le candidat). Ce qui est à l'usine : le processus (copie isolée, mesures
avant/après, verdict, rapport, mémoire des résultats) et l'auteur du candidat, qui est n'importe quel agent, ollama compris.
La réécriture complète de NVIDIA (Linux, agents Codex/Claude/Antigravity/Pi, bubblewrap) n'est PAS reprise : voir docs/nanolize.md.

L'outil NVIDIA est installé à part (`usine nano-setup`) : dépôt épinglé, environnement virtuel dédié, roues seulement.
Rien de ce que contrôle un projet n'est exécuté en dehors des vérifications que l'appelant fournit lui-même.
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

PIN = "b922c40d157a5a8aa7e4f6f7a6244cc983e04ba3"  # NVlabs/nanolize, lu et épinglé le 25/12/2026
REPO = "https://github.com/NVlabs/nanolize.git"
TOKENIZER = "tiktoken==0.12.0"
MIN_TOKENS, MIN_DUP = 1200, 0.12  # sous ces seuils un périmètre n'a pas d'intérêt mesurable
WINDOW = 6  # lignes consécutives identiques pour compter une duplication
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".nanolize", ".home", ".worktrees", ".pytest_cache", "sandbox"}
SOURCE = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".c", ".h", ".cpp", ".java", ".sh", ".ps1"}

RULES = (
    "NANO CODING (nano-skill, NVIDIA): decide the smallest complete design before the first line. "
    "1. Build only what was asked: no speculative option, mode or hook. "
    "2. Reuse first: the project's own functions, then the standard library, then packages already installed; never add a dependency for a few lines. "
    "3. Plain functions and native data (dict, tuple, list, dataclass) instead of single-caller classes, wrappers, factories or registries; no abstraction before a second caller. "
    "4. Flat layout: as few files as the task honestly needs, no base/manager/adapter layers. "
    "5. Share repeated steps once and parameterize the difference; three or more cases that differ only by data go in one table. "
    "6. Delete dead code and unused imports; keep validation, error messages, types, tests and licenses. "
    "7. A complex architecture is allowed when the need really justifies it: say why in one line. "
    "Clarity beats size: never minify, never shorten names to save characters."
)


# ------------------------------------------------------------------------------------------ outil NVIDIA


def tool_dir(home: str | Path) -> Path:
    return Path(os.environ.get("USINE_NANOLIZE_TOOL") or Path(home) / "sandbox" / "nanolize" / PIN[:12])


def _venv_python(base: Path) -> Path:
    return base / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def tool_ready(home: str | Path) -> bool:
    base = tool_dir(home)
    return _venv_python(base).exists() and (base / "src" / "nanolize" / "cli.py").exists() and (base / "run.py").exists()


_RUN = '''"""Lanceur de nanolize pour l'usine. Sous Windows nanolize (écrit pour POSIX) lit signal.SIGKILL : on l'aliase sur SIGTERM."""
import json, signal, sys
from pathlib import Path
if not hasattr(signal, "SIGKILL"):
    signal.SIGKILL = signal.SIGTERM
sys.path.insert(0, str(Path(__file__).parent / "src"))
if sys.argv[1:2] == ["--tokens"]:  # liste de fichiers sur stdin -> {fichier: tokens}
    from nanolize.token_count import count
    out = {}
    for f in json.load(sys.stdin):
        try:
            out[f] = count(f)["total_tokens"]
        except Exception:
            out[f] = None
    print(json.dumps(out))
    raise SystemExit(0)
from nanolize.cli import main
raise SystemExit(main(sys.argv[1:]))
'''


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: float = 900, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def setup_tool(home: str | Path) -> dict[str, Any]:
    """Installe nanolize à part : clone épinglé, licence Apache vérifiée, venv dédié, roues seulement (aucun setup.py exécuté)."""
    import venv

    base = tool_dir(home)
    src = base / "src"
    steps: list[str] = []
    if not (src / "nanolize" / "cli.py").exists():
        shutil.rmtree(src, ignore_errors=True)
        base.mkdir(parents=True, exist_ok=True)
        for cmd in (["git", "clone", "--quiet", REPO, str(src)], ["git", "-C", str(src), "checkout", "--quiet", PIN]):
            r = _run(cmd)
            if r.returncode:
                raise RuntimeError(f"{' '.join(cmd[:3])} : {r.stderr[-300:]}")
        steps.append(f"dépôt NVlabs/nanolize à la révision {PIN[:12]}")
    if "Apache License" not in (src / "LICENSE").read_text(encoding="utf-8", errors="replace"):
        raise RuntimeError("licence Apache 2.0 introuvable : outil refusé")
    if not _venv_python(base).exists():
        venv.EnvBuilder(with_pip=True, clear=True).create(str(base / "venv"))
        r = _run([str(_venv_python(base)), "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--no-cache-dir", "--only-binary=:all:", TOKENIZER])
        if r.returncode:
            raise RuntimeError(f"pip install {TOKENIZER} : {(r.stderr or r.stdout)[-300:]}")
        steps.append(f"environnement virtuel avec {TOKENIZER} (roues seulement)")
    (base / "run.py").write_text(_RUN, encoding="utf-8")
    ok = _run([str(_venv_python(base)), str(base / "run.py"), "count-tokens", str(base / "run.py"), "--json"])
    if ok.returncode:
        raise RuntimeError("essai de count-tokens raté : " + (ok.stderr or ok.stdout)[-300:])
    return {"dir": str(base), "revision": PIN, "license": "Apache-2.0", "steps": steps, "test": "nanolize count-tokens a compté un fichier"}


def _nano(home: str | Path, *args: str, timeout: float = 900, stdin: str | None = None) -> tuple[int, Any, str]:
    if not tool_ready(home):
        raise RuntimeError("nanolize n'est pas installé : lancer `usine nano-setup`")
    base = tool_dir(home)
    r = _run([str(_venv_python(base)), str(base / "run.py"), *args], timeout=timeout, stdin=stdin)
    text = r.stdout or ""
    try:
        data = json.loads(text[text.find("{"):]) if "{" in text else None
    except ValueError:
        data = None
    return r.returncode, data, (r.stderr or "")[-500:]


# ------------------------------------------------------------------------------------------ mesures


def _is_test(rel: str) -> bool:
    parts = rel.lower().split("/")
    name = parts[-1]
    return any(p in ("tests", "test", "__tests__") for p in parts[:-1]) or name.startswith("test_") or bool(re.search(r"(_test\.py|\.test\.|\.spec\.)", name))


def source_files(root: Path, scope: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(sources, tests) relatifs à root ; scope = globs sur le chemin relatif."""
    src: list[str] = []
    tests: list[str] = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            if Path(f).suffix not in SOURCE:
                continue
            rel = (Path(d) / f).relative_to(root).as_posix()
            if scope and not any(fnmatch.fnmatch(rel, g) or rel == g for g in scope):
                continue
            (tests if _is_test(rel) else src).append(rel)
    return sorted(src), sorted(tests)


def _code_lines(text: str, suffix: str) -> list[str]:
    mark = "#" if suffix in (".py", ".sh", ".ps1") else "//"
    return [s for s in (ln.strip() for ln in text.splitlines()) if s and not s.startswith(mark)]


def _windows(lines: list[str]) -> list[str]:
    return [hashlib.sha1("\n".join(lines[i:i + WINDOW]).encode()).hexdigest() for i in range(max(0, len(lines) - WINDOW + 1))]


def _duplicated(per_file: dict[str, list[str]]) -> dict[str, int]:
    """Lignes de code couvertes par une séquence de WINDOW lignes présente au moins deux fois dans le périmètre."""
    seen: dict[str, int] = {}
    for lines in per_file.values():
        for h in _windows([x for x in lines if len(x) > 3]):
            seen[h] = seen.get(h, 0) + 1
    out = {}
    for name, lines in per_file.items():
        kept = [x for x in lines if len(x) > 3]
        covered: set[int] = set()
        for i, h in enumerate(_windows(kept)):
            if seen[h] > 1:
                covered.update(range(i, i + WINDOW))
        out[name] = len(covered)
    return out


def _dependencies(root: Path, sources: list[str]) -> dict[str, Any]:
    local = {p.stem for p in root.iterdir() if p.suffix == ".py"} | {p.name for p in root.iterdir() if p.is_dir()}
    if (root / "src").is_dir():
        local |= {p.stem for p in (root / "src").iterdir()}
    imported: set[str] = set()
    for rel in sources:
        if rel.endswith(".py"):
            try:
                tree = ast.parse((root / rel).read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and not n.level and n.module else []
                imported |= {x.split(".")[0] for x in names}
    imported -= set(sys.stdlib_module_names) | local
    declared: set[str] = set()
    try:
        declared |= {re.split(r"[<>=!~\[; ]", d.strip())[0].lower() for d in tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get("project", {}).get("dependencies", [])}
    except (OSError, ValueError):
        pass
    try:
        declared |= set(json.loads((root / "package.json").read_text(encoding="utf-8")).get("dependencies", {}))
    except (OSError, ValueError):
        pass
    return {"importees": sorted(imported), "declarees": sorted(declared), "count": len(declared | {x.lower() for x in imported})}


def _tokens(home: str | Path | None, root: Path, files: list[str]) -> tuple[dict[str, int], str]:
    if home and files and tool_ready(home):
        base = tool_dir(home)
        r = _run([str(_venv_python(base)), str(base / "run.py"), "--tokens"], stdin=json.dumps([str(root / f) for f in files]))
        if r.returncode == 0:
            got = json.loads(r.stdout)
            if all(got.get(str(root / f)) is not None for f in files):
                return {f: got[str(root / f)] for f in files}, "mesuré (nanolize, tiktoken cl100k_base)"
    est = {f: len((root / f).read_text(encoding="utf-8", errors="replace")) // 4 for f in files}
    return est, "estimé (caractères / 4) : nanolize absent"


def measure(root: str | Path, home: str | Path | None = None, scope: list[str] | None = None) -> dict[str, Any]:
    """Mesures d'un périmètre. Les lignes et la duplication sont comptées ici ; les tokens par nanolize quand il est installé,
    sinon estimés (le champ `tokens_source` le dit). Les tests sont comptés à part, jamais dans la taille du code."""
    root = Path(root)
    sources, tests = source_files(root, scope)
    text = {f: (root / f).read_text(encoding="utf-8", errors="replace") for f in sources}
    lines = {f: _code_lines(t, Path(f).suffix) for f, t in text.items()}
    dup = _duplicated(lines)
    tok, tok_source = _tokens(home, root, sources)
    code = sum(len(v) for v in lines.values())
    return {
        "files": len(sources), "test_files": len(tests), "lines": sum(len(t.splitlines()) for t in text.values()), "code_lines": code,
        "tokens": sum(tok.values()), "tokens_source": tok_source, "dependencies": _dependencies(root, sources),
        "duplicated_lines": sum(dup.values()), "duplication": round(sum(dup.values()) / code, 4) if code else 0.0,
        "per_file": {f: {"tokens": tok[f], "code_lines": len(lines[f]), "duplicated_lines": dup[f]} for f in sources},
    }


def worth_it(m: dict[str, Any]) -> str:
    """'' si le périmètre n'a pas d'intérêt mesurable, sinon la raison."""
    if m["tokens"] < MIN_TOKENS:
        return ""
    if m["duplication"] >= MIN_DUP:
        return f"{m['duplication']:.0%} des lignes de code sont dans des séquences répétées ({m['duplicated_lines']} lignes, {m['tokens']} tokens)"
    return ""


def triage(root: str | Path, home: str | Path | None = None, top: int = 5) -> list[dict[str, Any]]:
    """Fichiers qui méritent une simplification, du plus rentable au moins rentable, sans rien exécuter. Un périmètre dont les deux
    dernières simplifications n'ont rien donné et dont le contenu n'a pas changé est écarté."""
    root = Path(root)
    m = measure(root, home)
    tried = _failed_scopes(home, root) if home else set()
    out = []
    for f, x in m["per_file"].items():
        ratio = x["duplicated_lines"] / x["code_lines"] if x["code_lines"] else 0.0
        if x["tokens"] >= MIN_TOKENS and ratio >= MIN_DUP and _scope_hash(root, [f]) not in tried:
            out.append({"scope": f, "tokens": x["tokens"], "duplicated_lines": x["duplicated_lines"], "duplication": round(ratio, 3), "gain_max_tokens": int(x["tokens"] * ratio)})
    return sorted(out, key=lambda r: -r["gain_max_tokens"])[:top]


# ------------------------------------------------------------------------------------------ processus


def _scope_hash(root: Path, scope: list[str]) -> str:
    files, _ = source_files(root, scope)
    return hashlib.sha1("".join(f + hashlib.sha1((root / f).read_bytes()).hexdigest() for f in files).encode()).hexdigest()[:16]


def _git(*a: str, cwd: str | Path) -> str:
    r = _run(["git", "-c", "user.email=usine@localhost", "-c", "user.name=Usine", "-c", "core.autocrlf=false", *a], cwd=cwd, timeout=300)
    if r.returncode:
        raise RuntimeError(f"git {a[0]} : {(r.stderr or r.stdout)[-300:]}")
    return r.stdout.strip()


def _jobs(home: str | Path) -> Path:
    return Path(home) / "simplify" / "jobs"


def default_checks(root: Path, scope: list[str], python: str) -> list[dict[str, Any]]:
    """Tests python du périmètre : fichiers tests/test_<nom>.py quand ils existent, sinon tout tests/."""
    tests = []
    for f in source_files(root, scope)[0]:
        tests += [t for t in source_files(root)[1] if Path(t).stem in (f"test_{Path(f).stem}", f"{Path(f).stem}_test")]
    target = sorted(set(tests)) or (["tests"] if (root / "tests").is_dir() else [])
    if not target:
        return []
    return [{"name": "tests", "argv": [python, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", *target], "compare": "exit", "timeout": 600}]


def open_job(home: str | Path, root: str | Path, scope: list[str], checks: list[dict[str, Any]] | None = None, python: str | None = None) -> dict[str, Any]:
    """Copie isolée (worktree détaché de l'original, worktree de candidat sur la branche simplify/<id>), vérifications gelées sur
    l'original. Le dépôt d'origine n'est ni modifié ni nettoyé. Un dossier sans git est copié puis versionné à part."""
    root = Path(root).resolve()
    checks = checks or default_checks(root, scope, python or sys.executable)
    if not checks:
        raise ValueError("aucune vérification : sans comportements à préserver on ne simplifie pas (fournir --check)")
    jid = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(("".join(scope) + str(time.time())).encode()).hexdigest()[:4]
    d = _jobs(home) / jid
    d.mkdir(parents=True)
    if (root / ".git").exists():
        origin, repo = root, root
        _git("worktree", "add", "--quiet", "--detach", str(d / "orig"), "HEAD", cwd=repo)
    else:
        shutil.copytree(root, d / "orig", ignore=shutil.ignore_patterns(*SKIP))
        _git("init", "--quiet", cwd=d / "orig")
        _git("add", "-A", cwd=d / "orig")
        _git("commit", "--quiet", "-m", "original", cwd=d / "orig")
        origin, repo = d / "orig", d / "orig"
    _git("worktree", "add", "--quiet", "-b", f"simplify/{jid}", str(d / "cand"), "HEAD", cwd=repo)
    (d / "checks.json").write_text(json.dumps(checks), encoding="utf-8")
    rc, base, err = _nano(home, "baseline", str(d / "orig"), "--checks", str(d / "checks.json"), "--output", str(d / "baseline.json"), "--allow-execution", "--json")
    try:
        ran = json.loads((d / "baseline.json").read_text(encoding="utf-8")).get("results", [])
    except (OSError, ValueError):
        ran = []
    failed = [c.get("name") for c in ran if c.get("status") != "passed"]
    job = {"id": jid, "dir": str(d), "origin": str(origin), "repo": str(repo), "scope": scope, "branch": f"simplify/{jid}", "checks": [c["name"] for c in checks],
           "before": measure(d / "orig", home, scope), "baseline_failed": failed or ([] if rc == 0 and ran else ["baseline non capturée : " + err]), "opened": time.time()}
    (d / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    return job


def _issues(verify: dict[str, Any]) -> list[str]:
    return [f"{i.get('code')}: {', '.join(i.get('paths') or [])}".rstrip(": ") for i in verify.get("issues", [])]


def decide(before: dict[str, Any], after: dict[str, Any], verify: dict[str, Any] | None) -> tuple[str, str]:
    """accepted : comportements rejoués et conformes ET moins de tokens ET pas plus de dépendances. Les lignes ne décident jamais."""
    if not verify or verify.get("status") != "checks_passed" or verify.get("issues"):
        return "rejected", "vérification non concluante : " + ("; ".join(_issues(verify or {})) or str((verify or {}).get("status")))
    if after["dependencies"]["count"] > before["dependencies"]["count"]:
        return "rejected", "des dépendances ont été ajoutées"
    if after["tokens"] >= before["tokens"]:
        return "neutral", "comportements préservés mais aucune baisse de tokens : rien à garder"
    return "accepted", f"{before['tokens'] - after['tokens']} tokens en moins, comportements vérifiés préservés"


def _delta(b: Any, a: Any) -> dict[str, Any]:
    return {"avant": b, "apres": a, "ecart": round(a - b, 4) if isinstance(a, float) or isinstance(b, float) else a - b}


def close_job(home: str | Path, jid: str, agent_tokens: int | None = None) -> dict[str, Any]:
    """Mesure le candidat, rejoue les vérifications gelées avec le moteur NVIDIA, décide, écrit le rapport et la mémoire."""
    d = _jobs(home) / jid
    job = json.loads((d / "job.json").read_text(encoding="utf-8"))
    cand = d / "cand"
    _git("add", "-A", cwd=cand)
    if _git("status", "--porcelain", cwd=cand):
        _git("commit", "--quiet", "-m", f"simplification {jid}", cwd=cand)
    before, after = job["before"], measure(cand, home, job["scope"])
    verify = None
    if not job["baseline_failed"]:
        _, verify, err = _nano(home, "verify", str(cand), "--baseline", str(d / "baseline.json"), "--allow-execution", "--no-repair", "--json")
    verdict, why = ("blocked", "vérifications de départ en échec : " + ", ".join(map(str, job["baseline_failed"]))) if job["baseline_failed"] else decide(before, after, verify)
    checks = [{"name": c.get("name"), "avant": (c.get("baseline") or {}).get("status"), "apres": (c.get("current") or {}).get("status"),
               "secondes_avant": (c.get("baseline") or {}).get("duration_seconds"), "secondes_apres": (c.get("current") or {}).get("duration_seconds")} for c in (verify or {}).get("checks", [])]
    report = {
        "id": jid, "verdict": verdict, "raison": why, "perimetre": job["scope"], "branche": job["branch"], "depot": job["origin"],
        "mesures": {k: _delta(before[k], after[k]) for k in ("files", "lines", "code_lines", "tokens", "duplicated_lines", "duplication")} | {"dependances": _delta(before["dependencies"]["count"], after["dependencies"]["count"])},
        "tokens_source": after["tokens_source"] if before["tokens_source"] == after["tokens_source"] else "mixte : " + before["tokens_source"] + " / " + after["tokens_source"],
        "verification": {"statut": (verify or {}).get("status"), "problemes": _issues(verify or {}), "verifications": checks, "metriques_nanolize": ((verify or {}).get("changes") or {}).get("metrics"),
                         "limites": ["Des vérifications qui passent prouvent les cas exercés, pas l'équivalence complète du comportement."]},
        "temps_execution": "secondes mesurées une fois par vérification, bruitées : à lire comme un ordre de grandeur",
        "tokens_agent": {"valeur": agent_tokens, "statut": "mesuré" if agent_tokens is not None else "non mesuré (agent externe ou non rapporté)"},
        "cout_appels_externes": {"valeur": 0, "statut": "aucun appel externe : modèle local ou agent déjà disponible"},
        "annuler": f"git -C {job['repo']} branch -D {job['branch']}  (ou : usine simplify discard {jid})", "appliquer": f"git -C {job['repo']} merge {job['branch']}",
        "scope_hash": _scope_hash(d / "orig", job["scope"]), "fermé": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (d / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "report.md").write_text(render(report), encoding="utf-8")
    log = Path(home) / "simplify" / "results.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": jid, "root": job["origin"], "scope": job["scope"], "scope_hash": report["scope_hash"], "verdict": verdict, "tokens": report["mesures"]["tokens"], "t": report["fermé"]}, ensure_ascii=False) + "\n")
    if verdict != "accepted":  # rien à garder : les copies partent, le rapport reste
        discard(home, jid, keep_report=True)
    return report


def render(r: dict[str, Any]) -> str:
    m = r["mesures"]
    rows = "\n".join(f"| {k} | {v['avant']} | {v['apres']} | {v['ecart']:+} |" for k, v in m.items())
    chk = "\n".join(f"- {c['name']} : {c['avant']} → {c['apres']} ({c['secondes_avant']} s → {c['secondes_apres']} s)" for c in r["verification"]["verifications"]) or "- aucune"
    return (f"# Simplification {r['id']} : {r['verdict']}\n\n{r['raison']}.\n\nPérimètre : {', '.join(r['perimetre'])} (dépôt {r['depot']})\n\n"
            f"| mesure | avant | après | écart |\n|---|---|---|---|\n{rows}\n\nTokens : {r['tokens_source']}. Une baisse de lignes n'est jamais une amélioration en soi.\n\n"
            f"## Comportements vérifiés (moteur NVIDIA nanolize)\n\nStatut : {r['verification']['statut']}. Problèmes : {', '.join(r['verification']['problemes']) or 'aucun'}.\n{chk}\n\n"
            f"{r['verification']['limites'][0]}\n\nTokens agent : {r['tokens_agent']['statut']}. Coût externe : {r['cout_appels_externes']['statut']}.\n\n"
            f"Appliquer : `{r['appliquer']}`\nAnnuler : `{r['annuler']}`\n")


def _rm(path: Path) -> None:
    """rmtree qui passe sur les fichiers git en lecture seule de Windows."""
    def force(fn, p, _exc):
        os.chmod(p, 0o700)
        fn(p)
    if path.exists():
        shutil.rmtree(path, onerror=force)


def discard(home: str | Path, jid: str, keep_report: bool = False) -> None:
    """Retire les copies isolées et la branche ; le rapport reste si on le demande."""
    d = _jobs(home) / jid
    job = json.loads((d / "job.json").read_text(encoding="utf-8"))
    for sub in ("cand", "orig"):
        if (d / sub).exists() and (Path(job["repo"]) / ".git").exists():
            _run(["git", "-C", job["repo"], "worktree", "remove", "--force", str(d / sub)])
    if (Path(job["origin"]) / ".git").exists():
        _run(["git", "-C", job["origin"], "worktree", "prune"])
        _run(["git", "-C", job["origin"], "branch", "-D", job["branch"]])
    for sub in ("cand", "orig"):
        _rm(d / sub)
    if not keep_report:
        _rm(d)


def run(home: str | Path, root: str | Path, scope: list[str], author: Callable[[dict[str, Any]], int | None], checks: list[dict[str, Any]] | None = None,
        python: str | None = None) -> dict[str, Any]:
    """Les huit étapes : périmètre, état initial, comportements, analyse (intérêt mesurable), exécution (l'auteur écrit dans job['dir']/cand),
    vérification, comparaison, rapport. L'auteur renvoie le nombre de tokens qu'il a consommés, ou None."""
    if not worth_it(measure(root, home, scope)):
        return {"verdict": "skipped", "raison": "aucun intérêt mesurable : périmètre petit ou sans duplication", "perimetre": scope}
    job = open_job(home, root, scope, checks, python)
    if job["baseline_failed"]:
        return close_job(home, job["id"])
    try:
        used = author(job)
    except Exception:
        discard(home, job["id"])
        raise
    return close_job(home, job["id"], used)


def _failed_scopes(home: str | Path | None, root: Path) -> set[str]:
    log = Path(home or ".") / "simplify" / "results.jsonl"
    if not log.exists():
        return set()
    by: dict[str, list[str]] = {}
    for ln in log.read_text(encoding="utf-8").splitlines():
        r = json.loads(ln)
        if Path(r["root"]).resolve() == root.resolve():
            by.setdefault(r["scope_hash"], []).append(r["verdict"])
    return {h for h, v in by.items() if len(v) >= 2 and "accepted" not in v[-2:]}


def lessons(home: str | Path) -> dict[str, Any]:
    """Ce que l'usine a appris : résultats par verdict et tokens gagnés, relus par triage et par les agents."""
    log = Path(home) / "simplify" / "results.jsonl"
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    won = sum(-r["tokens"]["ecart"] for r in rows if r["verdict"] == "accepted")
    return {"essais": len(rows), "acceptes": sum(r["verdict"] == "accepted" for r in rows), "tokens_gagnes": won,
            "verdicts": {v: sum(r["verdict"] == v for r in rows) for v in {r["verdict"] for r in rows}}}


# ------------------------------------------------------------------------------------------ auteur : modèle local de l'usine

_SCHEMA = {"type": "object", "required": ["files", "summary"], "properties": {
    "files": {"type": "array", "items": {"type": "object", "required": ["path", "content"], "properties": {"path": {"type": "string"}, "content": {"type": "string"}}}},
    "summary": {"type": "string"}}}


def simplify_step(ctx: Any) -> Any:
    """code.simplify : le coder local (ollama) réécrit le périmètre dans la copie isolée ; la vérification NVIDIA tranche."""
    from .adapters.base import AdapterError, Result
    from .builtins import software
    from .builtins.llm import ask_json

    root, scope = ctx.params.get("root"), ctx.params.get("scope") or []
    if not root or not scope:
        raise AdapterError("code.simplify needs params.root (project folder) and params.scope (list of file globs)")
    home = ctx.settings.home

    def author(job: dict[str, Any]) -> int | None:
        cand = Path(job["dir"]) / "cand"
        files = {f: (cand / f).read_text(encoding="utf-8") for f in source_files(cand, job["scope"])[0]}
        listing = "\n\n".join(f"=== {p} ===\n{c}" for p, c in files.items())
        prompt = (f"Simplify these files without changing any observable behavior: same public names, signatures, validation and error messages. "
                  f"The tests are frozen and must pass unchanged. Remove duplication, dead code and needless layers; keep it readable. "
                  f"Return only the files you really shorten, each in full; return an empty list if nothing is worth changing.\n\n{listing}")
        ans = ask_json(ctx, "coder", prompt, _SCHEMA, system=software.SYSTEM, retries=2,
                       check=lambda o: software.python_syntax_errors(o) or next((f"{f['path']} is outside the scope" for f in o["files"] if f["path"] not in files), None))
        for f in ans["files"]:
            (cand / f["path"]).write_text(f["content"], encoding="utf-8", newline="\n")
        return None

    rep = run(home, root, list(scope), author, ctx.params.get("checks"), ctx.params.get("python"))
    return Result(outputs={"verdict": rep["verdict"], "raison": rep["raison"], "report": rep.get("id")}, log=rep["raison"])


def measure_step(ctx: Any) -> Any:
    """code.measure : mesures d'un dossier, d'un périmètre ou d'un projet de l'usine, avec l'intérêt éventuel de simplifier."""
    from .adapters.base import AdapterError, Result

    root = ctx.params.get("root")
    if not root or not Path(root).is_dir():
        raise AdapterError("code.measure needs params.root, an existing folder")
    m = measure(root, ctx.settings.home, ctx.params.get("scope"))
    m.pop("per_file")
    return Result(outputs={"measures": m, "worth_simplifying": worth_it(m)})


# ------------------------------------------------------------------------------------------ autonomie


_last_tick = [0.0]


def collect_finished(host: Any, max_projects: int = 3, every_s: float = 600) -> list[dict[str, Any]]:
    """Au tick : mesure les projets configurés dont le contenu a changé, garde l'historique et PROPOSE (n'exécute jamais) les
    simplifications à intérêt mesurable. Les propositions sont dans <home>/simplify/proposals.jsonl, une fois par état du code."""
    from .contracts import Project

    store = getattr(getattr(host, "engine", None), "store", None)
    home = getattr(host, "home", None) or getattr(getattr(host, "settings", None), "home", None)
    if store is None or not home or time.time() - _last_tick[0] < every_s:
        return []
    _last_tick[0] = time.time()
    base = Path(home) / "simplify"
    seen: dict[str, str] = {}
    try:
        seen = json.loads((base / "seen.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    out = []
    for p in store.find(Project)[:max_projects * 4]:
        root = Path(p.root) if p.root else None
        if not root or not root.is_dir() or len(out) >= max_projects:
            continue
        state = _scope_hash(root, ["*"])
        if seen.get(p.id) == state:
            continue
        seen[p.id] = state
        cands = triage(root, home)
        m = measure(root, home)
        base.mkdir(parents=True, exist_ok=True)
        entry = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "project": p.id, "tokens": m["tokens"], "tokens_source": m["tokens_source"], "duplication": m["duplication"], "code_lines": m["code_lines"]}
        with (base / "measures.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if cands:
            with (base / "proposals.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({**entry, "root": str(root), "candidats": cands}, ensure_ascii=False) + "\n")
            try:
                host.engine.bus.emit("simplify.proposed", f"{p.id} : {len(cands)} périmètre(s) à simplifier, jusqu'à {cands[0]['gain_max_tokens']} tokens (estimation haute)")
            except Exception:
                pass
        out.append(entry)
    (base / "seen.json").write_text(json.dumps(seen), encoding="utf-8")
    return out


def parse_check(text: str, python: str | None = None) -> dict[str, Any]:
    """`--check "python -m pytest -q tests/x.py"` : `python` désigne l'interpréteur de l'usine."""
    argv = shlex.split(text, posix=True)
    if argv and argv[0] == "python":
        argv[0] = python or sys.executable
    return {"name": "check-" + hashlib.sha1(text.encode()).hexdigest()[:6], "argv": argv, "compare": "exit", "timeout": 600}
