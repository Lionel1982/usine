"""Analytics des temps de génération (the owner, 26/12) : combien de temps prend chaque étape ?

Lecture seule : part des runs réussis (started_at, ended_at) et des tâches (titre, capacité) du store, jamais
d'écriture. Trois vues :

* par ÉTAPE (plan, esquisses, image de départ, planche 4 vues, 3D, gros plans, revue, livraison) : médiane, moyenne,
  p90, max et n sur la durée de calcul d'un run ;
* par COMPOSANT : même statistique, pour voir quel outil est lent ;
* par TICKET : calcul cumulé, durée murale, attente (mur - temps où au moins un run tournait), temps jusqu'au
  premier plan, jusqu'aux 4 vues, jusqu'à la 3D.

Chaque run porte la VERSION d'usine active à son départ (entêtes `versions/*.md`, horodatées en heure de Paris) :
on voit si un correctif a changé les durées. Aucune dépendance au web : `Api.timing` ne fait que l'appeler.
"""

from __future__ import annotations

import re
import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from .contracts import Run, RunStatus, Task, Ticket
from .version import read_entries

STAGES = ("plan", "esquisses", "image_depart", "planche_4_vues", "3d", "gros_plans", "revue", "livraison", "autre")
STAGE_LABELS = {
    "plan": "Plan", "esquisses": "Esquisses / vues", "image_depart": "Image de départ",
    "planche_4_vues": "Planche 4 vues (face/dos/gauche/droite)", "3d": "Modèle 3D", "gros_plans": "Gros plans",
    "revue": "Revue", "livraison": "Livraison", "autre": "Autre",
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower().translate(str.maketrans("éèêëàâîïôöûùç", "eeeeaaiioouuc")))


def classify_stage(title: str, capability: str) -> str:
    """Étape de production d'une tâche, d'après sa capacité puis son titre (les titres sont ceux du planner)."""
    cap, t = (capability or "").lower(), _norm(title)
    if cap.startswith("plan."):
        return "plan"
    if cap.startswith(("review.", "check.", "product.audit")):
        return "revue"
    if cap.startswith(("deliver.", "project.apply", "project.import", "export.")):
        return "livraison"
    if cap.startswith(("media.workflow", "3d.", "mcp.blender", "scene.assemble3d")):
        return "3d"
    if cap.startswith(("media.image", "photo.", "render.")):
        if "gros plan" in t or "close up" in t or "macro" in t:
            return "gros_plans"
        if "4 vues" in t or "quatre vues" in t or "turnaround" in t or "de dos" in t or "face dos" in t or "multi vues" in t:
            return "planche_4_vues"
        if "esquisse" in t or "trois poses" in t or "trois quarts" in t or "poses du sujet" in t:
            return "esquisses"
        if "image de depart" in t or "de face" in t or "art final" in t or "fond uni" in t:
            return "image_depart"
        return "image_depart"
    if "modele 3d" in t:
        return "3d"
    return "autre"


def _paris(dt: datetime) -> datetime:
    """UTC -> heure de Paris (les noms de versions sont en heure locale)."""
    try:
        from zoneinfo import ZoneInfo

        return dt.astimezone(ZoneInfo("Europe/Paris")).replace(tzinfo=None)
    except Exception:  # tzdata absent (Windows) : heure d'hiver/été approchée
        off = 2 if 4 <= dt.month <= 10 else 1
        return (dt + timedelta(hours=off)).replace(tzinfo=None)


def _stamp(entry: dict[str, Any]) -> datetime | None:
    m = re.match(r"(\d{8})-(\d{4})", str(entry.get("id", "")))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
    except ValueError:
        return None


def version_at(started: datetime, entries: list[tuple[datetime, str]]) -> str:
    """Version d'usine la plus récente dont l'horodatage précède le départ du run ('' si inconnue)."""
    local, best = _paris(started if started.tzinfo else started.replace(tzinfo=UTC)), ""
    for ts, label in entries:  # triées croissant
        if ts <= local:
            best = label
        else:
            break
    return best


def _version_table() -> list[tuple[datetime, str]]:
    out = [(ts, e["version"]) for e in read_entries() if (ts := _stamp(e))]
    return sorted(out)


def summarize(values: list[float]) -> dict[str, Any]:
    """Médiane, moyenne, p90, max, n (secondes, arrondies à 0,1 s)."""
    v = sorted(x for x in values if x is not None and x >= 0)
    if not v:
        return {"n": 0, "median": 0.0, "mean": 0.0, "p90": 0.0, "max": 0.0}
    p90 = v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))]
    return {"n": len(v), "median": round(statistics.median(v), 1), "mean": round(statistics.fmean(v), 1),
            "p90": round(p90, 1), "max": round(v[-1], 1)}


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _union_seconds(spans: list[tuple[datetime, datetime]]) -> float:
    total, cur_s, cur_e = 0.0, None, None
    for s, e in sorted(spans):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
        elif e > cur_e:
            cur_e = e
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    return total


def compute(runs: list[Run], tasks: dict[str, Task], tickets: dict[str, Ticket], versions: list[tuple[datetime, str]] | None = None,
            since: datetime | None = None, ticket: str = "") -> dict[str, Any]:
    """Statistiques à partir d'objets déjà lus (pur : testable sans store)."""
    versions = versions if versions is not None else _version_table()
    rows: list[dict[str, Any]] = []
    for r in runs:
        if r.status != RunStatus.SUCCEEDED or r.ended_at is None:
            continue
        if ticket and r.ticket_id != ticket:
            continue
        s, e = _utc(r.started_at), _utc(r.ended_at)
        if since and s < since:
            continue
        t = tasks.get(r.task_id)
        stage = classify_stage(t.title if t else "", t.capability if t else "")
        rows.append({"run": r, "start": s, "end": e, "sec": max(0.0, (e - s).total_seconds()), "stage": stage,
                     "version": version_at(s, versions), "capability": t.capability if t else ""})

    def group(key: str) -> dict[str, list[float]]:
        g: dict[str, list[float]] = {}
        for x in rows:
            g.setdefault(x[key] if key != "component" else x["run"].component_id, []).append(x["sec"])
        return g

    by_stage = [{"stage": st, "label": STAGE_LABELS[st], **summarize(group("stage").get(st, []))} for st in STAGES if group("stage").get(st)]
    by_component = sorted(({"component": c, **summarize(v)} for c, v in group("component").items()), key=lambda d: -d["median"])
    versions_seen = sorted({x["version"] for x in rows if x["version"]})
    by_stage_version = []
    for st in STAGES:
        for ver in versions_seen:
            vals = [x["sec"] for x in rows if x["stage"] == st and x["version"] == ver]
            if vals:
                by_stage_version.append({"stage": st, "version": ver, **summarize(vals)})

    by_ticket_rows: dict[str, list[dict[str, Any]]] = {}
    for x in rows:
        by_ticket_rows.setdefault(x["run"].ticket_id, []).append(x)
    per_ticket = []
    for tid, xs in by_ticket_rows.items():
        tk = tickets.get(tid)
        first_start = min(x["start"] for x in xs)
        origin = _utc(tk.created_at) if tk else first_start

        def until(stage: str, xs=xs, origin=origin) -> float | None:
            ends = [x["end"] for x in xs if x["stage"] == stage]
            return round((min(ends) - origin).total_seconds(), 1) if ends else None

        wall = (max(x["end"] for x in xs) - first_start).total_seconds()
        busy = _union_seconds([(x["start"], x["end"]) for x in xs])
        per_ticket.append({
            "ticket": tid, "title": tk.title if tk else "", "status": str(tk.status.value) if tk else "", "runs": len(xs),
            "compute_s": round(sum(x["sec"] for x in xs), 1), "wall_s": round(wall, 1), "wait_s": round(max(0.0, wall - busy), 1),
            "first_plan_s": until("plan"), "four_views_s": until("planche_4_vues"), "to_3d_s": until("3d"),
            "versions": sorted({x["version"] for x in xs if x["version"]}),
            "stages": {st: round(sum(x["sec"] for x in xs if x["stage"] == st), 1) for st in STAGES if any(x["stage"] == st for x in xs)},
            "last_end": max(x["end"] for x in xs).isoformat(),
        })
    per_ticket.sort(key=lambda d: d["last_end"], reverse=True)

    def col(k: str) -> list[float]:
        return [d[k] for d in per_ticket if d[k] is not None]

    return {
        "n_runs": len(rows), "n_tickets": len(per_ticket), "versions": versions_seen,
        "by_stage": by_stage, "by_stage_version": by_stage_version, "by_component": by_component, "by_ticket": per_ticket,
        "tickets_summary": {k: summarize(col(k)) for k in ("compute_s", "wall_s", "wait_s", "first_plan_s", "four_views_s", "to_3d_s")},
    }


def report(store: Any, since: str = "", ticket: str = "", limit: int = 4000) -> dict[str, Any]:
    """Lit le store (lecture seule) et calcule. `since` : date ISO (UTC) ; `ticket` : id d'un ticket."""
    since_dt = None
    if since:
        try:
            since_dt = _utc(datetime.fromisoformat(since.replace("Z", "+00:00")))
        except ValueError as e:
            raise ValueError(f"since illisible : {since!r} (attendu : date ISO, ex. 2026-12-20)") from e
    runs = store.find(Run, order="id DESC", limit=limit, **({"ticket_id": ticket} if ticket else {}), **({"status": "succeeded"}))
    ids = {r.task_id for r in runs}
    tasks = {t.id: t for t in store.find(Task, **({"ticket_id": ticket} if ticket else {})) if t.id in ids}
    tickets = {t.id: t for t in store.find(Ticket, **({"id": ticket} if ticket else {}))}
    return compute(runs, tasks, tickets, since=since_dt, ticket=ticket)
