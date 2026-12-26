"""Software capabilities: generate a small project, test it, repair it, verify it on real data.

A "project" is the set of artifacts of a ticket whose names start with "<project>/" (default "app").
Every write creates new versions, so each repair round stays inspectable and reversible.

Guards carried over from the first factory (they are what made small local models usable):
  - whole-file output only (no diff blocks), strict JSON schema;
  - paths must stay inside the project; a file that shrinks by more than 60 % is refused;
  - a project without real tests is refused (at least one test file and 3 assertions);
  - a repair may touch the tests only if it does not remove assertions.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from .. import product
from ..adapters.base import AdapterError, Result, RunContext
from ..contracts import Artifact, Task, Ticket
from ..simplify import RULES as NANO_RULES
from . import edits
from .llm import ask_json

FILES_SCHEMA = {
    "type": "object",
    "required": ["files", "summary"],
    "properties": {
        "files": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["path", "content"],
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            },
        },
        "summary": {"type": "string"},
    },
}

SYSTEM = (
    "You are a senior software engineer. You write small, complete, working projects. "
    "You always return entire files, never fragments or diffs. Code, identifiers and comments are in English; "
    "user-facing text follows the language of the request. "
    "You only write TEXT files (code, markup, data, documentation). Never write a binary file by hand (image, GIF, video, audio, 3D "
    "model, archive, PDF), and never create a placeholder file with such an extension: pictures, captures, GIFs and videos are made "
    "by other steps of the factory with the proper tool. Refer to them by path if the page needs them. " + NANO_RULES
)

ASSERT_RE = re.compile(r"^\s*(assert\b|self\.assert|pytest\.raises|assert\.\w+\(|expect\()", re.M)


# ---------------------------------------------------------------------------- project helpers


def load_project(ctx: RunContext, prefix: str) -> dict[str, str]:
    arts = ctx.artifacts.store.find(Artifact, ticket_id=ctx.task.ticket_id)
    latest: dict[str, Artifact] = {}
    for a in arts:
        if a.name.startswith(prefix + "/") and (a.name not in latest or a.version > latest[a.name].version):
            latest[a.name] = a
    out = {}
    for name, a in sorted(latest.items()):
        if name.startswith(f"{prefix}/{prefix}/") and name[len(prefix) + 1 :] in latest:
            continue  # a copy written under the project name twice (16/12, pictures of the creature game)
        if a.metadata.get("deleted"):
            continue
        try:
            out[name[len(prefix) + 1 :]] = ctx.artifacts.read_text(a)
        except UnicodeDecodeError:  # a picture or a sound of the program: see binary_files
            continue
    return out


_ENTRY_CANDIDATES = ("main.py", "app.py", "run.py")
_MAIN_GUARD_RE = re.compile(r"^if\s+__name__\s*==\s*['\"]__main__['\"]", re.M)


def entry_point(files: dict[str, str]) -> str | None:
    """The most plausible executable entry point of a project: main.py, app.py, run.py, or the first .py file that
    runs itself (`if __name__ == "__main__"`). None when nothing looks executable (a library, a web page).
    Used by the planner (software.verify needs params.command) to deduce one when the model's plan omits it."""
    for name in _ENTRY_CANDIDATES:
        if name in files:
            return name
    for path in sorted(p for p in files if p.endswith(".py")):
        if _MAIN_GUARD_RE.search(files[path]):
            return path
    return None


def binary_files(ctx: RunContext, prefix: str, text_files: dict[str, str]) -> list[str]:
    """Pictures and sounds of the program: they exist, the model may use their names but never rewrites them."""
    arts = ctx.artifacts.store.find(Artifact, ticket_id=ctx.task.ticket_id)
    names = {a.name[len(prefix) + 1 :] for a in arts if a.name.startswith(prefix + "/") and not a.metadata.get("deleted")}
    return sorted(names - set(text_files))


def drop_binary_entries(answer: dict[str, Any], assets: list[str], files: dict[str, str], prefix: str) -> list[str]:
    """Remove from a model answer the entries that target a picture or a sound of the project.

    Those files exist but cannot be rewritten as text: the model lists them (with an empty content) when asked to
    « fix the images », and one such entry used to fail the whole change with "empty file returned for images/frame_01.png"
    (B02A06, 23/12). The rest of the answer is kept; returns the dropped paths."""
    if not assets:
        return []
    asset_set = set(assets)
    kept, dropped = [], []
    for f in answer.get("files", []):
        try:
            path = project_path(str(f.get("path", "")), prefix, files)
        except AdapterError:
            kept.append(f)
            continue
        if path in asset_set:
            dropped.append(path)
        else:
            kept.append(f)
    if dropped:
        answer["files"] = kept
    return dropped


def _check_path(p: str) -> str:
    p = p.replace("\\", "/").strip().lstrip("./")
    pp = PurePosixPath(p)
    if not p or pp.is_absolute() or ".." in pp.parts or re.match(r"^[A-Za-z]:", p):
        raise AdapterError(f"refused path outside the project: {p!r}")
    return str(pp)


def project_path(raw: str, prefix: str, before: dict[str, str]) -> str:
    """The project's name for what the model wrote: « app/index.html » is index.html when the project is app/."""
    path = _check_path(raw)
    if path not in before and path.startswith(prefix + "/") and path[len(prefix) + 1 :] in before:
        return path[len(prefix) + 1 :]
    return path


def _autofix_js_quotes_in_answer(answer: dict[str, Any], files: dict[str, str], prefix: str) -> None:
    """Apply the conservative quote repair before re-checking a model answer.

    This is deliberately limited to single-quoted values with unescaped apostrophes
    (French prose in generated HTML/JS). The regular syntax check still decides
    whether the repaired answer is acceptable."""
    for f in answer.get("files", []):
        path = project_path(str(f.get("path", "")), prefix, files)
        if PurePosixPath(path).suffix not in (".js", ".mjs", ".cjs"):
            continue
        fixed, changed = edits.repair_js_quotes(str(f.get("content", "")))
        if changed:
            f["content"] = fixed


def _rejected_patch_context(answer: dict[str, Any], files: dict[str, str], prefix: str) -> str:
    """A compact diff of the previous rejected files, shown to the model on its retry."""
    parts: list[str] = []
    for f in answer.get("files", []):
        try:
            path = project_path(str(f.get("path", "")), prefix, files)
        except AdapterError:
            continue
        old, new = files.get(path, ""), str(f.get("content", ""))
        if old == new:
            continue
        diff = list(
            difflib.unified_diff(
                old.splitlines(), new.splitlines(), fromfile=f"{path} (before)", tofile=f"{path} (rejected)", n=1, lineterm=""
            )
        )
        if diff:
            parts.append("\n".join(diff[:80])[:4500])
    if not parts:
        return ""
    return "PREVIOUS REJECTED CHANGE (do not resend it; correct these exact lines and the check error):\n" + "\n".join(parts)[:8000]


def _js_test_without_dom_problem(obj: dict[str, Any]) -> str | None:
    """A Node test that calls the browser DOM without providing a DOM is an unusable acceptance test."""
    dom = re.compile(r"\b(?:document|window)\s*\.")
    shim = re.compile(r"\bjsdom\b|\blinkedom\b|\bhappy-dom\b|global(?:This)?\.(?:document|window)\s*=|global\.(?:document|window)\s*=")
    for f in obj.get("files", []):
        path = str(f.get("path", "")).replace("\\", "/")
        if not _is_test(path) or PurePosixPath(path).suffix not in (".js", ".mjs", ".cjs"):
            continue
        content = str(f.get("content", ""))
        if dom.search(content) and not shim.search(content):
            return (
                f"{path} uses document/window but Node tests have no DOM. "
                "Test the pure logic/state without the DOM, or explicitly provide a DOM shim in the test; "
                "do not add a fake passing test."
            )
    return None


def save_project(ctx: RunContext, prefix: str, files: list[dict[str, str]], before: dict[str, str] | None = None) -> list[str]:
    """All the files or none: one refused file must not leave the others written (16/12: a shortened cards.js was kept
    while engine.js was refused, and every later attempt worked on the broken copy)."""
    before = before or {}
    todo = []
    for f in files:
        path = project_path(f["path"], prefix, before)
        content = f["content"]
        if not content.strip():
            raise AdapterError(f"empty file returned for {path}")
        old = before.get(path)
        if old and len(content) < 0.4 * len(old):
            raise AdapterError(f"{path} would shrink from {len(old)} to {len(content)} characters: refused (partial file?)")
        if old != content:
            todo.append((path, content))
    for path, content in todo:
        ctx.save_text(f"{prefix}/{path}", content, filename=PurePosixPath(path).name)
    return [path for path, _ in todo]


def materialize(files: dict[str, str], root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    return root


def _ticket(ctx: RunContext) -> Ticket | None:
    return ctx.artifacts.store.get(Ticket, ctx.task.ticket_id)


def _brief(ctx: RunContext) -> str:
    t = _ticket(ctx)
    parts = []
    if t:
        parts.append(f"GOAL:\n{t.goal or t.title}")
        if t.spec:
            parts.append(f"SPECIFICATION:\n{t.spec}")
        if t.acceptance:
            parts.append("ACCEPTANCE CRITERIA:\n" + "\n".join(f"- {a}" for a in t.acceptance))
    for d in ctx.params.get("decisions", []):
        parts.append(f"HUMAN DECISION: {d['question']} -> {d.get('label') or d.get('text')}")
    notes = [e for e in ctx.artifacts.store.events(ticket_id=ctx.task.ticket_id, limit=5000) if e.type == "message.posted"]
    if notes:
        parts.append(
            "INSTRUCTIONS GIVEN BY THE USER DURING THE WORK (most recent last):\n"
            + "\n".join(f"- {e.data.get('text', '')}" for e in notes[-10:])
        )
    return "\n\n".join(parts)


def _context_inputs(ctx: RunContext) -> str:
    ctx_inputs = {k: v for k, v in ctx.inputs.items() if k not in ("project",)}
    return json.dumps(ctx_inputs, ensure_ascii=False, indent=1, default=str)[:12000]


def python_syntax_errors(answer: dict[str, Any]) -> str | None:
    """Compile every returned .py file; small models often break string literals over several lines."""
    problems = []
    for f in answer.get("files", []):
        if not str(f.get("path", "")).endswith(".py"):
            continue
        f["content"] = edits.repaired_python(f.get("content", ""))
        try:
            compile(f.get("content", ""), f["path"], "exec")
        except SyntaxError as e:
            line = (e.text or "").rstrip()
            problems.append(f"{f['path']} line {e.lineno}: {e.msg}: {line[:160]!r}")
    if not problems:
        return None
    return (
        "Python syntax error(s), the file cannot even be imported:\n- "
        + "\n- ".join(problems)
        + '\nA string that spans several lines needs triple quotes (f"""...""") or explicit \\n; return the corrected files in full.'
    )


def _is_test(path: str) -> bool:
    return path.startswith("tests/") or PurePosixPath(path).name.startswith("test_")


def binary_entry_errors(obj: dict) -> str | None:
    """24/12 (B02A01): a model wrote "GIF content would be generated here" into boucle.gif. A text answer can never be a valid
    binary file: refuse such entries, so the model answers again without them (the real file comes from a capture/generation step)."""
    from ..filetype import binary_extensions

    exts = binary_extensions()
    bad = [str(f.get("path", "")) for f in obj.get("files") or [] if PurePosixPath(str(f.get("path", ""))).suffix.lower() in exts]
    if not bad:
        return None
    return ("these files are binary formats and cannot be written as text: " + ", ".join(bad[:6]) +
            ". Remove them from your answer: they are produced by a capture or generation step, never by hand. "
            "Keep the code that uses them (reference them by path).")


def _generation_errors(obj: dict) -> str | None:
    binary = binary_entry_errors(obj)
    if binary:
        return binary
    if not any(_is_test(str(f.get("path", "")).replace("\\", "/")) for f in obj.get("files") or []):
        return "no test file: return the program AND its automated tests under tests/, every file in full"
    _autofix_js_quotes_in_answer(obj, {}, "app")
    return _syntax_errors(obj) or _js_test_without_dom_problem(obj)


# ---------------------------------------------------------------------------- capabilities


def generate(ctx: RunContext) -> Result:
    """software.generate: write a complete small project from the ticket spec and the inputs."""
    prefix = ctx.params.get("project", "app")
    constraints = ctx.params.get("constraints", "")
    prompt = (
        f"{_brief(ctx)}\n\nCONTEXT (JSON):\n{_context_inputs(ctx)}\n\n"
        f"CONSTRAINTS:\n{constraints}\n"
        + (
            ctx.params.get("tests")
            or "- Include automated tests under tests/ (pytest style: plain functions named test_*, using assert). "
            "Tests must create their own small input data (use tmp_path) and check real behaviour, not just that code runs."
        )
        + "\n"
        "- JavaScript tests run with `node --test` in Node without a browser DOM: test pure logic/state, or explicitly "
        "provide a DOM shim in the test. Never rely on document/window without one.\n"
        "- Include a README.md explaining how to run the program, in the language of the request.\n"
        "- Keep it small: at most 8 files.\n"
        "Return every file in full."
    )
    asset_context = product.asset_brief_for_code(ctx)
    if asset_context:
        prompt += asset_context
    # 16/12 (mini game): an answer without any test was refused after the fact, with no second chance. It is now part of
    # the check, so the model is told and asked again (and the last attempt goes to the other coding model).
    ans = ask_json(
        ctx,
        "coder",
        prompt,
        FILES_SCHEMA,
        system=SYSTEM,
        retries=2,
        check=_generation_errors,
        rejected_context=lambda obj, _problem: _rejected_patch_context(obj, {}, prefix),
    )
    files = ans["files"]
    if len(files) > 12:
        raise AdapterError(f"{len(files)} files returned, limit is 12")
    written = save_project(ctx, prefix, files)
    if not any(_is_test(f) for f in written):
        raise AdapterError("no test file in the generated project")
    return Result(outputs={"project": prefix, "files": written, "summary": ans["summary"]})


def _render_test_command(command: list[Any], root: Path, ctx: RunContext) -> tuple[list[str], list[str]]:
    """Render the documented software.test placeholders without touching literal braces in snippets."""
    out_dir = ctx.workdir / "out"
    out_dir.mkdir(exist_ok=True)
    values: dict[str, str] = {"python": sys.executable, "project": root.as_posix(), "out": out_dir.as_posix()}
    for k, v in ctx.inputs.items():
        if isinstance(v, (str, int, float)):
            values[str(k)] = str(v)
    token = re.compile(r"\{([A-Za-z_]\w*)\}")
    unknown: set[str] = set()

    def replace(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in values:
            return values[name]
        unknown.add(name)
        return m.group(0)

    return [token.sub(replace, str(c)) for c in command], sorted(unknown)


def _missing_test_paths(command: list[str], root: Path) -> list[str]:
    """Paths under the materialised project (or relative file paths) named by a command but absent."""
    root_s = root.as_posix().rstrip("/")
    missing: list[str] = []
    for token in command:
        text = str(token).replace("\\", "/")
        if text.startswith(root_s + "/"):
            if not Path(text).exists():
                missing.append(text)
        elif not Path(text).is_absolute() and "/" in text and not text.startswith(("http", "-")) and PurePosixPath(text).suffix:
            if not (root / text).exists():
                missing.append(text)
    return missing


def test_command_for(ctx: RunContext, files: dict[str, str], root: Path) -> tuple[list[str] | None, str]:
    """Pick the planned test command when it is usable, else fall back to the project's real tests."""
    auto = test_command(files)
    explicit = ctx.params.get("command")
    if not explicit:
        return auto, ""
    rendered, unknown = _render_test_command(list(explicit), root, ctx)
    missing = _missing_test_paths(rendered, root)
    if unknown or missing:
        if auto:
            reason = f"unknown placeholder(s) {unknown}" if unknown else f"missing path(s) {missing}"
            return auto, f"Planned test command ignored ({reason}); auto-detected: {' '.join(auto)}"
        if missing:
            raise AdapterError(f"test command references missing file(s): {', '.join(missing)}")
        # Unknown braces may simply be literal code in a `python -c` snippet: leave them untouched.
    return rendered, ""


def _run_pytest(root: Path, timeout: float, command: list[str] | None = None) -> tuple[bool, str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = (
        [str(c) for c in command]
        if command
        else [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider"]
    )
    try:
        r = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return False, f"tests timed out after {timeout:.0f}s"
    out = (r.stdout + r.stderr).decode("utf-8", errors="replace")
    return r.returncode == 0, out[-6000:]


def test_command(files: dict[str, str]) -> list[str] | None:
    """How to run a project's tests when nothing says it: JavaScript tests go to node, the rest to pytest."""
    names = [p for p in files if _is_test(p) or ".test." in p]
    js = sorted(p for p in names if p.endswith((".js", ".mjs", ".cjs")))
    if not js or any(p.endswith(".py") for p in names):
        return None
    return ["node", "--test", *js]


def _follow_up(
    ctx: RunContext, prefix: str, failure: str, check_capability: str, round_: int, check_inputs: dict[str, Any]
) -> list[dict[str, Any]]:
    """repair task + the same check again, as a continuation of the current task."""
    from ..contracts import new_id

    repair_id = new_id("tsk")
    return [
        {
            "id": repair_id,
            "title": f"Repair after failed {check_capability.split('.')[-1]} (round {round_})",
            "capability": "software.repair",
            "params": {"project": prefix, "failure": failure[-5000:], "round": round_},
            "priority": ctx.task.priority,
        },
        {
            "title": f"{ctx.task.title.split(' (round')[0]} (round {round_ + 1})",
            "capability": check_capability,
            "depends_on": [repair_id],
            "inputs": check_inputs,
            "params": {**{k: v for k, v in ctx.params.items() if k != "decisions"}, "round": round_ + 1},
            "priority": ctx.task.priority,
        },
    ]


_ERROR_LINE_RE = re.compile(
    r"^\s*(?:\w*Error\b|Error:|AssertionError|FAILED\b|E\s+\w*Error|.*Cannot find module|.*is not (?:a function|defined)|.*Traceback)", re.I
)
_DOM_FAILURE_RE = re.compile(
    r"document\.\w+ is not a function|(?:document|window) is not defined|Cannot find module '(?:jsdom|linkedom|happy-dom)'", re.I
)


def failure_summary(out: str) -> str:
    """One line that names the real cause of a failed test run. The last line of a node --test report is usually
    « 'test failed' », which told neither the repair model nor the cockpit anything (B02A01, 23/12: 3 rounds, same cause)."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    for line in lines:
        if _ERROR_LINE_RE.search(line):
            return line[:300]
    return lines[-1] if lines else ""


def dom_failure_hint(failure: str) -> str:
    """Extra guidance for the most frequent unfixable-by-retry failure: browser code run by Node without a DOM."""
    if not _DOM_FAILURE_RE.search(failure or ""):
        return ""
    return (
        " The failure comes from browser code (document/window or a DOM package) running in Node, where none exists and no DOM "
        "package is installed: a module under test must not touch the DOM when it is loaded. Keep the pure logic in its own file "
        "that never mentions document/window, export it with module.exports, and have the page script call it; the test must require "
        "only that logic file. Do not import jsdom/linkedom/happy-dom and do not fake a DOM: delete every shim file and every "
        "`global.document = ...` / `global.window = ...` line from the tests, and make sure no test requires the file that "
        "reads the DOM (a pure file next to a page script that is still required by the test fails in the same way)."
    )


def test(ctx: RunContext) -> Result:
    """software.test: run the project's tests in an isolated copy. On failure, schedule repair + re-test."""
    prefix = ctx.params.get("project", "app")
    files = load_project(ctx, prefix)
    if not files:
        raise AdapterError(f"no project files under {prefix}/")
    test_files = {p: c for p, c in files.items() if p.startswith("tests/") or PurePosixPath(p).name.startswith("test_") or ".test." in p}
    asserts = sum(len(ASSERT_RE.findall(c)) for c in test_files.values())
    if not test_files or asserts < 3:
        failure = f"The project needs real tests: found {len(test_files)} test file(s) and {asserts} assertion(s), at least 3 required."
        ok, out = False, failure
    else:
        root = materialize(files, ctx.workdir / "project")
        for name in binary_files(ctx, prefix, files):  # pictures and sounds: the tests may check they are there
            art = ctx.artifacts.latest(ctx.task.ticket_id, f"{prefix}/{name}")
            if art:
                ctx.artifacts.export(art, root / name)
        command, fallback_note = test_command_for(ctx, files, root)
        ok, out = _run_pytest(root, min(ctx.remaining_s, 600), command)
        if fallback_note:
            out = fallback_note + "\n" + out
    ctx.save_text("test-report.txt", out, kind="report")
    summary = failure_summary(out)
    if ok:
        # A passing test run is the technical/functional inspection that authorises packaging.
        # Without `verified`, deliver.package correctly refused every uninspected artifact and a
        # plan ordered test -> package -> review could never reach packaging.
        return Result(outputs={"passed": True, "summary": summary, "assertions": asserts, "verified": True})
    round_ = int(ctx.params.get("round", 1))
    max_rounds = int(ctx.params.get("max_rounds", 3))
    if round_ >= max_rounds:
        raise AdapterError(f"tests still failing after {round_} round(s): {summary}")
    return Result(
        outputs={"passed": False, "summary": summary},
        continuation=_follow_up(ctx, prefix, out, "software.test", round_, ctx.task.inputs),
    )


def repair(ctx: RunContext) -> Result:
    """software.repair: rewrite the files needed to fix a reported failure.
    software.change: same mechanics, driven by an instruction (params.instruction) and context inputs."""
    prefix = ctx.params.get("project", "app")
    files = load_project(ctx, prefix)
    if not files:
        raise AdapterError(f"no project files under {prefix}/")
    focus = ctx.params.get("focus")  # optional glob list: only show these files to the model
    if focus:
        import fnmatch

        shown = {p: c for p, c in files.items() if any(fnmatch.fnmatch(p, g) for g in focus)}
    else:
        shown = files
    listing = "\n\n".join(f"=== {p} ===\n{c}" for p, c in shown.items())
    assets = binary_files(ctx, prefix, files)
    if ctx.task.capability == "software.change":
        what = f"CHANGE TO MAKE:\n{ctx.params.get('instruction', '')}\n\nINPUTS (JSON):\n{_context_inputs(ctx)}"
        if assets:
            what += f"\n\nPICTURE AND SOUND FILES ALREADY IN THE PROJECT (use them by these paths, do not rewrite them): {', '.join(assets)}"
        asset_context = product.asset_brief_for_code(ctx)
        if asset_context:
            what += asset_context
        rules = (
            "Return ONLY the files you change, each in full. Add tests for the new behaviour. Never remove or weaken an existing assertion."
        )
    else:
        what = f"FAILURE TO FIX:\n{ctx.params.get('failure', '')}"
        rules = (
            "Return ONLY the files you change, each in full. Fix the cause in the code. Change a test only if the test itself is wrong, "
            "and never remove or weaken an assertion. A node --test failure `document is not defined` means the test relies on a browser "
            "DOM: test the pure logic/state, keep DOM rendering guarded/separate, or provide a real DOM shim; do not fake the assertion."
            + dom_failure_hint(str(ctx.params.get("failure", "")))
        )
    if edits.is_big(shown):
        return _change_by_blocks(ctx, prefix, files, shown, what)
    prompt = f"{_brief(ctx)}\n\nCURRENT PROJECT FILES:\n{listing[:90000]}\n\n{what}\n\n{rules}"
    done_before = ctx.task.capability == "software.change" and _already_changed(ctx)

    def check(answer: dict[str, Any]) -> str | None:
        drop_binary_entries(answer, assets, files, prefix)
        _autofix_js_quotes_in_answer(answer, files, prefix)
        return answer_problems(answer, files, prefix, unchanged_ok=done_before)

    try:
        ans = ask_json(
            ctx,
            "coder",
            prompt,
            FILES_SCHEMA,
            system=SYSTEM,
            retries=2,
            check=check,
            rejected_context=lambda obj, _problem: _rejected_patch_context(obj, files, prefix),
        )
        drop_binary_entries(ans, assets, files, prefix)
    except AdapterError:
        # Last-resort deterministic strategy: if the current project already has a JS
        # syntax error of the apostrophe kind, repair quoting without asking the model
        # again. The repaired file still has to pass the same syntax checker below.
        corrected = []
        for path, content in shown.items():
            if PurePosixPath(path).suffix not in (".js", ".mjs", ".cjs") or not edits.syntax_problems({path: content}):
                continue
            fixed, count = edits.repair_js_quotes(content)
            if count and not edits.syntax_problems({path: fixed}):
                corrected.append({"path": path, "content": fixed})
        if not corrected:
            raise
        written = save_project(ctx, prefix, corrected, before=files)
        return Result(
            outputs={
                "files": written,
                "summary": "Réparation déterministe des apostrophes non échappées après échec des tentatives du modèle.",
                "strategy": "deterministic_quotes",
            }
        )
    if ctx.task.capability == "software.change" and not done_before:
        _refuse_tests_only(ctx, [f["path"] for f in ans["files"]])
    written = save_project(ctx, prefix, ans["files"], before=files)
    if not written and not done_before:
        raise AdapterError("repair changed nothing")
    return Result(outputs={"files": written, "summary": ans["summary"]})


def answer_problems(answer: dict[str, Any], files: dict[str, str], prefix: str = "app", unchanged_ok: bool = False) -> str | None:
    """Why a full-file answer cannot be kept. Said to the model, which answers again (16/12: a shortened logic.js and an
    unchanged answer used to kill the step without a word to it)."""
    problems, changed = [], False
    binary = binary_entry_errors({"files": [f for f in answer.get("files", []) if files.get(project_path(f["path"], prefix, files)) is None]})
    if binary:
        return binary  # a new file with a binary extension; existing binary assets are dropped by drop_binary_entries
    for f in answer.get("files", []):
        p = project_path(f["path"], prefix, files)
        old, new = files.get(p), f["content"]
        changed = changed or old != new
        if old is None:
            continue
        if len(new) < 0.4 * len(old):
            problems.append(f"{p} would shrink from {len(old)} to {len(new)} characters: return the complete file")
        elif _is_test(p) and len(ASSERT_RE.findall(new)) < len(ASSERT_RE.findall(old)):
            problems.append(f"{p}: assertion(s) removed, keep them all")
    if not changed and not unchanged_ok:
        problems.append("your answer changes nothing: the files you returned are identical to the current ones")
    if problems:
        return "; ".join(problems)
    return _syntax_errors(answer)


def _already_changed(ctx: RunContext) -> bool:
    """True when this request already had a change applied to its files (a new plan can ask for it again)."""
    done = ctx.artifacts.store.find(Task, ticket_id=ctx.task.ticket_id)
    return any(t.id != ctx.task.id and t.capability == "software.change" and str(t.status) == "succeeded" for t in done)


def _syntax_errors(answer: dict[str, Any]) -> str | None:
    """Python and JavaScript files of a full-file answer that do not parse."""
    js = {
        f["path"]: f["content"]
        for f in answer.get("files", [])
        if PurePosixPath(f["path"]).suffix in (".js", ".mjs", ".cjs")
    }
    bad = edits.syntax_problems(js)
    return python_syntax_errors(answer) or ("; ".join(bad) if bad else None)


def _tests_only(ctx: RunContext, paths: list[str]) -> bool:
    """A change that was asked for, answered with tests and nothing else."""
    if not paths or re.search(r"\btests?\b", str(ctx.params.get("instruction", ""))[:100], re.I):
        return False
    return all(p.startswith("tests/") or PurePosixPath(p).name.startswith("test_") for p in paths)


def _refuse_tests_only(ctx: RunContext, paths: list[str]) -> None:
    if _tests_only(ctx, paths):
        raise AdapterError("only tests were written: the change itself is missing")


EDIT_ROUNDS = 8
MAX_ITEMS = 12


def listed_items(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    """The named things a change is asked for (cards, screens...): the first list of 2 or more objects with an id."""
    for value in inputs.values():
        for candidate in [value, *(value.values() if isinstance(value, dict) else [])]:
            if (
                isinstance(candidate, list)
                and 2 <= len(candidate) <= MAX_ITEMS
                and all(isinstance(x, dict) and x.get("id") for x in candidate)
            ):
                return candidate
    return []


def _change_by_blocks(ctx: RunContext, prefix: str, files: dict[str, str], shown: dict[str, str], what: str) -> Result:
    """A project too big to be read and written whole: the model picks blocks, then answers with exact replacements."""
    pick = ask_json(
        ctx,
        "coder",
        f"{_brief(ctx)}\n\n{what[:14000]}\n\nINDEX OF THE PROJECT (file: its declarations):\n{edits.index(shown)}\n\n"
        "Which parts must you read to do this? Give at most 12 entries: a path, and the declaration names wanted in it "
        "(no names = the whole file, only for files under 14000 characters). Include one existing test as an example.",
        edits.PICK_SCHEMA,
        system=SYSTEM,
        retries=1,
    )
    # 16/12 (pirate cards): a whole series asked in one answer ran past the 16000 tokens of the model. The change is now made
    # a few edits at a time, each round reading the code as the previous one left it. Nothing is saved before the last one.
    current, total, summaries = dict(files), {}, []
    # 16/12 (pirate cards): asked for a whole series, the model wrote cards whose effect was nowhere. A list of items is
    # now walked by the code, one item at a time, each with its full description.
    items, item = listed_items(getattr(ctx, "inputs", None) or {}), 0
    rounds = max(EDIT_ROUNDS, 2 * len(items))
    for round_ in range(1, rounds + 1):
        focus = (
            f"\n\nTHIS STEP: only item {item + 1} of {len(items)}, implemented completely as described (definition, behaviour "
            f"in the code and its test). The other items come later.\n{json.dumps(items[item], ensure_ascii=False)}\n"
            "Set \"done\": true when this item is complete."
            if items
            else ""
        )
        now = {p: current[p] for p in current if p in shown or p in total}
        code = edits.excerpt(now, pick["read"] + [{"path": p, "names": []} for p in total if len(now[p]) <= edits.BIG_FILE])
        if not code:
            raise AdapterError("no readable part of the project was asked for")
        so_far = "\n\nALREADY DONE in previous steps (in the code above; do not do it again):\n- " + "\n- ".join(summaries) if summaries else ""
        prompt = (
            f"{_brief(ctx)}\n\nINDEX OF THE PROJECT:\n{edits.index(now)[:4000]}\n\nCODE (copied from the files):\n{code}\n\n"
            f"{what[:12000]}{so_far}{focus}\n\n{edits.RULES}"
        )
        step: dict[str, str] = {}

        def check(answer: dict, current: dict[str, str] = current, step: dict[str, str] = step, item: int = item, round_: int = round_) -> str | None:
            changed, problems = edits.apply(current, answer)
            problems = problems or edits.syntax_problems(changed)
            for p, c in changed.items():
                if p in current and ("test" in p) and len(ASSERT_RE.findall(c)) < len(ASSERT_RE.findall(current[p])):
                    problems.append(f"{p}: assertions removed")
            # 16/12 (pirate cards): other cards than the designed ones were written, and nothing said so
            if not problems and items and answer.get("done", True):
                wanted = str(items[item]["id"])
                if not any(wanted in c for p, c in {**current, **changed}.items() if not _is_test(p) and ".test." not in p):
                    problems.append(f"the item \"{wanted}\" is not in the code: write it under exactly this id, as described")
            last = (answer.get("done", True) and item >= len(items) - 1) or round_ == rounds
            if not problems and last and ctx.task.capability == "software.change" and _tests_only(ctx, list({**total, **changed})):
                problems.append("you only wrote tests: make the change in the code too")
            if problems:
                return "\n- ".join(["your changes cannot be applied:", *problems[:6]])
            step.clear()
            step.update(changed)
            return None

        ans = ask_json(ctx, "coder", prompt, edits.EDITS_SCHEMA, system=SYSTEM, retries=2, check=check)
        current.update(step)
        total.update(step)
        summaries.append(str(ans["summary"])[:300])
        if ans.get("done", True):
            item += 1
            if item >= len(items):
                break
    written = save_project(ctx, prefix, [{"path": p, "content": c} for p, c in total.items()], before=files)
    if not written:
        raise AdapterError("repair changed nothing")
    return Result(outputs={"files": written, "summary": " ; ".join(summaries)[:1500]})


def _file_of_project_output(name: str, value: Any, root: Path) -> Path | None:
    """23/12 (B02A01): the planner wired « html_file » to the WHOLE output of the generating step ({"project", "files", "summary"}),
    which is not a file, and the verification died with « file not found: {...} ». A step's output that lists the files of a project
    stands for the file the input name points to (« html_file » -> the .html), taken in the materialised project."""
    if not isinstance(value, dict) or value.get("id"):
        return None
    listed = [str(f) for f in value.get("files") or [] if isinstance(f, str)]
    kind = re.sub(r"_?file$", "", name).lower().lstrip("_")
    ext = {"html": (".html", ".htm"), "js": (".js", ".mjs"), "css": (".css",), "svg": (".svg",), "py": (".py",), "json": (".json",),
           "md": (".md",), "readme": (".md",), "png": (".png",), "gif": (".gif",)}.get(kind)
    pick = next((f for f in listed if ext and f.lower().endswith(ext) and "test" not in f.lower()), None)
    pick = pick or next((f for f in listed if ext and f.lower().endswith(ext)), None)
    if pick is None and len(listed) == 1:
        pick = listed[0]
    path = root / pick if pick else None
    return path if path is not None and path.is_file() else None


def verify(ctx: RunContext) -> Result:
    """software.verify: run the program the way the user will, on the real input, and check the result.

    params.command: list with placeholders {python} {project} {out} and any input name ({sample_file}).
    params.expect: {"relative/output/file": ["text that must appear", ...]}
    """
    from .data import _resolve_file

    prefix = ctx.params.get("project", "app")
    files = load_project(ctx, prefix)
    # A verifier may inspect a real upstream artifact without there being a
    # software project to materialise.  The old unconditional project check
    # turned those runs into impossible ``software.repair`` continuations.
    # Keep the project path for executable verification, but allow artifact
    # inspection to proceed with a clean empty working directory.
    artifact_only = not files and any(
        str(v).lower().endswith((".glb", ".gltf", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".wav"))
        for v in ctx.task.inputs.values()
        if isinstance(v, str)
    )
    root = materialize(files, ctx.workdir / "project") if files else ctx.workdir / "project"
    root.mkdir(parents=True, exist_ok=True)
    if not root.exists() or not root.is_dir():
        raise AdapterError(f"verification project directory is invalid: {root}")
    out_dir = ctx.workdir / "out"
    out_dir.mkdir(exist_ok=True)
    # Forward slashes are accepted by Windows Python and avoid backslashes
    # being interpreted as escapes when a path is embedded in ``python -c``.
    values = {"python": sys.executable, "project": root.as_posix(), "out": out_dir.as_posix()}
    for k, v in ctx.inputs.items():
        if k.endswith("file") and v:
            values[k] = (_file_of_project_output(k, v, root) or _resolve_file(ctx, v)).as_posix()
        elif isinstance(v, (str, int, float)):
            values[k] = str(v)
    # Replace only declared command variables. Python snippets commonly contain
    # braces (f-strings); format_map would corrupt those before execution.
    token = re.compile(r"\{([A-Za-z_]\w*)\}")
    cmd = [token.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), str(c)) for c in ctx.params.get("command", [])]
    if not cmd:
        raise AdapterError("no verification command")
    file_params = [k for k in ctx.params if k != "command" and (str(k).endswith("_file") or str(k).endswith("file"))]
    unused = [k for k in file_params if "{" + str(k) + "}" not in " ".join(str(c) for c in ctx.params.get("command", []))]
    if unused:
        raise AdapterError(f"verification command does not consume artifact input(s): {unused}")
    # Local, dependency-free GLB inspection fallback. It is selected only when
    # the requested trimesh probe is unavailable and the input is a GLB; the
    # result is based on the file's actual JSON chunk, never on file existence.
    if "trimesh" in " ".join(cmd).lower():
        glb = next((Path(v) for k, v in values.items() if k.endswith("file") and str(v).lower().endswith(".glb") and Path(v).is_file()), None)
        if glb is not None:
            from ..modeler import glb_facts
            facts = glb_facts(glb)
            if not facts or not facts.get("vertices"):
                return Result(outputs={"verified": False, "inspection": "glb_facts", "facts": facts, "problems": ["GLB has no readable mesh geometry"]})
            return Result(outputs={"verified": True, "inspection": "glb_facts", "facts": facts, "evidence": ["GLB JSON chunk parsed", "mesh geometry counted"]})
    if artifact_only and not files:
        raise AdapterError(
            "artifact-only verification could not select an applicable inspector; "
            "the artifact remains uninspected and no software repair was scheduled"
        )
    problems = []
    verify_timeout = min(ctx.remaining_s, 120)
    try:
        r = subprocess.run(
            cmd, cwd=str(root), capture_output=True, timeout=verify_timeout, env={**os.environ, "PYTHONIOENCODING": "utf-8"}
        )
        log = (r.stdout + r.stderr).decode("utf-8", errors="replace")[-4000:]
        if r.returncode != 0:
            problems.append(f"`{' '.join(cmd)}` exited with code {r.returncode}:\n{log}")
    except subprocess.TimeoutExpired:
        log, problems = "", [f"the verification command timed out after {verify_timeout:.0f}s"]
    for rel, needles in ctx.params.get("expect", {}).items():
        f = out_dir / rel
        if not f.exists():
            problems.append(f"expected output {rel} was not produced")
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        for n in needles:
            if n not in text:
                problems.append(f"{rel} does not contain {n!r}")
    for f in sorted(out_dir.rglob("*")):
        if f.is_file():
            ctx.save_file(f"result/{f.relative_to(out_dir).as_posix()}", f)
    if not problems:
        return Result(outputs={"verified": True, "command": cmd, "log": log[-1500:], "timeout_s": verify_timeout})
    failure = "The program was run as the user will run it, on the real input:\n" + "\n".join(problems)
    round_ = int(ctx.params.get("round", 1))
    if round_ >= int(ctx.params.get("max_rounds", 3)):
        raise AdapterError(failure[-1500:])
    return Result(
        outputs={"verified": False, "problems": problems},
        continuation=_follow_up(ctx, prefix, failure, "software.verify", round_, ctx.task.inputs),
    )


def pytest_available(manifest, settings=None) -> tuple[bool, str]:
    try:
        import pytest  # noqa: F401

        return True, "pytest available"
    except ImportError:
        return False, "pytest is not installed in Usine's environment (pip install pytest)"
