"""The factory repairs its own code (16/12, the owner: « est-ce que l'usine est capable de se réparer toute seule ? »).

A step that dies on a Python exception raised inside `usine` is not the model's failure: it is a bug of the factory.
Such a crash is picked up, the coding model proposes exact replacements and a test, and the change is kept only if the
test fails without it, passes with it, and the whole suite gets no new failure. It is committed locally (never pushed),
the factory restarts on the new code and the steps that died are tried again. After two refused attempts the crash is
handed to the workshop (the « Corriger IA » file). Every stage is written on the subject, so it can be seen.

This file is not one the model may change: it holds the guards."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import atelier
from .builtins import edits
from .contracts import ResourceRequirements, Run, RunStatus, Task, TaskStatus, Ticket, TicketStatus

log = logging.getLogger("usine.selfheal")
REPO = Path(__file__).resolve().parents[2]
MAX_ATTEMPTS = 2
PROTECTED = ("src/usine/selfheal.py",)
# what a mistake in the code raises; a network, disk or memory error is not repaired by changing the code
BUGS = ("TypeError", "AttributeError", "NameError", "KeyError", "IndexError", "ValueError", "ImportError",
        "ModuleNotFoundError", "UnboundLocalError", "ZeroDivisionError", "RecursionError", "AssertionError")
_FRAME = re.compile(r'File "[^"]*?[\\/](src[\\/]usine[\\/][^"]+\.py)", line (\d+), in (\S+)')


# ---------------------------------------------------------------------------- finding a crash


def parse(error: str) -> dict[str, Any] | None:
    """The crash of a run, or None when the error is not a bug of the factory's own code."""
    first = (error or "").split("\n", 1)[0].strip()
    frames = [(f.replace("\\", "/"), int(n), fn) for f, n, fn in _FRAME.findall(error or "")]
    if first.split(":", 1)[0] not in BUGS or not frames:
        return None
    path, _, func = frames[-1]
    sig = hashlib.sha1(f"{first}|{path}|{func}".encode()).hexdigest()[:10]
    return {"sig": sig, "what": first[:300], "frames": frames, "trace": error[-3000:]}


def crashes(store: Any) -> dict[str, dict[str, Any]]:
    """signature -> crash, with the failed steps it stopped."""
    found: dict[str, dict[str, Any]] = {}
    for task in store.find(Task, status=TaskStatus.FAILED):
        ticket = store.get(Ticket, task.ticket_id)
        if ticket is None or ticket.status in (TicketStatus.CANCELLED, TicketStatus.DONE):
            continue
        runs = sorted(store.find(Run, task_id=task.id, status=RunStatus.FAILED), key=lambda r: r.started_at)
        crash = parse(runs[-1].error or "") if runs else None
        if crash:
            entry = found.setdefault(crash["sig"], {**crash, "tasks": [], "at": 0.0})
            entry["tasks"].append({"task": task.id, "ticket": ticket.id})
            ended = runs[-1].ended_at or runs[-1].started_at
            entry["at"] = max(entry["at"], ended.timestamp())
    return found


# ---------------------------------------------------------------------------- state


def _file(home: str | Path) -> Path:
    return Path(home) / "selfheal.json"


def state(home: str | Path) -> dict[str, Any]:
    try:
        return json.loads(_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(home: str | Path, sig: str, **values: Any) -> dict[str, Any]:
    d = state(home)
    d.setdefault(sig, {}).update(values, t=time.strftime("%Y-%m-%d %H:%M:%S"))
    tmp = _file(home).with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, _file(home))
    return d[sig]


# ---------------------------------------------------------------------------- what the model reads and may change


def sources(repo: Path) -> dict[str, str]:
    found = [*(repo / "src" / "usine").rglob("*.py"), *(repo / "tests").glob("*.py")]
    return {p.relative_to(repo).as_posix(): p.read_text(encoding="utf-8") for p in sorted(found)}


def relevant(files: dict[str, str], crash: dict[str, Any]) -> str:
    """The blocks the crash went through, and the definitions of the names its message speaks of."""
    wanted: dict[str, list[str]] = {}
    for path, line, _ in crash["frames"][-4:]:
        text = files.get(path)
        if text is None:
            continue
        offset = sum(len(x) + 1 for x in text.split("\n")[: line - 1])
        wanted.setdefault(path, []).extend(n for n, s, e in edits.blocks(text) if s <= offset < e)
    for name in re.findall(r"([A-Za-z_]\w+)\(\)|'([A-Za-z_]\w+)'", crash["what"]):
        name = name[0] or name[1]
        for path, text in files.items():
            if re.search(rf"^(def|class) {name}\b", text, re.M):
                wanted.setdefault(path, []).append(name)
    # definitions first, then the callers from the innermost out: what is cut off by the size limit matters least
    order = sorted(wanted, key=lambda p: -max((i for i, f in enumerate(crash["frames"]) if f[0] == p), default=len(crash["frames"])))
    return edits.excerpt(files, [{"path": p, "names": wanted[p]} for p in order])


def how_to_test(files: dict[str, str], crash: dict[str, Any]) -> str:
    """The real module names and one existing test of the crashed module: without them the model invents imports
    (first live trial: « from usine.context import RunContext », a module that does not exist)."""
    code = {p: c for p, c in files.items() if p.startswith("src/")}
    module = Path(crash["frames"][-1][0]).stem
    near = sorted(
        (len(c), p) for p, c in files.items() if p.startswith("tests/") and re.search(rf"^(from|import) usine\b.*\b{module}\b", c, re.M)
    )
    example = f"\n\nAN EXISTING TEST OF THIS MODULE (copy its imports and fakes):\n=== {near[0][1]} ===\n{files[near[0][1]][:5000]}" if near else ""
    return f"THE MODULES THAT EXIST (src/usine/x.py is imported as usine.x):\n{edits.index(code)[:7000]}{example}"


def test_path(crash: dict[str, Any]) -> str:
    return f"tests/test_selfheal_{crash['sig']}.py"


def right_imports(files: dict[str, str], source: str) -> str:
    """« from usine.x import Name » pointed at the module that really defines Name (live trials: the model wrote
    usine.context, then usine.contracts, for usine.adapters.base.RunContext)."""
    home: dict[str, list[str]] = {}
    defined: dict[str, set[str]] = {}
    for path, text in files.items():
        if path.startswith("src/usine/"):
            module = path[4:-3].replace("/", ".").removesuffix(".__init__")
            defined[module] = {a or b for a, b in re.findall(r"^(?:def|class) (\w+)|^(\w+)\s*[:=]", text, re.M)}
            for name in re.findall(r"^(?:def|class) (\w+)", text, re.M):
                home.setdefault(name, []).append(module)

    def fix(m: re.Match[str]) -> str:
        indent, module, names = m.group(1), m.group(2), [n.strip() for n in m.group(3).split(",") if n.strip()]
        lines = []
        for name in names:
            plain = name.split(" as ")[0]
            where = home.get(plain, [])
            submodule = f"{module}.{plain}" in defined
            good = plain in defined.get(module, set()) or submodule or len(where) != 1
            lines.append(f"{indent}from {module if good else where[0]} import {name}")
        return "\n".join(lines)

    return re.sub(r"^([ \t]*)from (usine[\w.]*) import ([\w ,]+?)[ \t]*$", fix, source, flags=re.M)


def proposal_problems(files: dict[str, str], answer: dict[str, Any], crash: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    changed, problems = edits.apply(files, answer)
    test = test_path(crash)
    if test in changed:
        changed[test] = right_imports(files, changed[test])
    for p in changed:
        if p in PROTECTED or not (p == test or (p.startswith("src/usine/") and p.endswith(".py") and ".." not in p)):
            problems.append(f"{p}: you may only change files under src/usine/ and write {test}")
    if test not in changed:
        problems.append(f"write the test {test} (new file, in \"files\") that fails without your change")
    elif "def test_" not in changed[test] or "assert" not in changed[test]:
        problems.append(f"{test} needs a test function with an assert")
    if not any(p.startswith("src/") for p in changed):
        problems.append("change the code under src/usine/, a test alone repairs nothing")
    return changed, problems or edits.syntax_problems(changed)


def ask_fixer(usine: Any, crash: dict[str, Any], files: dict[str, str], refused: str) -> dict[str, str]:
    from .builtins.llm import ask_json

    ctx = SimpleNamespace(
        params={}, inputs={}, settings=usine.settings, gate=usine.gate, llm_calls=[], remaining_s=1800.0,
        task=SimpleNamespace(ticket_id=crash["tasks"][0]["ticket"], title="auto-réparation"),
        log=lambda m: log.info("%s", m),
    )
    kept: dict[str, str] = {}

    def check(answer: dict[str, Any]) -> str | None:
        changed, problems = proposal_problems(files, answer, crash)
        kept.clear()
        kept.update({} if problems else changed)
        return "\n- ".join(problems[:6]) if problems else None

    prompt = (
        "A step of this Python program (the package `usine`) crashed because of a bug in its own code.\n\n"
        f"TRACEBACK:\n{crash['trace']}\n\nCODE:\n{relevant(files, crash)}\n\n{how_to_test(files, crash)}\n\n"
        f"Fix the cause with the smallest change. Add the test {test_path(crash)} (pytest, imports from `usine`, replaces "
        "any network or model call by a fake) that fails now with this crash and passes with your change.\n"
        + (f"\nA previous attempt was refused: {refused}\n" if refused else "")
        + f"\n{edits.RULES}"
    )
    ask_json(ctx, "coder", prompt, edits.EDITS_SCHEMA, system="You are a careful Python maintainer.", retries=2, check=check)
    return dict(kept)


# ---------------------------------------------------------------------------- trying the change on a copy


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if r.returncode:
        raise RuntimeError(f"git {args[0]}: {(r.stderr or r.stdout)[-500:]}")
    return r.stdout.strip()


def _pytest(copy: Path, targets: list[str]) -> tuple[bool, str]:
    env = {**os.environ, "PYTHONPATH": str(copy / "src"), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("USINE_HOME", None)  # the tests never touch the real factory
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets],
        cwd=copy, capture_output=True, timeout=3600, env=env,
    )
    return r.returncode == 0, (r.stdout + r.stderr).decode("utf-8", errors="replace")[-4000:]


def _failed(output: str) -> set[str]:
    return set(re.findall(r"^(?:FAILED|ERROR) (\S+)", output, re.M))


def _write(copy: Path, path: str, content: str) -> None:
    dest = copy / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8", newline="")


def try_change(repo: Path, copy: Path, changed: dict[str, str], crash: dict[str, Any]) -> tuple[str | None, str]:
    """(commit id, "") when the change holds and is now in the repository, else (None, why)."""
    base = _git(repo, "rev-parse", "HEAD")
    if copy.exists():
        shutil.rmtree(copy, ignore_errors=True)
    _git(repo, "worktree", "prune")
    _git(repo, "worktree", "add", "--force", "--detach", str(copy), base)
    try:
        test = test_path(crash)
        _write(copy, test, changed[test])
        if _pytest(copy, [test])[0]:
            return None, "le test proposé passe déjà sans la correction : il ne prouve rien"
        for path, content in changed.items():
            _write(copy, path, content)
        ok, out = _pytest(copy, [test])
        if not ok:
            return None, f"le test échoue encore avec la correction : {out[-1500:]}"
        ok, out = _pytest(copy, [])
        if not ok:
            red = _failed(out)
            sources_changed = [p for p in changed if p != test]
            _git(copy, "checkout", "--", *sources_changed)
            already = _failed(_pytest(copy, sorted(red))[1]) if red else set()
            if not red or red - already:
                return None, f"la suite de tests casse : {', '.join(sorted(red - already))[:600] or out[-600:]}"
            for path in sources_changed:
                _write(copy, path, changed[path])
        _git(copy, "add", "--", *changed)
        _git(copy, "commit", "-m", f"Auto-réparation : {crash['what'][:100]}\n\nPanne {crash['sig']}, test {test}.")
        sha = _git(copy, "rev-parse", "HEAD")
        try:  # someone may have committed meanwhile; local edits of the same files make git refuse, which is wanted
            _git(repo, "merge", "--ff-only", sha) if _git(repo, "rev-parse", "HEAD") == base else _git(repo, "cherry-pick", sha)
        except RuntimeError as e:
            if (repo / ".git" / "CHERRY_PICK_HEAD").exists():
                _git(repo, "cherry-pick", "--abort")
            return None, f"la correction ne s'applique pas sur le code actuel : {e}"
        return _git(repo, "rev-parse", "HEAD"), ""
    finally:
        try:
            _git(repo, "worktree", "remove", "--force", str(copy))
        except RuntimeError as e:
            log.warning("%s", e)


# ---------------------------------------------------------------------------- the loop


def _tell(home: Path, crash: dict[str, Any], text: str) -> None:
    for tid in {x["ticket"] for x in crash["tasks"]}:
        atelier.update(home, tid, analyse="verdict", verdict=f"Auto-réparation : {text}"[:1500])


def with_the_card(usine: Any, work: Callable[[], Any]) -> Any:
    """The model is only asked while the card is free, and unloaded right after: a text model left beside a video being
    made stalls it (16/12). None when the card is taken; no attempt is counted then."""
    resources, gate = getattr(usine, "resources", None), usine.gate
    if gate and gate.blocked():
        return None
    lease = None
    if resources:
        lease = resources.try_acquire(ResourceRequirements(gpu_vram_mb=12000, exclusive=["ollama"]), holder="selfheal")
        if lease is None:
            return None
    try:
        return work()
    finally:
        if gate:
            gate.unload_ollama()
        if lease:
            resources.release(lease)


def heal(usine: Any, crash: dict[str, Any], repo: Path = REPO, fixer: Callable[..., dict[str, str]] = ask_fixer) -> str:
    """One crash, up to MAX_ATTEMPTS. Returns "corrigee" or "abandonnee"."""
    home, sig = Path(usine.settings.home), crash["sig"]
    done = state(home).get(sig, {})
    attempts, why = int(done.get("attempts", 0)), str(done.get("detail", ""))
    while attempts < MAX_ATTEMPTS:
        attempts += 1
        save(home, sig, status="en cours", attempts=attempts, what=crash["what"], tasks=crash["tasks"], detail=why)
        _tell(home, crash, f"panne du code de l'usine ({crash['what']}), correction en cours, essai {attempts}/{MAX_ATTEMPTS}.")
        try:
            changed = with_the_card(usine, partial(fixer, usine, crash, sources(repo), why))
            if changed is None:
                save(home, sig, status="en attente", attempts=attempts - 1)
                _tell(home, crash, "panne du code de l'usine, correction dès que la carte graphique sera libre.")
                return "attente"
            sha, why = try_change(repo, home / "selfheal", changed, crash)
        except Exception as e:  # a repair that breaks is a refused attempt, never a dead factory
            log.exception("self repair of %s", sig)
            sha, why = None, f"{type(e).__name__}: {e}"[:600]
        if sha:
            save(home, sig, status="corrigee", commit=sha, detail="")
            _tell(home, crash, f"code corrigé et testé (commit {sha[:8]}), les étapes repartent après le redémarrage.")
            return "corrigee"
        save(home, sig, detail=why)
    save(home, sig, status="abandonnee")
    for tid in {x["ticket"] for x in crash["tasks"]}:
        ticket = usine.store.get(Ticket, tid)
        atelier.ask(home, tid, "corriger", ticket.title if ticket else tid)
    _tell(home, crash, f"pas réussie après {MAX_ATTEMPTS} essais ({why[:400]}), transmise à l'atelier.")
    return "abandonnee"


def relaunch_repaired(usine: Any, version: str, repo: Path = REPO) -> list[str]:
    """After a restart: the steps stopped by a crash that this code now holds the repair of are tried again."""
    home, again = Path(usine.settings.home), []
    for sig, s in state(home).items():
        if s.get("status") != "corrigee" or not version:
            continue
        try:
            _git(repo, "merge-base", "--is-ancestor", s["commit"], version)
        except RuntimeError:
            continue
        for x in s.get("tasks", []):
            task = usine.store.get(Task, x["task"])
            if task is not None and task.status == TaskStatus.FAILED:
                usine.engine.retry_task(task.id, reset_exclusions=True, by="usine (auto-réparation)")
                again.append(task.id)
        save(home, sig, status="relancee")
    return again


def code_time(version: str, repo: Path = REPO) -> float:
    try:
        return float(_git(repo, "log", "-1", "--format=%ct", version))
    except (RuntimeError, ValueError):
        return 0.0


def tick(usine: Any, restart: Callable[[], Any], version: str, since: float | None = None) -> str | None:
    """One pass: relaunch what a repair unblocked, else repair one new crash. A crash that comes back after its repair
    is repaired again, within the same total of attempts."""
    relaunch_repaired(usine, version)
    since = code_time(version) if since is None else since
    known = state(usine.settings.home)
    for sig, crash in crashes(usine.store).items():
        status = known.get(sig, {}).get("status")
        if status == "corrigee":  # waits for the restart
            continue
        if crash["at"] < since:  # the code changed since this crash: try it first, it may be repaired already
            for x in crash["tasks"]:
                usine.engine.retry_task(x["task"], reset_exclusions=True, by="usine (auto-réparation)")
            _tell(Path(usine.settings.home), crash, "le code a changé depuis cette panne, les étapes repartent.")
            continue
        if status == "abandonnee":
            continue
        result = heal(usine, crash)
        if result == "corrigee":
            restart()
        return result
    return None
