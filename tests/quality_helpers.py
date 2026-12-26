"""Shared helpers for the translated old-factory tests (lots 1-4, P0-P3)."""

import os
import subprocess


def sh(cmd, cwd, timeout=600, env=None):
    r = subprocess.run(
        cmd, cwd=cwd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env
    )
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def git_repo(d):
    for c in ("git init -q -b main", "git config user.email t@t", "git config user.name t", "git config core.autocrlf false"):
        sh(c, d)


def write(d, rel, text):
    p = os.path.join(d, rel)
    os.makedirs(os.path.dirname(p) or d, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p
