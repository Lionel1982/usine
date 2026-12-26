"""Git view of a project's repository on the dashboard: working state with diffs, branches, recent commits, what a
validation would bring, stashes; and the few actions that unblock a validation (commit or stash chosen files).

Nothing here pushes, rewrites history or discards work: a stash is kept until it is re-applied.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from typing import Any

from .host import run_command

MAX_DIFF = 60000


def git(root: str, *args: str, timeout: float = 60) -> tuple[int, str]:
    # Git for Windows otherwise rejects valid repository paths once the
    # temporary workspace itself makes them exceed MAX_PATH.  Keep this local
    # to the dashboard process; do not mutate the user's global Git config.
    options = ["-c", "core.quotepath=false"]
    if os.name == "nt":
        options += ["-c", "core.longpaths=true"]
    return run_command(["git", *options, *args], root, timeout)


def _ok(root: str, *args: str, timeout: float = 120) -> str:
    code, out = git(root, *args, timeout=timeout)
    if code != 0:
        raise ValueError(f"git {' '.join(args[:3])} a échoué : {out.strip()[-600:]}")
    return out


def _safe_path(p: str) -> str:
    if not p or p.startswith(("/", "\\", "-")) or ".." in p.replace("\\", "/").split("/") or ":" in p:
        raise ValueError(f"chemin refusé : {p!r}")
    return p


STATUS = {"M": "modifié", "A": "ajouté", "D": "supprimé", "R": "renommé", "C": "copié", "U": "en conflit", "?": "nouveau"}


def working_state(root: str) -> list[dict[str, Any]]:
    """files changed and not committed, from `git status -z` (robust to spaces and accents)"""
    out = _ok(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    items = out.split("\0")
    res, i = [], 0
    while i < len(items):
        e = items[i]
        i += 1
        if len(e) < 4:
            continue
        x, y, path = e[0], e[1], e[3:]
        if x in "RC":
            i += 1  # the original name follows a rename
        code = "?" if x == "?" else (x if x not in " ?" else y)
        res.append({"chemin": path, "etat": STATUS.get(code, code), "indexe": x not in " ?"})
    return res


def diff(root: str, path: str) -> dict[str, Any]:
    path = _safe_path(path)
    code, out = git(root, "diff", "HEAD", "--", path)
    out = "".join(x for x in out.splitlines(True) if not x.startswith("warning: "))  # line-ending notices are not the diff
    if code == 0 and out.strip():
        return {"chemin": path, "diff": out[:MAX_DIFF], "coupe": len(out) > MAX_DIFF}
    tracked = git(root, "ls-files", "--error-unmatch", "--", path)[0] == 0
    if not tracked:
        try:
            with open(f"{root}/{path}", encoding="utf-8", errors="replace") as fh:
                txt = fh.read(MAX_DIFF + 1)
            return {"chemin": path, "diff": "(nouveau fichier)\n" + txt[:MAX_DIFF], "coupe": len(txt) > MAX_DIFF}
        except OSError as e:
            return {"chemin": path, "diff": f"(illisible : {e})", "coupe": False}
    return {"chemin": path, "diff": out or "(aucune différence)", "coupe": False}


def _log(root: str, rev: str, n: int = 20, no_merges: bool = False) -> list[dict[str, str]]:
    args = ["log", rev, "-n", str(n), "--format=%h%x09%ad%x09%an%x09%s", "--date=format:%d/%m %H:%M"]
    if no_merges:
        args.insert(2, "--no-merges")
    code, out = git(root, *args)
    if code != 0:
        return []
    res = []
    for line in out.splitlines():
        p = line.split("\t", 3)
        if len(p) == 4:
            res.append({"sha": p[0], "quand": p[1], "auteur": p[2], "message": p[3]})
    return res


def _count(root: str, a: str, b: str) -> tuple[int, int] | None:
    code, out = git(root, "rev-list", "--left-right", "--count", f"{a}...{b}")
    m = re.match(r"\s*(\d+)\s+(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if code == 0 and m else None


def overview(root: str, conf: dict) -> dict[str, Any]:
    prefix = conf.get("branche_prefixe", "usine/")
    main = conf.get("branche_principale", "main")
    integ = prefix + "integration"
    head = _ok(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    code, refs = git(
        root,
        "for-each-ref",
        "--sort=-committerdate",
        "--format=%(refname:short)%09%(committerdate:format:%d/%m %H:%M)%09%(subject)",
        "refs/heads",
    )
    branches = []
    for line in refs.splitlines() if code == 0 else []:
        p = line.split("\t", 2)
        if len(p) == 3:
            branches.append({"nom": p[0], "quand": p[1], "dernier": p[2]})
    key = []
    for b in (main, integ, prefix + "dernier-vert"):
        if any(x["nom"] == b for x in branches):
            c = _count(root, main, b) if b != main else (0, 0)
            key.append({"nom": b, "en_retard": c[0] if c else None, "en_avance": c[1] if c else None})
    code, st = git(root, "stash", "list", "--format=%gd%x09%ct%x09%gs")
    stashes = []
    for line in st.splitlines() if code == 0 else []:
        p = line.split("\t", 2)
        if len(p) == 3 and p[1].isdigit():
            stashes.append({"ref": p[0], "quand": time.strftime("%d/%m %H:%M", time.localtime(int(p[1]))), "message": p[2]})
    brings = _log(root, f"{main}..{integ}", 60, no_merges=True) if any(x["nom"] == integ for x in branches) else []
    code, files = git(root, "diff", "--name-only", f"{main}...{integ}")
    incoming = set(files.splitlines()) if code == 0 else set()
    work = working_state(root)
    for w in work:
        w["touche_validation"] = w["chemin"] in incoming
    return {
        "racine": root,
        "branche": head,
        "principale": main,
        "integration": integ,
        "travail": work,
        "branches_cles": key,
        "branches": branches[:80],
        "commits_main": _log(root, main, 25),
        "apporte_validation": brings,
        "fichiers_validation": len(incoming),
        "stashes": stashes,
        "apercu_fusion": merge_preview(root, conf) if brings else None,
    }


def merge_preview(root: str, conf: dict) -> dict[str, Any]:
    """what merging the integration branch into main would do, computed without touching anything (git merge-tree)"""
    main = conf.get("branche_principale", "main")
    integ = conf.get("branche_prefixe", "usine/") + "integration"
    code, out = git(root, "merge-tree", "--write-tree", "--name-only", main, integ, timeout=120)
    if code not in (0, 1):
        return {"ok": None, "conflits": [], "erreur": out.strip()[-300:]}
    lines = out.splitlines()
    tree = lines[0].strip() if lines else ""
    files = []
    for x in lines[1:]:
        if not x.strip():
            break
        files.append(x.strip())
    conflicts = []
    for f in files[:10]:
        c2, txt = git(root, "cat-file", "-p", f"{tree}:{f}")
        hunks, cur, inside = [], [], False
        rows = txt.splitlines() if c2 == 0 else []
        for i, r in enumerate(rows):
            if r.startswith("<<<<<<< "):
                inside, cur = True, rows[max(0, i - 2) : i]
            if inside:
                cur.append(r)
            if inside and r.startswith(">>>>>>> "):
                inside = False
                hunks.append("\n".join(cur + rows[i + 1 : i + 3]))
        conflicts.append({"fichier": f, "extraits": hunks[:5]})
    return {"ok": code == 0, "conflits": conflicts, "principale": main, "integration": integ}


def blocking(root: str, conf: dict) -> list[str]:
    """uncommitted files that the validation would bring too (git refuses the merge while they are dirty)"""
    main = conf.get("branche_principale", "main")
    integ = conf.get("branche_prefixe", "usine/") + "integration"
    code, files = git(root, "diff", "--name-only", f"{main}...{integ}")
    incoming = set(files.splitlines()) if code == 0 else set()
    return [w["chemin"] for w in working_state(root) if w["chemin"] in incoming]


def _with_paths(root: str, args: list[str], paths: list[str], timeout: float = 300) -> str:
    """runs git with the paths in a file (--pathspec-from-file): hundreds of paths overflow the Windows command line
    (32 767 characters, WinError 206)"""
    fd, tmp = tempfile.mkstemp(prefix="usine-paths-", suffix=".txt")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"\0".join(p.encode("utf-8") for p in paths))
        return _ok(root, *args, f"--pathspec-from-file={tmp}", "--pathspec-file-nul", timeout=timeout)
    finally:
        os.unlink(tmp)


def commit(root: str, paths: list[str], message: str) -> dict[str, Any]:
    """commits exactly these files (and nothing else already staged)"""
    paths = [_safe_path(p) for p in paths]
    message = (message or "").strip()
    if not paths:
        raise ValueError("aucun fichier choisi")
    if not message:  # an empty field must not block: a plain default message
        message = f"Travail de the owner du {time.strftime('%d/%m %H:%M')} ({len(paths)} fichier(s), commit depuis le tableau de bord)"
    dirty = {w["chemin"] for w in working_state(root)}
    todo = [p for p in paths if p in dirty]
    if not todo:  # already committed (a second click, or a page shown before the commit): nothing to do, not an error
        return {"commit": None, "deja": True, "message": "Rien à commiter : ces fichiers sont déjà commités."}
    _with_paths(root, ["add"], todo)
    _with_paths(root, ["commit", "-m", message], todo)
    c = _log(root, "HEAD", 1)[0]
    return {"commit": c, "message": f"Commit {c['sha']} : {len(todo)} fichier(s)."}


def stash(root: str, paths: list[str], message: str) -> dict[str, Any]:
    """puts these files aside (git stash, kept until re-applied from the Git view)"""
    paths = [_safe_path(p) for p in paths]
    if not paths:
        raise ValueError("aucun fichier choisi")
    dirty = {w["chemin"] for w in working_state(root)}
    todo = [p for p in paths if p in dirty]
    if not todo:
        return {"stash": None, "deja": True, "message": "Rien à mettre de côté : ces fichiers n'ont plus de modification."}
    _with_paths(root, ["stash", "push", "--include-untracked", "-m", (message or "mis de côté depuis le tableau de bord").strip()], todo)
    return {"stash": "stash@{0}", "message": f"{len(todo)} fichier(s) mis de côté (vue Git, « Mis de côté »)."}


def unstash(root: str, ref: str) -> dict[str, Any]:
    """re-applies a stash; on conflict git keeps the stash and marks the files, nothing is lost"""
    if not re.fullmatch(r"stash@\{\d+\}", ref or ""):
        raise ValueError("référence de stash invalide")
    code, out = git(root, "stash", "pop", ref)
    if code != 0:
        raise ValueError(
            "réapplication partielle : git a gardé l'élément mis de côté et marqué les fichiers en conflit. "
            "Ouvre-les pour choisir la bonne version. Détail : " + out.strip()[-500:]
        )
    return {"ok": True}
