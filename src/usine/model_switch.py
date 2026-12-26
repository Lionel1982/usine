"""Switching the model of a role from the Models page, and launching a bench from it.

The model of a role lives in usine.toml, and NOT in one place (13/12: the page used to write [models] and the developer list, and
neither changed what the ticket loop calls, because the loop reads other keys):
- [models] <role> = "..."                  read by the platform (planner, coder, writer);
- [projects.settings.repo]: what the ticket loop of a repository reads, per role:
    coder      sequence_dev  [[model, attempts], ...]   (read BEFORE the developer list; the first attempts use the first model)
    planner, writer, architect   one key each (see backlog_map.LEGACY_ROLE_KEYS)
  The loop re-reads these between two tickets, so no restart.

Writing rules, because this file is the factory's heart and the owner edits it by hand too:
- never rewrite the file: change the one line concerned, keep everything else byte for byte (comments, order, line endings);
- keep a timestamped copy before the first change of a session, and re-read the result: if it no longer parses, restore the copy;
- refuse a model that is not known (not installed in Ollama and not in the bench list) unless the owner says so.
"""

from __future__ import annotations

import re
import shutil
import time
import tomllib
from pathlib import Path
from typing import Any

from .backlog_map import LEGACY_DEV_MODELS_KEY as DEV_KEY
from .backlog_map import LEGACY_LOOP_DEFAULTS as LOOP_DEFAULTS
from .backlog_map import LEGACY_ROLE_KEYS as LOOP_KEYS
from .backlog_map import LEGACY_SEQUENCE_KEY as SEQ_KEY

SWITCHABLE = ("planner", "coder", "writer", "architect", "reviewer", "decomposer", "ui_tester", "judge")  # roles the page can switch
PLATFORM_ROLES = ("planner", "coder", "writer", "decomposer")  # the [models] keys the platform itself reads (decomposer: platform only)
DEV_ROLE = "coder"  # the role that is also the developer of the repository ticket loops
DEFAULT_SEQUENCE = [["gpt-oss:20b", 4], ["qwen3-coder:30b", 2]]  # the loop's own default, used when the project has none (factory.py)
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,200}$")  # ollama names, hf.co/... paths


class SwitchError(ValueError):
    """A refused switch, with the reason shown on the page."""


def valid_name(model: str) -> bool:
    return bool(MODEL_RE.match(model or ""))


def _read(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    return text, "\r\n" if "\r\n" in text else "\n"


def current(path: Path) -> dict[str, Any]:
    """What the file says now: {"models": {role: model}, "developer_models": {project: [models]}}."""
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    dev, seq, keys = {}, {}, {}
    for p in data.get("projects", []):
        repo = (p.get("settings") or {}).get("repo")
        if repo is not None:
            dev[p["id"]] = list(repo.get(DEV_KEY, []))
            seq[p["id"]] = repo.get(SEQ_KEY)
            keys[p["id"]] = {k: repo.get(k) for k in LOOP_KEYS.values()}
    return {"models": dict(data.get("models", {})), "developer_models": dev, "sequences": seq, "loop_keys": keys}


def _set_models_line(text: str, nl: str, role: str, model: str) -> str:
    """Replace `role = "..."` inside [models], or add it at the end of that section."""
    m = re.search(r"^\[models\][^\n]*\n", text, re.M)
    if not m:
        return text.rstrip("\n") + f"{nl}{nl}[models]{nl}{role} = \"{model}\"{nl}"
    start = m.end()
    nxt = re.search(r"^\[", text[start:], re.M)
    end = start + nxt.start() if nxt else len(text)
    block = text[start:end]
    line = re.compile(rf"^({re.escape(role)}\s*=\s*)\"[^\"\n]*\"", re.M)
    if line.search(block):
        block = line.sub(lambda mm: f'{mm.group(1)}"{model}"', block, count=1)
    else:
        stripped = block.rstrip("\n")
        block = stripped + f"{nl}{role} = \"{model}\"{nl}" + ("\n" * (len(block) - len(stripped) - 1) if len(block) > len(stripped) + 1 else "")
    return text[:start] + block + text[end:]


def _project_span(lines: list[str], project: str) -> tuple[int, int]:
    """First and last+1 line of the [[projects]] block whose id is `project`. Plain line scan: no pattern that can backtrack."""
    starts = [k for k, ln in enumerate(lines) if ln.strip().startswith("[[projects]]")]
    for n, a in enumerate(starts):
        b = starts[n + 1] if n + 1 < len(starts) else len(lines)
        for ln in lines[a:b]:
            m = re.match(r"\s*id\s*=\s*\"([^\"]*)\"", ln)
            if m:
                if m.group(1) == project:
                    return a, b
                break
    raise SwitchError(f"project {project!r} not found in usine.toml")


def _set_dev_line(text: str, nl: str, project: str, models: list[str]) -> str:
    """Set the developer models in [projects.settings.repo] of `project`, adding the key when the section has none."""
    lines = text.splitlines(keepends=True)
    a, b = _project_span(lines, project)
    arr = "[" + ", ".join(f'"{m}"' for m in models) + "]"
    for k in range(a, b):
        m = re.match(rf"({DEV_KEY}\s*=\s*)\[[^\]\n]*\]", lines[k])
        if m:
            lines[k] = m.group(1) + arr + lines[k][m.end():]
            return "".join(lines)
    for k in range(a, b):
        if lines[k].strip().startswith("[projects.settings.repo]"):
            lines.insert(k + 1, f"{DEV_KEY} = {arr}{nl}")
            return "".join(lines)
    raise SwitchError(f"project {project!r} has no [projects.settings.repo] section: it has no ticket loop to switch")


def next_sequence(old: list | None, model: str) -> list[list]:
    """The developer sequence once `model` is chosen. The TOTAL number of attempts never changes (a switch must not give the loop
    a bigger or smaller budget), and the model that comes next after the first slot is kept as the fallback, so the bascule
    to another model after a few failures is not lost. Pure.
    - the chosen model takes the first slot and its attempts;
    - the fallback is the first OTHER model of the old sequence, with the attempts the rest of the sequence had;
    - a sequence of one slot (everything on one model) falls back to the loop's default fallback with the default 2 attempts,
      taken from that slot's budget, so the total stays the same."""
    seq = [[str(x[0]), int(x[1])] for x in (old or []) if isinstance(x, (list, tuple)) and len(x) == 2 and isinstance(x[1], (int, float))]
    if not seq:
        seq = [[a, int(b)] for a, b in DEFAULT_SEQUENCE]
    total = sum(n for _, n in seq)
    others = [x for x in seq if x[0] != model]
    if len(seq) == 1 or not others:
        fallback = next((a for a, _ in DEFAULT_SEQUENCE if a != model), DEFAULT_SEQUENCE[-1][0])
        back = min(DEFAULT_SEQUENCE[-1][1], max(total - 1, 0))
        return [[model, total - back], [fallback, back]] if back else [[model, total]]
    # keep the old split: the first slot's attempts go to the chosen model, the others keep theirs, minus the chosen one if it was among them
    head = seq[0][1]
    tail = [x for x in seq[1:] if x[0] != model]
    lost = sum(n for a, n in seq[1:] if a == model)  # attempts of the slot that was the chosen model: they go back to the head
    return [[model, head + lost], *tail]


def _toml_seq(seq: list[list]) -> str:
    return "[" + ", ".join(f'["{m}", {n}]' for m, n in seq) + "]"


def _set_repo_line(text: str, nl: str, project: str, key: str, value: str) -> str:
    """Set `key = value` in [projects.settings.repo] of `project` (the line is replaced when it exists, added otherwise)."""
    lines = text.splitlines(keepends=True)
    a, b = _project_span(lines, project)
    for k in range(a, b):
        m = re.match(rf"({re.escape(key)}\s*=\s*)\S.*?(\s*(?:#.*)?{re.escape(nl)}?)$", lines[k].rstrip("\r\n") + nl) if lines[k].lstrip().startswith(key) else None
        if m:
            tail = re.search(r"(\s+#.*)?$", lines[k].rstrip("\r\n"))
            comment = tail.group(1) if tail and tail.group(1) else ""
            lines[k] = f"{m.group(1)}{value}{comment}{nl}"
            return "".join(lines)
    for k in range(a, b):
        if lines[k].strip().startswith("[projects.settings.repo]"):
            lines.insert(k + 1, f"{key} = {value}{nl}")
            return "".join(lines)
    raise SwitchError(f"project {project!r} has no [projects.settings.repo] section: it has no ticket loop to switch")


def apply_switch(path: Path, role: str, model: str, known: set[str] | None = None, projects: list[str] | None = None) -> dict[str, Any]:
    """Make `model` the model of `role`. Returns what changed. The file is left untouched on any refusal or failure."""
    if role not in SWITCHABLE:
        raise SwitchError(f"role {role!r} cannot be switched from here (switchable: {', '.join(SWITCHABLE)})")
    if not valid_name(model):
        raise SwitchError(f"{model!r} is not a valid model name")
    if known is not None and model not in known:
        raise SwitchError(f"{model!r} is neither installed in Ollama nor in the bench list: install or add it first")
    before_text, nl = _read(path)
    before = current(path)
    text = before_text
    targets = projects if projects is not None else list(before["developer_models"])
    if role in PLATFORM_ROLES:
        text = _set_models_line(text, nl, role, model)
        changed = {"models." + role: (before["models"].get(role), model)}
    else:
        changed = {}
    if role == DEV_ROLE:
        for pid in targets:
            old = before["developer_models"].get(pid, [])
            new = [model] + [m for m in old if m != model]  # chosen model first, the previous order kept as fallbacks
            if new != old:
                text = _set_dev_line(text, nl, pid, new)
                changed[f"{pid}.developer_models"] = (old, new)
            old_seq = before["sequences"].get(pid)
            new_seq = next_sequence(old_seq, model)  # chosen model first, the rest of the sequence kept as fallback
            if old_seq != new_seq:
                text = _set_repo_line(text, nl, pid, SEQ_KEY, _toml_seq(new_seq))
                changed[f"{pid}.{SEQ_KEY}"] = (old_seq, new_seq)
    elif role in LOOP_KEYS:
        key = LOOP_KEYS[role]
        for pid in targets:
            old = before["loop_keys"].get(pid, {}).get(key)
            if old != model:
                text = _set_repo_line(text, nl, pid, key, f'"{model}"')
                changed[f"{pid}.{key}"] = (old, model)
    if text == before_text:
        return {"changed": {}, "backup": None}
    try:
        from . import config_revisions

        config_revisions.record(path, reason=f"before switching {role} to {model}", by="model-switch")
    except Exception:
        pass
    backup = path.with_name(path.name + ".bak_" + time.strftime("%Y%m%d_%H%M%S"))
    shutil.copy2(path, backup)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    try:
        after = tomllib.loads(tmp.read_text(encoding="utf-8"))
        if role in PLATFORM_ROLES and after.get("models", {}).get(role) != model:
            raise SwitchError("the written file does not say what was asked: nothing replaced")
        for pid in targets:
            repo = next(((p.get("settings") or {}).get("repo") or {} for p in after.get("projects", []) if p.get("id") == pid), {})
            want = next_sequence(before["sequences"].get(pid), model) if role == DEV_ROLE else model
            got = repo.get(SEQ_KEY) if role == DEV_ROLE else repo.get(LOOP_KEYS.get(role, ""))
            if (role == DEV_ROLE or role in LOOP_KEYS) and got != want:
                raise SwitchError(f"the written file does not say what was asked for {pid}: nothing replaced")
        tmp.replace(path)
    except (tomllib.TOMLDecodeError, SwitchError) as e:
        tmp.unlink(missing_ok=True)
        raise SwitchError(f"the new usine.toml would not be valid ({e}): nothing changed") from e
    try:
        from . import config_revisions

        config_revisions.record(path, reason=f"switching {role} to {model}", by="model-switch")
    except Exception:
        pass
    return {"changed": changed, "backup": str(backup)}


def effective(path: Path, defaults: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """For each project that has a ticket loop and each role: what the LOOP will call, the key it reads and where the value
    comes from ("project" = set in usine.toml, "default" = the loop's own default). `[models]` is never consulted: the loop
    does not read it. This is the truth the Models page must show next to the selector. Pure."""
    defaults = {LOOP_KEYS[r]: v for r, v in LOOP_DEFAULTS.items()} | (defaults or {})
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    out: dict[str, dict[str, Any]] = {}
    for p in data.get("projects", []):
        repo = (p.get("settings") or {}).get("repo")
        if repo is None:
            continue
        roles: dict[str, Any] = {}
        seq = repo.get(SEQ_KEY)
        if seq:
            roles["coder"] = {"model": seq[0][0], "key": SEQ_KEY, "source": "project", "detail": seq}
        else:
            roles["coder"] = {"model": DEFAULT_SEQUENCE[0][0], "key": SEQ_KEY, "source": "default", "detail": DEFAULT_SEQUENCE}
        for role, key in LOOP_KEYS.items():
            val = repo.get(key)
            roles[role] = {"model": val or defaults.get(key), "key": key, "source": "project" if val else "default"}
        out[p["id"]] = roles
    return out
