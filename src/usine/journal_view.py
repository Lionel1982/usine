"""Journal view (16 Dec 2026): what the factory decided, delivered, was blocked on, and what changed.

Two sources, one list. Only SIGNIFICANT events become entries: the platform `events` table is mostly noise (task.status,
run.started...) and the code factory's journal.jsonl is worse (duree_phase, dev, controles...). Everything technical stays
on the page of the ticket; this view answers « what did the factory do without me, and what stopped it ».

Pure functions, no I/O: callers give the rows already read. Dates of both sources become one UTC instant.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

# The code factory writes its times with time.strftime: local wall-clock time of THIS machine, no offset. Converting with
# the machine's own zone (not a zone name) needs no tz database (Windows has none, and tzdata is not a dependency here).

CATEGORIES = ("delivered", "decided", "blocked", "changed")

# who does the work, in the words of the dashboard (roles and components, not made-up characters)
_COMPONENT_ACTOR = {
    "builtin.planner": "planificateur",
    "builtin.decomposer": "découpeur",
    "builtin.software-tester": "testeur",
    "builtin.software-repairer": "réparateur",
    "builtin.software-changer": "développeur",
    "builtin.software-generator": "développeur",
    "builtin.software-verifier": "vérificateur",
    "builtin.packager": "emballeur",
    "builtin.image-comfy": "ComfyUI",
    "builtin.video-comfy": "ComfyUI",
    "builtin.comfy-workflow": "ComfyUI",
    "builtin.data-profiler": "analyste de données",
    "builtin.content-structured": "rédacteur de contenu",
    "builtin.check-thresholds": "contrôleur",
    "builtin.project-apply": "intégrateur",
    "builtin.project-import": "importateur",
    "builtin.backlog-importer": "importateur",
}

# platform tasks whose success is a DELIVERY (the last step of a request), not a step on the way
_DELIVERY_COMPONENTS = {"builtin.packager"}

_CODE_BLOCK_REASON_FR = {
    "boucle": "le ticket tourne en rond (même erreur ou aucun progrès)",
    "budget": "le budget d'essais ou de jetons est épuisé",
    "fichier_ignore_par_git": "un fichier du ticket est ignoré par git",
    "test_impossible": "le test ne peut pas s'exécuter dans cet environnement",
    "test_introuvable": "le test du ticket est introuvable",
    "test_incoherent": "le test et les fichiers du ticket ne correspondent pas",
    "preuve_incomplete": "la preuve de livraison est incomplète",
}

_CAUSE_FR = {
    "json_coupe": "réponse du modèle coupée avant la fin",
    "json_invalide": "réponse du modèle illisible",
    "repetition": "le modèle s'est mis à se répéter",
    "contexte_plein": "la demande dépassait le contexte du modèle",
    "serveur_modele_arrete": "le serveur du modèle s'est arrêté",
    "test_ne_compile_pas": "le test écrit ne compile pas",
    "test_lit_le_texte": "le test lit le texte au lieu d'exécuter le code",
    "test_trop_creux": "le test ne vérifie presque rien",
    "test_ecrit_dans_le_depot": "le test écrit dans le dépôt",
    "test_passe_deja": "le test passe déjà sans rien changer",
    "test_existe_deja": "le test existe déjà",
    "spec_hors_fichiers": "la spec touche des fichiers hors du ticket",
    "import_non_exporte": "le test importe un nom que le fichier n'exporte pas",
    "module_absent": "un module nécessaire est absent",
    "trop_de_fichiers": "trop de fichiers pour un seul ticket",
    "fichier_interdit": "fichier interdit",
    "hors_plan": "hors de l'incrément du plan",
    "auditeur": "refusé par le relecteur",
    "autre": "autre raison",
}


def _one_line(text: Any, limit: int = 160) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


# the person who owns the factory is written « the owner » by the answers and the validations, « vous » by the engine: ONE actor
_USER_NAMES = {"the owner", "owner", "vous", "human", "web"}
USER = "vous"


def _entry(at: str, actor: str, category: str, title: str, detail: str, href: str, source: str, kind_label: str = "") -> dict[str, Any]:
    return {
        "at": at,
        "actor": USER if actor in _USER_NAMES else actor,
        "category": category,
        "title": title,
        "detail": detail,
        "href": href,
        "source": source,
        "kind_label": kind_label,
        "count": 1,
        "first_at": at,
    }


def _utc_from_platform(ts: Any) -> str | None:
    try:
        d = datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None
    d = d.replace(tzinfo=UTC) if d.tzinfo is None else d
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_from_code(t: Any) -> str | None:
    try:
        naive = datetime.strptime(str(t), "%Y-%m-%d %H:%M:%S")
        d = naive.astimezone()  # a naive datetime is read as local time of this machine, DST of THAT date included
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _actor_of(component: str) -> str:
    return _COMPONENT_ACTOR.get(component, component.split(".", 1)[-1] if component else "système")


# ------------------------------------------------------------------ platform


def from_platform(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        at = _utc_from_platform(ev.get("ts"))
        if at is None:
            continue
        e = _platform_entry(ev, at)
        if e is not None:
            out.append(e)
    return out


def _platform_entry(ev: dict[str, Any], at: str) -> dict[str, Any] | None:
    typ = ev.get("type", "")
    summary = str(ev.get("summary") or "")
    data = ev.get("data") or {}
    tid = ev.get("ticket_id")
    href = f"#/tickets/{tid}" if tid else "#/"
    if typ == "decision.opened":
        return _entry(at, "système", "decided", _one_line(summary.split("\n", 1)[0]), "Une réponse humaine est demandée.", href, "platform")
    if typ == "decision.answered":
        return _entry(at, str(data.get("by") or "vous"), "decided", _one_line(summary), "", href, "platform")
    if typ == "ticket.decomposed":
        return _entry(at, "découpeur", "decided", _one_line(summary or "Demande découpée"), "", href, "platform")
    if typ == "ticket.resplit":
        return _entry(at, "moteur", "decided", "Un sous-ticket trop gros est redécoupé", _one_line(summary), href, "platform")
    if typ == "run.failed":
        env = data.get("failure_kind") == "environment"
        return _entry(
            at,
            _actor_of(str(data.get("component", ""))),
            "blocked",
            _one_line(summary),
            _one_line(data.get("error", ""), 200),
            href,
            "platform",
            "environnement" if env else "",
        )
    if typ == "run.succeeded":
        comp = str(data.get("component", ""))
        if comp not in _DELIVERY_COMPONENTS:
            return None
        return _entry(at, _actor_of(comp), "delivered", _one_line(summary), "", href, "platform")
    if typ == "ticket.status":
        to = data.get("to")
        if to == "done":
            return _entry(at, "système", "delivered", "Demande terminée", _one_line(summary), href, "platform")
        if to == "failed":
            return _entry(at, "système", "blocked", "Demande en échec", _one_line(data.get("reason") or summary), href, "platform")
        return None
    if typ == "project.status":
        return _entry(at, "système", "changed", _one_line(summary), "", "#/projects", "platform")
    if typ == "ticket.priority":
        return _entry(at, "vous", "changed", _one_line(summary or "Priorité modifiée"), "", href, "platform")
    if typ == "ticket.deleted":
        return _entry(at, "système", "changed", _one_line(summary or "Demande supprimée"), "", "#/tickets", "platform")
    return None


# ------------------------------------------------------------------ code factory

PROJECT = "studio"  # the journal read is the Studio's; the page passes the project when it reads another one


def from_code(rows: list[dict[str, Any]], project: str = PROJECT) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        at = _utc_from_code(row.get("t"))
        if at is None:
            continue
        e = _code_entry(row, at, project)
        if e is not None:
            out.append(e)
    return out


def _cause_text(row: dict[str, Any]) -> str:
    cause = row.get("cause")
    if not cause:
        return "cause non enregistrée (avant le 16/12)"
    text = _CAUSE_FR.get(str(cause), str(cause))
    causes = row.get("causes") or {}
    n = sum(int(v) for v in causes.values()) if isinstance(causes, dict) and causes else 0
    return f"{text}" + (f" ({n} refus)" if n > 1 else "")


def _code_entry(row: dict[str, Any], at: str, project: str) -> dict[str, Any] | None:
    etape = row.get("etape")
    ticket = row.get("ticket")
    href = f"#/code/{project}/{ticket}" if ticket else f"#/code/{project}"
    if etape == "redacteur_ticket":
        return _entry(at, "rédacteur", "delivered", f"{ticket} écrit pour {row.get('item')}", f"réussi à l'essai {row.get('essai')}", href, "code")
    if etape == "redacteur_abandon":
        return _entry(at, "rédacteur", "blocked", f"{row.get('item')} mis de côté", _cause_text(row), f"#/code/{project}", "code")
    if etape == "planificateur_abandon":
        return _entry(at, "planificateur", "blocked", f"{row.get('item')} : pas de plan", f"modèle {row.get('modele', '?')}", f"#/code/{project}", "code")
    if etape == "planificateur_plan":
        return _entry(at, "planificateur", "decided", f"plan écrit pour {row.get('item')}", f"essai {row.get('essai')}, modèle {row.get('modele', '?')}", f"#/code/{project}", "code")
    if etape == "redecoupe_abandon":
        return _entry(at, "découpeur", "blocked", f"{ticket} : redécoupe abandonnée", "", href, "code")
    if etape == "validation_refusee":
        return _entry(at, str(row.get("par") or "vous"), "blocked", f"{ticket} : validation refusée", _one_line(row.get("raison", ""), 200), href, "code")
    if etape is None and row.get("statut"):
        return _code_status_entry(row, at, href, ticket)
    return None


def _code_status_entry(row: dict[str, Any], at: str, href: str, ticket: Any) -> dict[str, Any] | None:
    statut = row.get("statut")
    if statut == "fait":
        return _entry(at, str(row.get("par") or "vous"), "delivered", f"{ticket} validé", _one_line(row.get("validation", "")), href, "code")
    if statut == "a_valider":
        return _entry(at, "développeur", "changed", f"{ticket} à valider", "le code est prêt, il attend votre accord", href, "code")
    if statut == "decoupe":
        return _entry(at, "découpeur", "decided", f"{ticket} découpé en plusieurs tickets", "", href, "code")
    if statut == "bloque":
        raison = str(row.get("raison") or "")
        why = _CODE_BLOCK_REASON_FR.get(raison, raison or "raison non enregistrée")
        if raison == "boucle" and row.get("type") == "stagnation":
            why = "le ticket tourne en rond : aucun progrès entre deux essais (stagnation)"
        return _entry(at, "développeur", "blocked", f"{ticket} bloqué", why, href, "code")
    return None


# ------------------------------------------------------------------ the list


def merge(*lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every entry, newest first. A stable sort keeps the source order for the same second."""
    flat = [e for lst in lists for e in lst]
    return sorted(flat, key=lambda e: e["at"], reverse=True)


def collapse(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Repeated BLOCKED entries of the same subject become one line with a count (real data of 16/12: « T035 mis de côté »
    11 times, « E177 : pas de plan » 11 times; 628 blocked entries out of 938). The line shows the LAST time and keeps the
    first. Deliveries, decisions and changes are never merged: each one is an event the owner may want to see. Entries
    come in any order; the result is newest first."""
    out: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for e in sorted(entries, key=lambda x: x["at"], reverse=True):
        if e["category"] != "blocked":
            out.append(e)
            continue
        key = (e["actor"], e["title"], e["href"], e["source"])
        if key in seen:
            first = seen[key]
            first["count"] += e.get("count", 1)
            first["first_at"] = min(first["first_at"], e.get("first_at", e["at"]))
        else:
            seen[key] = dict(e)
            out.append(seen[key])
    return out


def select(entries: list[dict[str, Any]], category: str = "", actor: str = "", limit: int = 0) -> list[dict[str, Any]]:
    out = [e for e in entries if (not category or e["category"] == category) and (not actor or e["actor"] == actor)]
    return out[:limit] if limit else out


def summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    counts = dict.fromkeys(CATEGORIES, 0)
    for e in entries:
        counts[e["category"]] += 1
    actors = sorted({e["actor"] for e in entries})
    return {"counts": counts, "actors": actors}
