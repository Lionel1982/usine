"""Changing a big project by small blocks.

16/12 (pirate cards): the game is 190 000 characters, its engine alone 83 000. Asked to « return each changed file in
full », the local model gave back 6 000 characters of the engine, which was refused, and the listing it had read was cut
in the middle. Here the model first picks the blocks it needs from an index made by code, then answers with exact
replacements (find / replace) and new files only."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

BIG_FILE = 14000  # a file longer than this is never asked back in full
SMALL_PROJECT = 40000  # below this, the whole project is shown and returned in full, as before
SHOWN_MAX = 28000  # characters of code put in the prompt
INDEX_MAX = 9000

_DECL = re.compile(
    r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\*?\s+|class\s+|const\s+|let\s+|var\s+|def\s+)([A-Za-z_$][\w$]*)", re.M
)

PICK_SCHEMA = {
    "type": "object",
    "required": ["read"],
    "properties": {
        "read": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["path"],
                "properties": {"path": {"type": "string"}, "names": {"type": "array", "items": {"type": "string"}}},
            },
        }
    },
}

EDITS_SCHEMA = {
    "type": "object",
    "required": ["summary", "edits"],
    "properties": {
        "summary": {"type": "string"},
        "done": {"type": "boolean"},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["path", "find", "replace"],
                "properties": {"path": {"type": "string"}, "find": {"type": "string"}, "replace": {"type": "string"}},
            },
        },
        "files": {
            "type": "array",
            "items": {"type": "object", "required": ["path", "content"], "properties": {"path": {"type": "string"}, "content": {"type": "string"}}},
        },
    },
}

RULES = """Answer with small changes, never with a whole existing file.
- "edits": each one has "path", "find" (lines copied EXACTLY from the code shown, long enough to appear only once in that file)
  and "replace" (what takes their place). To add code, put in "find" the line after which or before which it goes, and repeat
  that line in "replace".
- "files": only files that do not exist yet (for example a new test), complete.
- Never remove or weaken an existing assertion.
- Work in small steps: at most 4 edits in one answer, each short. If the change is not finished, set "done": false; you will
  be called again with the updated code to go on."""


def is_big(files: dict[str, str]) -> bool:
    return sum(len(c) for c in files.values()) > SMALL_PROJECT or any(len(c) > BIG_FILE for c in files.values())


def blocks(text: str) -> list[tuple[str, int, int]]:
    """Top-level declarations: (name, start, end) in characters; a block runs until the next declaration."""
    found = [(m.group(1), m.start()) for m in _DECL.finditer(text)]
    return [(n, s, found[k + 1][1] if k + 1 < len(found) else len(text)) for k, (n, s) in enumerate(found)]


def index(files: dict[str, str]) -> str:
    """One line per file, the code of the program before its tests."""
    paths = sorted(files, key=lambda p: ("test" in p, p))
    lines, size = [], 0
    for p in paths:
        names = ", ".join(n for n, _, _ in blocks(files[p])) if "test" not in p else ""
        line = f"{p} ({len(files[p])} chars)" + (f": {names}" if names else "")
        line = line[:1500]
        size += len(line) + 1
        if size > INDEX_MAX:
            break
        lines.append(line)
    return "\n".join(lines)


def excerpt(files: dict[str, str], wanted: list[dict[str, Any]]) -> str:
    """The files or blocks asked for, within SHOWN_MAX characters, copied verbatim so that « find » can match."""
    parts, size = [], 0
    for w in wanted:
        path = _path(files, w.get("path"))
        text = files.get(path)
        if text is None:
            continue
        names = set(w.get("names") or [])
        chosen = [(n, text[s:e]) for n, s, e in blocks(text) if n in names]
        if not chosen:
            if len(text) <= BIG_FILE:
                chosen = [("whole file", text)]
            else:
                chosen = [("beginning", text[:3000])]
        for name, code in chosen:
            piece = f"=== {path} :: {name} ===\n{code}"
            if size + len(piece) > SHOWN_MAX:
                piece = piece[: max(0, SHOWN_MAX - size)]
            if piece:
                parts.append(piece)
                size += len(piece)
            if size >= SHOWN_MAX:
                return "\n\n".join(parts)
    return "\n\n".join(parts)


def _path(files: dict[str, str], raw: Any) -> str:
    """The project's name for what the model wrote: « /src/a.js », « ./src/a.js » and « game/src/a.js » are src/a.js."""
    path = str(raw or "").replace("\\", "/").strip()
    while path.startswith(("/", "./")):
        path = path[1:] if path.startswith("/") else path[2:]
    if path not in files and "/" in path and path.split("/", 1)[1] in files:
        path = path.split("/", 1)[1]
    return path


def apply(files: dict[str, str], answer: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """The changed files (full new content) and the problems that make the answer unusable."""
    changed: dict[str, str] = {}
    problems: list[str] = []
    for k, e in enumerate(answer.get("edits") or [], 1):
        path = _path(files, e.get("path"))
        if path not in files:
            problems.append(f"edit {k}: {path} does not exist (new files go in \"files\")")
            continue
        text = changed.get(path, files[path])
        crlf = "\r\n" in text
        body = text.replace("\r\n", "\n")
        find, repl = str(e.get("find", "")).replace("\r\n", "\n"), str(e.get("replace", "")).replace("\r\n", "\n")
        n = body.count(find) if find.strip() else 0
        if n == 0 and find.strip():  # same lines with other spacing: the text of the file is used
            found = _same_lines(body, find)
            if found:
                find, n = found, 1
        if n != 1:
            why = "is empty" if not find.strip() else "is not in the file, copy it exactly" if n == 0 else f"appears {n} times, take more lines"
            problems.append(f"edit {k} on {path}: \"find\" {why}: {find.strip()[:120]!r}{_where_is_it(files, path, find) if n == 0 else ''}")
            continue
        body = body.replace(find, repl, 1)
        changed[path] = body.replace("\n", "\r\n") if crlf else body
    for f in answer.get("files") or []:
        path = _path(files, f.get("path"))
        if path in files:  # rewritten whole, a model drops what it does not repeat (16/12: a third of cards.js)
            problems.append(f"{path} already exists: change it with \"edits\", do not return it whole")
        elif path:
            changed[path] = str(f.get("content", ""))
    if not changed and not problems:
        problems.append("nothing to change: give at least one edit or one new file")
    return changed, problems


def join_lines_in_strings(source: str) -> str:
    """A line break left inside a one-line Python string, written back as \\n. A model writing code inside JSON often
    escapes it once instead of twice (16/12, data program: three answers lost on the same SVG string)."""
    out, i, quote = [], 0, ""
    n = len(source)
    while i < n:
        c = source[i]
        if quote:
            if c == "\\" and i + 1 < n:
                out.append(source[i : i + 2])
                i += 2
            elif source.startswith(quote, i):
                out.append(quote)
                i += len(quote)
                quote = ""
            else:
                out.append("\\n" if c == "\n" and len(quote) == 1 else "" if c == "\r" and len(quote) == 1 else c)
                i += 1
        elif c == "#":
            end = source.find("\n", i)
            end = n if end < 0 else end
            out.append(source[i:end])
            i = end
        elif c in "'\"":
            quote = c * 3 if source.startswith(c * 3, i) else c
            out.append(quote)
            i += len(quote)
        else:
            out.append(c)
            i += 1
    return "".join(out)


def repaired_python(source: str) -> str:
    """The source, with the line breaks of its strings put back when that is what keeps it from compiling."""
    try:
        compile(source, "x.py", "exec")
        return source
    except SyntaxError:
        fixed = join_lines_in_strings(source)
    try:
        compile(fixed, "x.py", "exec")
    except SyntaxError:
        return source
    return fixed


def _same_lines(body: str, find: str) -> str | None:
    """The text of the file whose lines are those of `find` apart from spaces and tabs, when there is exactly one."""
    want = [ln.strip() for ln in find.strip("\n").split("\n")]
    if not any(want):
        return None
    lines = body.split("\n")
    spots = [i for i in range(len(lines) - len(want) + 1) if all(lines[i + j].strip() == w for j, w in enumerate(want))]
    return "\n".join(lines[spots[0] : spots[0] + len(want)]) if len(spots) == 1 else None


def _where_is_it(files: dict[str, str], path: str, find: str) -> str:
    """What the model needs to correct itself: the file that really holds its first line, or the nearest line of this one.
    (16/12, pirate cards: it cut « souffle: ritual(... » out of src/config/defaults.js, where it never was.)"""
    import difflib

    first = next((ln.strip() for ln in find.split("\n") if len(ln.strip()) > 12), "")
    if not first:
        return ""
    elsewhere = [p for p, text in files.items() if p != path and first in text]
    if elsewhere:
        return f" — but that line is in {', '.join(elsewhere[:3])}: put the edit on that file"
    near = difflib.get_close_matches(first, [ln.strip() for ln in files[path].split("\n") if ln.strip()], n=1, cutoff=0.6)
    return f" — the nearest line of {path} is: {near[0][:160]!r}" if near else f" — nothing like it in {path}, read it again"


def syntax_problems(changed: dict[str, str]) -> list[str]:
    """JavaScript and Python files that no longer parse."""
    out = []
    node = shutil.which("node")
    for path, content in changed.items():
        suffix = PurePosixPath(path).suffix
        if suffix == ".py":
            content = changed[path] = repaired_python(content)
            try:
                compile(content, path, "exec")
            except SyntaxError as e:
                out.append(f"{path} line {e.lineno}: {e.msg}")
        elif node and suffix in (".js", ".mjs", ".cjs"):
            with tempfile.TemporaryDirectory() as d:
                module = suffix == ".mjs" or re.search(r"^(import|export)\b", content, re.M)
                f = Path(d) / ("x.mjs" if module else "x.cjs")
                f.write_text(content, encoding="utf-8")
                r = subprocess.run([node, "--check", str(f)], capture_output=True, timeout=60)
                if r.returncode:
                    msg = r.stderr.decode("utf-8", "replace")
                    out.append(f"{path} no longer parses: " + " ".join(msg.split())[:300])
    return out


_JS_QUOTED_VALUE = re.compile(r"(?::|(?<![=!<>])=(?!=|>))\s*'")


def repair_js_quotes(source: str) -> tuple[str, int]:
    """Convert single-quoted JS values containing unescaped apostrophes to template literals.

    Small local models frequently write French prose such as `msg = 'l'équipe ...';`.
    JavaScript then stops parsing, and asking the same model again often reproduces the
    same quote. This conservative, line-local repair only touches values of the form
    ``key: '...'`` or ``target = '...'`` whose trailing token is , ; or a comment.
    It never changes already-valid escapes, and the caller must re-run ``syntax_problems``
    before keeping the result. Returns (source, number of changed lines).
    """
    out, changed = [], 0
    for line in source.splitlines(keepends=True):
        newline = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
        core = line[: -len(newline)] if newline else line
        if not core.lstrip().startswith("//"):
            match = _JS_QUOTED_VALUE.search(core)
            if match:
                opening = match.end() - 1
                closing = core.rfind("'")
                if closing > opening:
                    body, suffix = core[opening + 1 : closing], core[closing + 1 :]
                    if (
                        re.search(r"(?<!\\)'", body)
                        and "`" not in body
                        and "${" not in body
                        and re.fullmatch(r"\s*[,;]?\s*(?://.*)?", suffix)
                    ):
                        escaped = body.replace("`", "\\`").replace("${", "\\${")
                        core = core[:opening] + "`" + escaped + "`" + suffix
                        changed += 1
        out.append(core + newline)
    return "".join(out), changed
