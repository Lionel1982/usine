"""Code tickets on the dashboard: what each ticket is, what was done on it, how to check it, and the few actions the owner
takes from the page (validate, confirm an abandon, ask for an analysis, relaunch a blocked ticket).

Reads and writes the factory's home (<home>/repos/<project>) directly, so the page works while `usine repo run` runs in
its own process. Lives outside usine/repo on purpose: a change here does not restart the factory's loop.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import git_board as GB
from . import readcache
from .host import run_command
from .quality import checks as FB
from .quality import permissions as PE
from .repo import ordre as ORD

SUMMARY = (
    "id",
    "titre",
    "statut",
    "essais",
    "etat_final",
    "raison_blocage",
    "origine",
    "integre",
    "parent",
    "redecoupe",
    "apres",
    "priorite",
    "auteur",
    "analyse_demandee",
)
DONE = ("fait", "abandonne", "decoupe")


def _load(p: Path) -> dict | None:
    try:
        t = json.loads(p.read_text(encoding="utf-8-sig"))
        return t if isinstance(t, dict) and t.get("id") else None
    except Exception:
        return None


def _save(home: Path, t: dict) -> None:
    """atomic, like Factory.sauver (the loop may read the file at the same moment)"""
    f = home / "tickets" / f"{t['id']}.json"
    t = {k: v for k, v in t.items() if not k.startswith("_")}
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(t, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def _journal(home: Path, **k: Any) -> None:
    k["t"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(home / "journal.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(k, ensure_ascii=False, default=str) + "\n")


def _notify(home: Path, text: str) -> None:
    with open(home / "notifications.log", "a", encoding="utf-8") as fh:
        fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")


def _ticket(home: Path, tid: str) -> dict:
    if not re.fullmatch(r"[\w.-]+", tid or ""):
        raise ValueError("identifiant de ticket invalide")
    t = _load(home / "tickets" / f"{tid}.json")
    if t is None:
        raise KeyError(f"ticket {tid} introuvable")
    return t


def _not_running(home: Path, tid: str) -> None:
    st = _load_state(home)
    if st.get("ticket") == tid:
        raise ValueError(f"l'usine travaille sur {tid} en ce moment : réessaie quand elle aura fini cet essai")


def _load_state(home: Path) -> dict:
    try:
        return json.loads((home / "etat.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def spec_of(t: dict) -> str:
    s = t.get("spec")
    return s if isinstance(s, str) else "\n".join(s or [])


def done_by(t: dict) -> str:
    """who finished the ticket, in plain words: a ticket « fait » with no attempt is not suspicious once this is said"""
    st, n = t.get("statut"), t.get("essais") or 0
    v = t.get("validation")
    if st == "fait":
        if isinstance(v, dict) and v.get("par"):
            how = f"validé par {v['par']}" + (f" le {v['t']}" if v.get("t") else "")
            if not n:
                return how + (f" sans essai de l'usine : {v['note']}" if v.get("note") else " sans essai de l'usine")
            return how + f", après {n} essai(s) de l'usine"
        if not n and t.get("origine") == "reparation":
            return "réparation refermée sans essai : le test rouge est redevenu vert tout seul"
        if not n:
            return "fait sans essai de l'usine (travail à la main, ou ticket plus ancien que le journal des essais)"
        return f"livré par l'usine en {n} essai(s)"
    if st == "a_valider":
        return f"livré par l'usine en {n} essai(s), en attente de ta validation" + ("" if t.get("integre") else " (pas encore intégré)")
    if st == "decoupe":
        return "trop gros pour le modèle : redécoupé en " + ", ".join(t.get("redecoupe") or []) if t.get("redecoupe") else "découpé"
    if st == "bloque":
        return f"bloqué après {n} essai(s)"
    if st == "abandonne":
        return "abandonné" + (f" : {t['raison_blocage']}" if t.get("raison_blocage") else "")
    return ""


def tickets(home: Path) -> list[dict]:
    out, full = [], []
    for f in (home / "tickets").glob("*.json"):
        try:
            st = f.stat()
            t = readcache.load_json(f, signature=(st.st_size, st.st_mtime_ns))  # shared object: read only
        except Exception:
            continue
        if not isinstance(t, dict) or not t.get("id"):
            continue
        full.append(t)
        out.append(
            {k: t.get(k) for k in SUMMARY}
            | {"fait_par": done_by(t), "modifie": st.st_mtime,
               "origine_test": bool(t.get("reparation_de") or t.get("origine") == "reparation")}
        )
    # 14/12: the queue in the order the loop takes it (repo/ordre.py), with the owner's own order and what each one waits for
    ordre = ORD.lire(home)
    place = {tid: i + 1 for i, tid in enumerate(ordre)}
    todo = sorted((t for t in full if t.get("statut", "a_faire") == "a_faire"), key=ORD.cle(full, ordre))
    file = {t["id"]: i + 1 for i, t in enumerate(todo)}
    by_id = {t["id"]: t for t in full}
    for s in out:
        s["file"] = file.get(s["id"])
        s["rang"] = place.get(s["id"])
        if s["file"]:
            s["attend"] = [d for d in by_id[s["id"]].get("apres") or [] if not FB.dependency_delivered(d, full)]
    out.sort(key=lambda t: -t["modifie"])
    return out


def set_order(home: Path, ids: list[str], by: str = "the owner") -> dict:
    """14/12: the owner's order of the queue (ordre.json, read by the loop before each ticket). Empty list = automatic order."""
    known = {p.stem for p in (home / "tickets").glob("*.json")}
    ids = [str(x) for x in ids or [] if str(x) in known]
    ORD.ecrire(home, ids, par=by)
    _journal(home, etape="ordre_file", par=by, ordre=ids[:50])
    return {"ok": True, "ordre": ids}


def set_priority(home: Path, tid: str, value: Any, by: str = "the owner") -> dict:
    """14/12: priority of a code ticket from the list (0 = very high: before everything, like a repair; 9 = low)"""
    p = max(0, min(9, int(value)))
    _not_running(home, tid)
    t = _ticket(home, tid)
    avant = t.get("priorite")
    t["priorite"] = p
    _save(home, t)
    _journal(home, ticket=tid, etape="priorite_tableau", par=by, avant=avant, apres=p)
    return {"ok": True, "id": tid, "priorite": p}


def _git(root: str, *args: str, timeout: float = 60) -> tuple[int, str]:
    return run_command(["git", *args], root, timeout)


def _commits(root: str, branch: str, main: str, tid: str) -> list[dict]:
    """the ticket's own commits on the integration branch (their message starts with its id), with their files"""
    code, out = _git(
        root, "log", branch, "--no-merges", "-n", "8", "--format=%H%x09%ad%x09%s", "--date=format:%d/%m %H:%M", f"--grep=^{tid} "
    )
    if code != 0:
        return []
    res = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3 or not re.fullmatch(r"[0-9a-f]{40}", parts[0]):
            continue
        h = parts[0]
        _, stat = _git(root, "show", "--stat=120", "--format=", h)
        in_main = _git(root, "merge-base", "--is-ancestor", h, main)[0] == 0
        res.append({"sha": h[:10], "quand": parts[1], "message": parts[2], "fichiers": stat.strip()[-3000:], "dans_main": in_main})
    return res


def _read_text(p: Path, limit: int = 12000) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _plan_section(home: Path, t: dict) -> str:
    """the backlog item's plan, cut to this ticket's increment when it has one"""
    o = t.get("origine")
    if not o or not re.fullmatch(r"[\w-]+", str(o)):
        return ""
    txt = _read_text(home / "plans" / f"{o}.md", 40000)
    if not txt:
        return ""
    inc = t.get("increment")
    if inc:
        m = re.search(rf"^##\s*Incr[ée]ment\s*{inc}\b.*?(?=^##\s|\Z)", txt, re.M | re.S)
        if m:
            head = txt.split("\n## ", 1)[0]
            return (head.strip() + "\n\n" + m.group(0).strip())[:8000]
    return txt[:8000]


def how_to_check(t: dict) -> list[str]:
    """plain steps to see the ticket working"""
    out = []
    cap = t.get("capture")
    if isinstance(cap, dict) and cap.get("page"):
        txts = ", ".join(f"« {x} »" for x in cap.get("textes") or [])
        out.append(f"Dans le Studio, ouvre la page {cap['page']}" + (f" : tu dois y voir {txts}." if txts else "."))
    elif any(str(f).startswith("src/") for f in t.get("fichiers") or []):
        out.append(
            "C'est un changement d'écran du Studio ("
            + ", ".join(t.get("fichiers") or [])
            + ") : regarde la capture faite par l'usine, puis l'écran dans le Studio après validation."
        )
    ctl = [c if isinstance(c, str) else c.get("cmd", "") for c in t.get("controles") or []]
    if ctl:
        out.append(
            f"Le bouton « Relancer les contrôles » rejoue les {len(ctl)} test(s) du ticket sur la branche d'intégration, là où le code attend ta validation."
        )
    if t.get("statut") == "a_valider":
        out.append("Valider fusionne la branche d'intégration dans main : le code arrive alors dans ton Studio.")
    return out


def detail(home: Path, tid: str, root: str | None = None, conf: dict | None = None) -> dict:
    conf = conf or {}
    t = _ticket(home, tid)
    mem = home / "memoire" / tid
    tentatives = []
    for line in _read_text(mem / "tentatives.jsonl", 400000).splitlines():
        try:
            tentatives.append(json.loads(line))
        except ValueError:
            pass
    journal = []
    try:
        with open(home / "journal.jsonl", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if f'"{tid}"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("ticket") == tid or tid in (e.get("sous_tickets") or []) or e.get("item") == tid:
                    journal.append({k: (v[:1500] if isinstance(v, str) else v) for k, v in e.items()})
    except OSError:
        pass
    all_t = {x["id"]: x for x in tickets(home)}
    children = [all_t[c] for c in t.get("redecoupe") or [] if c in all_t] or [x for x in all_t.values() if x.get("parent") == tid]
    parent = all_t.get(t.get("parent") or "")
    lot = []
    if t.get("statut") == "a_valider":
        lot = [x for x in all_t.values() if x.get("statut") == "a_valider" and x.get("integre")]
    prefix = conf.get("branche_prefixe", "usine/")
    main = conf.get("branche_principale", "main")
    commits = _commits(root, prefix + "integration", main, tid) if root else []
    controls_run = None
    try:
        controls_run = json.loads((mem / "controles_tableau.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    return {
        "ticket": {k: v for k, v in t.items() if not k.startswith("_") and k not in ("arbres",)},
        "spec": spec_of(t),
        "spec_initiale": t.get("spec_initiale") or "",
        "fait_par": done_by(t),
        "comment_verifier": how_to_check(t),
        "plan": _plan_section(home, t),
        "plan_ticket": _read_text(mem / "plan.md"),
        "rapport": _read_text(mem / "rapport.md", 20000),
        "captures": sorted(p.name for p in mem.glob("*.png")) if mem.is_dir() else [],
        "tentatives": tentatives[-30:],
        "journal": journal[-400:],
        "parent": parent,
        "sous_tickets": children,
        "lot_a_valider": lot,
        "commits": commits,
        "controles_relances": controls_run,
        "validation_tableau": _json_or_none(mem / "validation_tableau.json"),
        "apercu_fusion": GB.merge_preview(root, conf) if root and t.get("statut") == "a_valider" else None,
        "bloquants": GB.blocking(root, conf) if root and t.get("statut") == "a_valider" else [],
        "en_cours": _load_state(home).get("ticket") == tid,
        "etat_usine": _load_state(home),
    }


def _json_or_none(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def capture(home: Path, tid: str, name: str) -> Path:
    if not re.fullmatch(r"[\w.-]+", tid) or not re.fullmatch(r"[\w.-]+\.png", name):
        raise ValueError("capture invalide")
    p = home / "memoire" / tid / name
    if not p.is_file():
        raise KeyError(name)
    return p


# ------------------------------------------------------------------ actions


def run_controls(home: Path, tid: str, root: str, conf: dict) -> dict:
    """replays the ticket's checks in the integration copy (where the code waits for validation)"""
    t = _ticket(home, tid)
    work = Path(conf.get("travail") or home / "copies")
    d = work / "_integration"
    if not d.is_dir():
        raise ValueError(f"la copie d'intégration {d} n'existe pas encore")
    res, ok = [], True
    for c in t.get("controles") or []:
        c = c if isinstance(c, dict) else {"cmd": c}
        if c.get("gpu"):
            res.append({"cmd": c["cmd"], "code": None, "sortie": "contrôle qui demande la carte graphique : laissé à l'usine"})
            continue
        refus = PE.refusals([c["cmd"]], conf.get("permissions_orange"), PE.local_bins(root))
        if refus:
            res.append({"cmd": c["cmd"], "code": None, "sortie": "PERMISSION : " + refus[0]})
            ok = False
            continue
        code, out = run_command(
            c["cmd"],
            str(d),
            min(float(c.get("delai", 300)), 600),
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "USINE_COPIE": str(d)},
        )
        res.append({"cmd": c["cmd"], "code": code, "sortie": out[-3000:]})
        ok = ok and code == 0
    r = {"t": time.strftime("%d/%m %H:%M"), "ok": ok, "resultats": res}
    mem = home / "memoire" / tid
    mem.mkdir(parents=True, exist_ok=True)
    (mem / "controles_tableau.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    _journal(home, ticket=tid, etape="controles_tableau", ok=ok)
    return r


def _attempt(home: Path, tid: str, ok: bool, message: str, **k: Any) -> None:
    """the last validation attempt stays on the ticket's page (a refusal must not vanish with a toast)"""
    mem = home / "memoire" / tid
    mem.mkdir(parents=True, exist_ok=True)
    r = {"t": time.strftime("%d/%m %H:%M"), "ok": ok, "message": message, **k}
    (mem / "validation_tableau.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")


def validate(home: Path, tid: str, root: str, conf: dict, by: str = "the owner", garder: str = "") -> dict:
    """garder: "" (stop on conflict), "mienne" (main's lines win where both changed the same lines) or "usine"."""
    try:
        r = _validate(home, tid, root, conf, by, garder)
    except ValueError as e:
        if (home / "tickets" / f"{tid}.json").exists():
            _attempt(home, tid, False, str(e), fichiers=getattr(e, "fichiers", []), cause=getattr(e, "cause", ""))
            _journal(home, ticket=tid, etape="validation_refusee", par=by, raison=str(e)[:500])
        raise
    msg = f"Validé : {', '.join(r['valides'])}. Le code est dans main."
    for x in r["valides"]:
        _attempt(home, x, True, msg, valides=r["valides"])
    return r | {"message": msg}


class Refus(ValueError):
    """a refused validation, with the files that block it (shown on the page with their diff and the buttons that unblock)"""

    def __init__(self, message: str, fichiers: list[str] | None = None, cause: str = ""):
        super().__init__(message)
        self.fichiers, self.cause = fichiers or [], cause


def _overwrite(out: str) -> bool:
    return "would be overwritten" in out or "seraient écrasé" in out


def _listed(out: str) -> list[str]:
    return [x.strip() for x in re.findall(r"^\t(.+)$", out, re.M)] or [x.strip() for x in re.findall(r"^\s{2,}(\S.*)$", out, re.M)]


def _validate(home: Path, tid: str, root: str, conf: dict, by: str, garder: str = "") -> dict:
    """merges the integration branch into main (fast-forward only: nothing is rewritten, git refuses rather than overwrite
    uncommitted work) and marks every integrated ticket waiting for validation as done"""
    t = _ticket(home, tid)
    if t.get("statut") != "a_valider" or not t.get("integre"):
        raise ValueError(f"{tid} n'attend pas de validation (état : {t.get('statut')})")
    prefix = conf.get("branche_prefixe", "usine/")
    main = conf.get("branche_principale", "main")
    code, head = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if code != 0 or head.strip() != main:
        raise ValueError(f"le dépôt {root} n'est pas sur {main} (il est sur « {head.strip()} ») : rien n'est fusionné")
    integ = prefix + "integration"
    code, out = _git(root, "merge", "--ff-only", integ, timeout=300)
    if code != 0 and _overwrite(out):
        raise Refus(
            "fusion refusée par git, rien n'a changé : tu as des modifications non commitées sur des fichiers que la "
            "fusion apporte. Commite-les ou mets-les de côté avec les boutons ci-dessous, la validation repart ensuite toute seule.",
            fichiers=_listed(out),
            cause="non_commite",
        )
    if code != 0 and ("Not possible to fast-forward" in out or "fast-forward" in out.lower()):
        # main moved on (a commit of the owner's, for instance): a normal merge, stopped cleanly on conflict
        strat = {"mienne": ["-X", "ours"], "usine": ["-X", "theirs"]}.get(garder, [])
        how = {"mienne": " (lignes en conflit : version de main gardée)", "usine": " (lignes en conflit : version de l'usine gardée)"}.get(
            garder, ""
        )
        code, out = _git(
            root, "merge", "--no-edit", *strat, "-m", f"Validation depuis le tableau de bord : fusion de {integ}{how}", integ, timeout=300
        )
        if code != 0:
            if _overwrite(out):
                raise Refus(
                    "fusion refusée par git, rien n'a changé : modifications non commitées sur des fichiers que la fusion apporte.",
                    fichiers=_listed(out),
                    cause="non_commite",
                )
            _, conf_files = _git(root, "diff", "--name-only", "--diff-filter=U")
            _git(root, "merge", "--abort")
            raise Refus(
                "fusion arrêtée et annulée, rien n'a changé : main et la branche d'intégration modifient les mêmes lignes de ces "
                "fichiers. Regarde les lignes en conflit ci-dessus et choisis quelle version garder.",
                fichiers=conf_files.splitlines(),
                cause="conflit",
            )
    elif code != 0:
        raise Refus("fusion refusée par git, rien n'a changé : " + out.strip()[-500:])
    done = []
    when = time.strftime("%Y-%m-%d %H:%M")
    for f in (home / "tickets").glob("*.json"):
        x = _load(f)
        if x and x.get("statut") == "a_valider" and x.get("integre"):
            x["statut"] = "fait"
            x["validation"] = {"par": f"{by} (tableau de bord)", "t": when, "note": f"fusion de {prefix}integration dans {main}"}
            _save(home, x)
            _journal(home, ticket=x["id"], statut="fait", validation="tableau de bord", par=by)
            done.append(x["id"])
    _notify(home, f"✅ Validé par {by} depuis le tableau de bord : {', '.join(sorted(done))} (fusion dans {main})")
    return {"valides": sorted(done), "git": out.strip()[-800:]}


def confirm_abandon(home: Path, tid: str, by: str = "the owner") -> dict:
    """an abandoned ticket leaves the backlog: its file moves to tickets/_archives (the loop only reads tickets/*.json)"""
    t = _ticket(home, tid)
    if t.get("statut") != "abandonne":
        raise ValueError(f"{tid} n'est pas abandonné (état : {t.get('statut')})")
    arch = home / "tickets" / "_archives"
    arch.mkdir(exist_ok=True)
    t["abandon_confirme"] = {"par": by, "t": time.strftime("%Y-%m-%d %H:%M")}
    _save(home, t)
    os.replace(home / "tickets" / f"{tid}.json", arch / f"{tid}.json")
    _journal(home, ticket=tid, etape="abandon_confirme", par=by)
    return {"archive": str(arch / f"{tid}.json")}


def request_analysis(home: Path, tid: str, note: str = "", by: str = "the owner") -> dict:
    """a blocked ticket is handed to the supervision (Claude, at its next pass) to find why the factory failed"""
    t = _ticket(home, tid)
    if t.get("statut") != "bloque":
        raise ValueError(f"{tid} n'est pas bloqué (état : {t.get('statut')})")
    when = time.strftime("%Y-%m-%d %H:%M")
    with open(home / "a_analyser.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ticket": tid, "t": when, "par": by, "note": note}, ensure_ascii=False) + "\n")
    t["analyse_demandee"] = when
    _save(home, t)
    _journal(home, ticket=tid, etape="analyse_demandee", par=by, note=note[:500])
    _notify(home, f"🔎 {by} demande une analyse du ticket bloqué {tid}" + (f" : {note}" if note else ""))
    return {"demande": when}


def relaunch(home: Path, tid: str, by: str = "the owner") -> dict:
    """a blocked ticket goes back to the queue with a clean slate (the supervision's step 3); past attempts are kept aside"""
    t = _ticket(home, tid)
    if t.get("statut") != "bloque":
        raise ValueError(f"{tid} n'est pas bloqué (état : {t.get('statut')})")
    _not_running(home, tid)
    ft = home / "memoire" / tid / "tentatives.jsonl"
    if ft.exists():
        os.replace(ft, ft.with_name(f"tentatives.{time.strftime('%Y%m%d-%H%M')}.jsonl"))
    # 11/12: the token budget starts again too (before, a ticket blocked for budget blocked again at once after Relancer)
    t["jetons_avant_relance"] = t.get("jetons_avant_relance", 0) + t.get("jetons", 0)
    t.update(statut="a_faire", essais=0, duree_active_s=0, jetons=0)
    for k in ("etat_final", "dernier_retour", "raison_blocage"):
        t.pop(k, None)
    _save(home, t)
    _journal(home, ticket=tid, etape="relance_tableau", par=by)
    return {"statut": "a_faire"}
