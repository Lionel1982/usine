"""Git side of the repository factory (port of usine.py: noter_reference, base_depart, test_sur_branche, copie,
integration, hors_perimetre, etat_principal, proteger_principal, menage).

The project's main branch receives nothing without a human; <prefix>integration = main + everything that passed
tests and review; <prefix>dernier-vert = last integration commit measured all green. Each ticket works in its own
worktree on <prefix><id>.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import time

from ..quality import checks as FB
from .factory import Factory, sha_of


def link_node_modules(f: Factory, d: str) -> None:
    src = os.path.join(f.root, "node_modules")
    nm = os.path.join(d, "node_modules")
    if not f.conf.get("lier_node_modules", True) or os.path.exists(nm) or not os.path.isdir(src):
        return
    if os.name == "nt":
        code, _ = f.sh(f'cmd /c mklink /J "{nm}" "{src}"', f.root)
        if code == 0:
            return
        # Junction creation can be denied by a restricted Windows account or
        # a sandbox.  A directory symlink is equivalent for Node resolution
        # and avoids turning an otherwise valid ticket into an environment
        # failure.  If that is denied too, leave the copy untouched: callers
        # will classify the missing package as an environment issue.
        try:
            os.symlink(src, nm, target_is_directory=True)
        except OSError:
            pass
    else:
        try:
            os.symlink(src, nm, target_is_directory=True)
        except OSError:
            pass


def integration(f: Factory) -> str | None:
    """Working copy of the integration branch (created from main, brought up to date with main); None on conflict with main."""
    main = f.conf["branche_principale"]
    if f.sh(f"git rev-parse --verify -q {f.INTEG}", f.root)[0] != 0:
        f.sh(f"git branch {f.INTEG} {main}", f.root)
    if not os.path.isdir(f.DINT):
        f.sh(f'git worktree add "{f.DINT}" {f.INTEG}', f.root)
    link_node_modules(f, f.DINT)
    c, o = f.sh(f"git merge -q --no-edit {main}", f.DINT)
    if c != 0:
        f.sh("git merge --abort", f.DINT)
        f.j(etape="integration_conflit_main", detail=o[-800:])
        f.discord(f"⚠️ {f.INTEG} en conflit avec {main} : Opus doit fusionner à la main")
        return None
    return f.DINT


def noter_reference(f: Factory, ref: list, di: str) -> None:
    """11/12 ("last known good"): after each full-suite measure on the integration. All green: the last-green marker moves
    to this commit. One red: the integration is noted red, with the suspect commits since the last green."""
    sha = sha_of(f.sh("git rev-parse HEAD", di)[1])
    rouges = [c for c, st, _ in ref if st == "echec"]
    if sha and not rouges:
        f.sh(f"git update-ref refs/heads/{f.VERT} {sha}", di)
    suspects = (
        f.sh(f"git log --oneline --no-merges -15 {f.VERT}..HEAD", di)[1].strip().splitlines()
        if rouges and f.sh(f"git rev-parse --verify -q {f.VERT}", di)[0] == 0
        else []
    )
    try:
        json.dump(
            {"sha": sha, "rouge": bool(rouges), "rouges": rouges[:20], "suspects": suspects, "le": time.strftime("%Y-%m-%d %H:%M:%S")},
            open(f.etat_integ, "w", encoding="utf-8"),
            ensure_ascii=False,
            indent=1,
        )
    except OSError:
        pass
    f.j(etape="reference_integration", vert=not rouges, sha=sha[:10], rouges=len(rouges), suspects=len(suspects))


def base_depart(f: Factory, t: dict) -> str:
    """Starting point of a NEW ticket: the integration, unless its last measure was red; then the last green state, if it
    is close (15 commits at most) and holds the tickets this one depends on. Repair and stabilisation always start from
    the integration (they must see the failure)."""
    if t.get("origine") in ("reparation", "stabilisation"):
        return f.INTEG
    try:
        e = json.load(open(f.etat_integ, encoding="utf-8"))
    except Exception:
        return f.INTEG
    if not e.get("rouge") or f.sh(f"git rev-parse --verify -q {f.VERT}", f.root)[0] != 0:
        return f.INTEG
    n = f.sh(f"git rev-list --count {f.VERT}..{f.INTEG}", f.root)[1].strip()
    if not n.isdigit() or int(n) > 15:
        return f.INTEG
    pre = f.conf["branche_prefixe"]
    for dep in t.get("apres", []) or []:
        if (
            f.sh(f"git rev-parse --verify -q {pre}{dep}", f.root)[0] == 0
            and f.sh(f"git merge-base --is-ancestor {pre}{dep} {f.VERT}", f.root)[0] != 0
        ):
            return f.INTEG
    f.j(etape="depart_dernier_vert", ticket=t.get("id"), retard=int(n))
    return f.VERT


def test_sur_branche(f: Factory, tid: str, tests: list[str], di: str, message: str, apres=None) -> bool:
    """11/12 ("the main branch stays green"): the acceptance test of a ticket not yet delivered is NO LONGER committed on the
    integration, where it would be red and distort the non-regression. It is committed on the ticket's branch, started
    from the integration (without touching the integration's copy); copie() reuses that branch, and the test reaches the
    integration with the code, at delivery. On failure: old behaviour, traced."""
    br = f.conf["branche_prefixe"] + tid
    idx = os.path.join(os.environ.get("TEMP", str(f.home)), f"usine_index_{tid}")
    env = {**os.environ, "GIT_INDEX_FILE": idx}
    try:
        base = sha_of(f.sh(f"git rev-parse {base_depart(f, {'id': tid, 'apres': apres or []})}", di)[1])
        f.sh(f"git read-tree {base}", di, env=env)
        for tc in tests:
            oid = sha_of(f.sh(f'git hash-object -w "{tc}"', di)[1])
            if not oid:
                raise RuntimeError(f"hash-object {tc}")
            f.sh(f'git update-index --add --cacheinfo "100644,{oid},{tc}"', di, env=env)
        tree = sha_of(f.sh("git write-tree", di, env=env)[1])
        commit = sha_of(f.sh(f'git commit-tree {tree} -p {base} -m "{message}"', di, env=env)[1])
        if not (base and tree and commit):
            raise RuntimeError(f"base={base} arbre={tree} commit={commit}")
        c, o = f.sh(f"git branch {br} {commit}", di)
        if c:
            raise RuntimeError(o[-300:])
    except Exception as e:
        f.j(etape="test_sur_branche_echec", ticket=tid, erreur=str(e)[:300])
        for tc in tests:
            f.sh(f'git add -f "{tc}"', di)
        f.sh(f'git commit -q -m "{message}"', di)
        return False
    finally:
        if os.path.exists(idx):
            os.remove(idx)
    for tc in tests:
        try:
            os.remove(os.path.join(di, tc))
        except OSError:
            pass
    f.j(etape="test_sur_branche", ticket=tid, branche=br, tests=tests)
    return True


def copie(f: Factory, t: dict) -> tuple[str, str]:
    d = str(f.work_dir / t["id"])
    br = f.conf["branche_prefixe"] + t["id"]
    if os.path.isdir(d) and not os.path.exists(os.path.join(d, ".git")):  # leftover of a badly removed copy: set aside
        os.rename(d, d + time.strftime("_reste%H%M%S"))
    if not os.path.isdir(d):
        base = base_depart(f, t) if integration(f) else f.conf["branche_principale"]  # delivered tickets are the base of the next ones
        f.sh(f'git worktree add "{d}" -b {br} {base}', f.root)
        if not os.path.isdir(d):
            f.sh(f'git worktree add "{d}" {br}', f.root)
    if os.path.isdir(d):  # 16/12 (U245, U246): also a copy just made on an OLD branch (the test's), not only an existing one
        maj_gitignore(f, d)
    link_node_modules(f, d)
    return d, br


def maj_gitignore(f: Factory, d: str) -> bool:
    """16/12 (U244): a copy made before an exception was added to .gitignore kept ignoring the ticket's file, even
    relaunched. The integration's .gitignore is taken back and committed on the ticket's branch."""
    integ = f.conf.get("branche_prefixe", "usine/") + "integration"
    if f.sh(f"git diff --quiet HEAD {integ} -- .gitignore", d)[0] != 1:
        return False
    if f.sh(f"git checkout {integ} -- .gitignore", d)[0] != 0:
        return False
    f.sh('git commit -q -m "gitignore repris de l\'integration" -- .gitignore', d)
    return True


def hors_perimetre(f: Factory, t: dict, d: str) -> list[str]:
    """Files created or changed outside the ticket's list: undone (the next attempt gets the list)."""
    f.sh("git add -N .", d)
    sortie = f.sh("git -c core.quotepath=false -c core.safecrlf=false diff --name-only -z", d)[1]
    noms = []  # 11/12 (U216): -z, so a name with spaces stays ONE file; git warnings (merged stderr) are not names
    for x in sortie.split("\0"):
        x = "\n".join(ligne for ligne in x.split("\n") if not ligne.startswith(("warning:", "hint:"))).strip("\n")
        if x.strip():
            noms.append(x)
    hors = [
        x
        for x in noms
        if not x.startswith("_usine_") and x != "node_modules" and not any(fnmatch.fnmatch(x, p) for p in t.get("fichiers", []))
    ]
    for x in hors:
        if f.sh(f'git ls-files --error-unmatch "{x}"', d)[0] == 0 and f.sh(f'git cat-file -e HEAD:"{x}"', d)[0] == 0:
            f.sh(f'git checkout -- "{x}"', d)
        else:
            f.sh(f'git rm -q --cached "{x}"', d)
            try:
                os.remove(os.path.join(d, x))
            except OSError:
                pass
    return hors


def etat_principal(f: Factory) -> set[str]:
    """What is changed in the main repository (outside the factory): agents must NEVER touch it."""
    return {x for x in f.sh("git status --porcelain", f.root)[1].splitlines() if x.strip() and "agents/usine/" not in x}


def _newest_mtime(path: str) -> float:
    """Last modification time of a file, or of the newest file inside a folder (0.0 when nothing is readable)."""
    try:
        if not os.path.isdir(path):
            return os.path.getmtime(path)
        newest = os.path.getmtime(path)
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(root, name)))
                except OSError:
                    continue
        return newest
    except OSError:
        return 0.0


def proteger_principal(f: Factory, avant: set[str], depuis: float | None = None) -> list[str]:
    """Undoes what the agent changed in the main repository during its attempt.

    With `depuis` (start of the attempt, epoch seconds) only what was modified after that moment is undone: a file the
    owner added or edited by hand before the attempt started is left alone (it showed up as new in the status because
    the snapshot `avant` was taken earlier than the owner's edit, or the edit happened while the attempt was running).
    Returns the paths that were undone; the paths left alone are listed in f.respectes_principal."""
    nouv = sorted(etat_principal(f) - avant)
    defaits: list[str] = []
    f.respectes_principal = []
    for x in nouv:
        p_ = x[3:].strip().strip('"')
        p = os.path.join(f.root, p_)
        if depuis is not None and _newest_mtime(p) < depuis:
            f.respectes_principal.append(p_)
            continue
        if x.startswith("??"):
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            elif os.path.exists(p):
                os.remove(p)
        else:
            f.sh(f'git checkout -- "{p_}"', f.root)
        defaits.append(p_)
    return defaits

def menage(f: Factory) -> list[str]:
    """Removes the working copies of finished tickets (fait, abandonne, decoupe, or a_valider already integrated).
    The git BRANCH is kept (a supervisor can review it); only the copy on disk goes."""
    done = []
    for t in f.tickets():
        d = str(f.work_dir / t["id"])
        if not os.path.isdir(d):
            continue
        fini = t.get("statut") in ("fait", "abandonne", "decoupe") or (t.get("statut") == "a_valider" and t.get("integre"))
        if not fini or f.state.get("ticket") == t["id"]:
            continue
        if os.path.exists(os.path.join(d, ".git")):
            FB.unlock_copy(d, f.sh)  # a copy left locked by a process that died cannot be removed by git
            c, o = f.sh(f'git worktree remove --force "{d}"', f.root)
            if c != 0:
                f.j(etape="menage_echec", ticket=t["id"], detail=o[-300:])
                continue
        else:
            shutil.rmtree(d, ignore_errors=True)
        done.append(t["id"])
    if done:
        f.sh("git worktree prune", f.root)
        f.j(etape="menage", copies=done)
    return done


def pick_culprit(parents_green: list[tuple[str, bool]]) -> str | None:
    """Decision of the culprit search, without git. The newest commit is red (that is why a repair is wanted). Each entry is
    (sha, parent_is_green), NEWEST FIRST, only for the commits actually examined. Walking back, the first commit whose parent
    is green is the one that turned the test from green to red: it is the culprit. While the parent is red, the break is
    further back and the walk continues. None when no examined commit has a green parent (the break is older than the
    window, or the test was never green)."""
    for sha, parent_green in parents_green:
        if parent_green:
            return sha
    return None


def _red_at(f: Factory, di: str, sha: str, command: str) -> bool:
    """Does the test fail on this very commit? A commit whose parent is green and which is green itself did not break it."""
    tmp = os.path.join(str(f.work_dir), f"_sonde_{sha}_c")
    try:
        if f.sh(f'git worktree add --detach "{tmp}" {sha}', di)[0] != 0:
            return False
        link_node_modules(f, tmp)
        return f.sh(command, tmp, timeout=300)[0] != 0
    finally:
        f.sh(f'git worktree remove --force "{tmp}"', di)


def culprit_of_red_test(f: Factory, di: str, command: str, limit: int = 8) -> dict | None:
    """13/12 (U233 to U236): R27 added two empty cards, four tests went red, and four repair tickets were created that
    would have changed correct engine code to satisfy them. Before creating a repair ticket, look for the commit that turned
    the test from green to red. The integration is red now; for each recent commit since the last green state (newest
    first, at most `limit`) the test is run on its PARENT, and the first commit whose parent is green is the culprit.
    Returns {"sha", "subject", "ticket"} (ticket = the factory's id found in the subject, else None), or None when it cannot
    be told (no last-green marker, git error, window too short). A None never blocks the repair ticket."""
    try:
        if f.sh(f"git rev-parse --verify -q {f.VERT}", di)[0] != 0:
            return None
        log = f.sh(f'git log --no-merges --format="%h%x09%s" -{limit} {f.VERT}..HEAD', di)[1].strip().splitlines()
        rows = [x.split("\t", 1) for x in log if "\t" in x]
        if not rows:
            return None
        walk: list[tuple[str, bool]] = []
        for sha, _subject in rows:
            parent = sha_of(f.sh(f"git rev-parse {sha}~1", di)[1])  # ~1, never ^ : cmd.exe eats the caret and returns the commit itself
            if not parent:
                break
            tmp = os.path.join(str(f.work_dir), f"_sonde_{sha}")
            try:
                if f.sh(f'git worktree add --detach "{tmp}" {parent}', di)[0] != 0:
                    break
                link_node_modules(f, tmp)
                green = f.sh(command, tmp, timeout=300)[0] == 0
            finally:
                f.sh(f'git worktree remove --force "{tmp}"', di)
            if green and not _red_at(f, di, sha, command):
                walk.append((sha, False))  # the parent is green but this commit is green too: it broke nothing, keep looking
                continue
            walk.append((sha, green))
            if green:
                break  # found: no need to look further back
        sha = pick_culprit(walk)
        if not sha:
            return None
        subject = next(s for h, s in rows if h == sha)
        m = re.match(r"(?:Test d'acceptation de )?(?:Test du sous-ticket )?([A-Z]\d+)\b", subject)
        return {"sha": sha, "subject": subject, "ticket": m.group(1) if m else None}
    except Exception:
        return None


def write_work_file(path: str, text: str) -> None:
    """Write a file of a ticket's working copy, even when the copy carries the read-only attribute (13/12: U232 and U233, the
    developer's brief could not be rewritten at the next attempt, and the loop died on a PermissionError every minute). The
    attribute comes from a previous attempt or from a copy of read-only sources; only that attribute is lifted, on that one file,
    and only after the first write was refused. Any other error is raised as before."""
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except PermissionError:
        if not os.path.exists(path):
            raise
        os.chmod(path, os.stat(path).st_mode | 0o200)  # on Windows this clears the read-only attribute
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)


def unlock_stale_copies(f: Factory, spare_current: bool = True) -> dict[str, int]:
    """At start-up: lift the read-only attribute of every working copy except the one of the ticket in progress (its lock is
    legitimate and its own loop will lift it); with spare_current=False, every copy (the process is about to exit). Returns {copy: files unlocked} for the copies that had any. Never raises."""
    out: dict[str, int] = {}
    try:
        current = f.state.get("ticket") if spare_current else None
        base = str(f.work_dir)
        for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            d = os.path.join(base, name)
            if name == current or not os.path.exists(os.path.join(d, ".git")):
                continue
            n = FB.unlock_copy(d, f.sh)
            if n:
                out[name] = n
        if out:
            f.j(etape="verrous_leves", copies=out)
    except Exception as e:  # a failed cleanup must never stop the factory from starting, not even the journal write about it
        try:
            f.j(etape="verrous_leves_echec", erreur=str(e)[:200])
        except Exception:
            pass
    return out
