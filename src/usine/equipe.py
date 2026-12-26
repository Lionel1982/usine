"""Le quartier général de l'équipe : une lecture dérivée, jamais une simulation.

Ce module ne possède ni agent, ni niveau, ni XP. Il relit les fiches versionnées
``agent_profiles``, les tickets, les tâches et les demandes déjà enregistrés par l'Usine,
puis calcule une lecture d'équipe explicable. Les seules écritures sont les missions que
l'utilisateur choisit explicitement d'ouvrir (``<home>/equipe/quetes.json``).

Les règles par défaut sont dans ``DEFAULT_RULES``. Elles peuvent être surchargées dans
``<home>/equipe/regles.json`` (mêmes clés) et les prérequis de compétences déclarés dans
``<home>/equipe/parcours.json``. Des prérequis par défaut sont déduits des dépendances que les
capacités réellement présentes dans le registre déclarent elles-mêmes ; lorsqu'une compétence
avancée ne déclare aucune dépendance exploitable, un enchaînement de repli est appliqué puis
filtré sur les capacités réellement présentes. La source de chaque défaut (registre ou repli) est
exposée dans la sortie. Une déclaration explicite remplace le défaut pour la compétence visée. Les
autres compétences ne sont pas ajoutées à l'arbre d'un agent qui ne les exerce pas.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import agent_profiles
from .contracts import Task, Ticket

SCHEMA = "usine.equipe@1"
QS_SCHEMA = "usine.equipe_quetes@1"
EXPORT_SCHEMA = "usine.equipe_export@1"

SKILL_TITLES = {
    "review.visual_compare": "Analyse d’image (comparaison visuelle)",
    "photo.scene": "Lecture d’une scène photographique",
    "media.image": "Production d’image",
}

REGISTRY_PREREQUISITE_SOURCE = "declare par le registre"
FALLBACK_PREREQUISITE_SOURCE = "repli"
EXPLICIT_PREREQUISITE_SOURCE = "declare dans parcours.json"

# Enchaînement de repli utilisé seulement quand le registre ne déclare aucune dépendance
# exploitable pour la compétence avancée. Tout nom absent du registre est retiré au calcul :
# aucune capacité fantôme n'est jamais exposée comme prérequis.
FALLBACK_SKILL_PREREQUISITES: dict[str, list[str]] = {
    "review.visual_compare": ["media.image", "photo.scene"],
    "review.expert": ["review.visual_compare"],
    "review.verdict": ["review.visual_compare"],
    "review.panel": ["review.expert"],
    "software.test": ["software.generate"],
    "software.change": ["software.generate"],
    "software.verify": ["software.test"],
    "software.repair": ["software.test"],
    "3d.print.prepare": ["3d.parametric.scad"],
    "3d.print.check": ["3d.print.prepare"],
    "render.multiview": ["media.image"],
    "workflow.native": ["media.workflow"],
    "audio.voice": ["audio.sfx"],
    "audio.music": ["audio.sfx"],
    "plan.decompose": ["plan.request"],
    "plan.research": ["plan.request"],
}

TRUSTED_METHODS = {"validated", "reusable"}
MASTERED = "maitrisee"
SKILL_STATE_LABELS = {
    "accessible": "Accessible",
    "en_apprentissage": "En apprentissage",
    "en_validation": "En validation",
    "maitrisee": "Maîtrisée",
    "verrouillee": "Verrouillée",
}
TEAM_STATUS_LABELS = {"actif": "Actif", "disponible": "Disponible", "sous_utilise": "Sous-utilisé"}
STATE_LABELS = {
    "en_mission": "En mission",
    "disponible": "Disponible",
    "en_attente": "En attente",
    "en_difficulte": "En difficulté",
    "inactif": "Inactif",
}
METHOD_STATUS_LABELS = {
    "hypothesis": "Hypothèse",
    "experimented": "Expérimentée",
    "validated": "Validée",
    "reusable": "Réutilisable",
    "contested": "Contestée",
    "rejected": "Rejetée",
}
BRANCH_LABELS = {
    "plan": "Planification",
    "software": "Logiciel",
    "media": "Médias",
    "review": "Revue",
    "deliver": "Livraison",
    "text": "Rédaction",
    "image": "Image",
    "music": "Musique",
    "audio": "Audio",
    "video": "Vidéo",
    "3d": "3D",
    "data": "Données",
    "general": "Général",
}

DEFAULT_RULES: dict[str, Any] = {
    "xp": {
        "base_success": 30,
        "per_criterion": 6,
        "max_criteria_counted": 12,
        "per_method": 8,
        "max_methods_counted": 4,
        "all_criteria_bonus": 15,
    },
    "validation": {
        "min_successes": 2,
        "min_distinct_requests": 2,
        "min_reliability": 0.67,
        "overrides": {},
    },
    "activity": {
        "active_window_days": 14,
        "new_agent_grace_days": 7,
        "underused_after_days": 21,
        "thin_activity_min_age_days": 14,
        "thin_activity_max_missions": 1,
        "recent_collaboration_days": 14,
        "frequent_collaboration": 3,
        "affinity_min_shared": 2,
        "affinity_min_successes": 2,
        "affinity_min_quality": 0.67,
    },
    "levels": [
        {"level": 1, "label": "Observé"},
        {
            "level": 2, "label": "Opérationnel",
            "min_successes": 2, "min_mastered_skills": 1, "min_reliability": 0.5,
        },
        {
            "level": 3, "label": "Fiable",
            "min_successes": 5, "min_mastered_skills": 2, "min_reliability": 0.67,
            "min_mastered_domains": 2,
        },
        {
            "level": 4, "label": "Spécialiste",
            "min_successes": 8, "min_mastered_skills": 4, "min_reliability": 0.75,
            "min_mastered_domains": 3, "min_transmissible_methods": 1,
        },
        {
            "level": 5, "label": "Référence",
            "min_successes": 12, "min_mastered_skills": 6, "min_reliability": 0.8,
            "min_mastered_domains": 3, "min_transmissible_methods": 2,
        },
    ],
}

LEVEL_CRITERIA_LABELS = {
    "min_successes": ("Missions réussies", "successful_missions", "nombre"),
    "min_mastered_skills": ("Compétences maîtrisées", "mastered_skills", "nombre"),
    "min_reliability": ("Fiabilité observée", "reliability", "ratio"),
    "min_mastered_domains": ("Domaines maîtrisés", "mastered_domains", "nombre"),
    "min_transmissible_methods": ("Méthodes réutilisables", "transmissible_methods", "nombre"),
}


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _days_since(value: datetime | None, now: datetime) -> int | None:
    if value is None:
        return None
    return max(0, int((now - value).total_seconds() // 86400))


def _num(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return max(minimum, int(default))


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _normalise_rules(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep a malformed local override from turning the API into an exception."""
    rules = _merge(DEFAULT_RULES, raw if isinstance(raw, dict) else {})
    xp = rules["xp"]
    for key in ("base_success", "per_criterion", "max_criteria_counted", "per_method", "max_methods_counted", "all_criteria_bonus"):
        xp[key] = _int(xp.get(key), DEFAULT_RULES["xp"][key])
    validation = rules["validation"]
    validation["min_successes"] = _int(validation.get("min_successes"), 2, 1)
    validation["min_distinct_requests"] = _int(validation.get("min_distinct_requests"), 2, 1)
    validation["min_reliability"] = min(1.0, max(0.0, _num(validation.get("min_reliability"), 0.67)))
    overrides = validation.get("overrides")
    validation["overrides"] = overrides if isinstance(overrides, dict) else {}
    activity = rules["activity"]
    for key in (
        "active_window_days", "new_agent_grace_days", "underused_after_days",
        "thin_activity_min_age_days", "thin_activity_max_missions", "recent_collaboration_days",
        "frequent_collaboration", "affinity_min_shared", "affinity_min_successes",
    ):
        activity[key] = _int(activity.get(key), DEFAULT_RULES["activity"][key])
    activity["affinity_min_quality"] = min(1.0, max(0.0, _num(activity.get("affinity_min_quality"), 0.67)))
    levels = rules.get("levels")
    if not isinstance(levels, list) or len(levels) < 2:
        rules["levels"] = copy.deepcopy(DEFAULT_RULES["levels"])
    else:
        clean = []
        for index, level in enumerate(levels):
            if not isinstance(level, dict):
                clean = copy.deepcopy(DEFAULT_RULES["levels"])
                break
            item = copy.deepcopy(level)
            item["level"] = int(item.get("level") or index + 1)
            item["label"] = str(item.get("label") or f"Niveau {index + 1}")
            for key in ("min_successes", "min_mastered_skills", "min_mastered_domains", "min_transmissible_methods"):
                if key in item:
                    item[key] = _int(item[key], 0)
            if "min_reliability" in item:
                item["min_reliability"] = min(1.0, max(0.0, _num(item["min_reliability"], 0.0)))
            clean.append(item)
        rules["levels"] = clean
    return rules


def load_rules(home: str | Path) -> tuple[dict[str, Any], str]:
    path = Path(home) / "equipe" / "regles.json"
    if not path.is_file():
        return copy.deepcopy(DEFAULT_RULES), "valeurs par défaut"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    return _normalise_rules(raw), str(path)


def load_prerequisites(home: str | Path) -> dict[str, dict[str, list[str]]]:
    """Read explicit prerequisites only, as ``{agent_id: {capability: [prerequisite]}}``."""
    path = Path(home) / "equipe" / "parcours.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(raw, dict) and isinstance(raw.get("parcours"), dict):
        raw = raw["parcours"]
    out: dict[str, dict[str, list[str]]] = {}
    if not isinstance(raw, dict):
        return out
    for agent_id, mapping in raw.items():
        if not isinstance(mapping, dict):
            continue
        values: dict[str, list[str]] = {}
        for capability, required in mapping.items():
            if isinstance(required, str):
                required = [required]
            if isinstance(required, (list, tuple)):
                clean = sorted({str(x).strip() for x in required if str(x).strip()})
                if clean:
                    values[str(capability).strip()] = clean
        if values:
            out[str(agent_id)] = values
    return out


def _clean_capability_names(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    return sorted({str(item).strip() for item in value if str(item).strip()})


def _capability_graph(
    source: Any, dependencies: dict[str, list[str]] | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Relire les capacités présentes et leurs dépendances déclarées.

    ``source`` accepte un mapping ``capacité -> fournisseurs`` (format historique), un mapping
    ``capacité -> {providers, dependencies}`` ou encore un registre portant ``.components`` (les
    manifestes sont alors lus directement : ``CapabilitySpec.dependencies``). Une dépendance n'est
    jamais devinée ici : le repli éventuel est appliqué par ``default_prerequisites_with_sources``.
    """
    providers: dict[str, list[str]] = {}
    declared: dict[str, list[str]] = {}

    def field(item: Any, key: str, default: Any = None) -> Any:
        if isinstance(item, dict):
            return item.get(key, default)
        return getattr(item, key, default)

    def add(capability: str, required: Any) -> None:
        clean = _clean_capability_names(required)
        if clean:
            declared[capability] = sorted(set(declared.get(capability, [])) | set(clean))

    def add_components(components: dict[str, Any]) -> None:
        for cid, manifest in components.items():
            for capability in field(manifest, "capabilities", []) or []:
                name = str(field(capability, "name", "") or "").strip()
                if not name:
                    continue
                providers.setdefault(name, []).append(str(cid))
                add(name, field(capability, "dependencies", []) or [])
        for name, values in providers.items():
            providers[name] = sorted(set(values))

    if source is not None and not isinstance(source, dict):
        components = getattr(source, "components", None)
        if isinstance(components, dict):
            add_components(components)
        else:
            list_capabilities = getattr(source, "capabilities", None)
            if callable(list_capabilities):
                raw = list_capabilities()
                if isinstance(raw, dict):
                    for name, value in raw.items():
                        key = str(name).strip()
                        if key:
                            providers[key] = _clean_capability_names(value)
    elif isinstance(source, dict):
        if source and all(
            (isinstance(value, dict) and "capabilities" in value)
            or (not isinstance(value, dict) and hasattr(value, "capabilities"))
            for value in source.values()
        ):
            add_components(source)
        else:
            for name, value in source.items():
                key = str(name).strip()
                if not key:
                    continue
                if isinstance(value, dict):
                    raw_providers = value.get("providers", value.get("components", []))
                    providers[key] = _clean_capability_names(raw_providers)
                    add(
                        key,
                        value.get("dependencies", value.get("prerequisites", value.get("requires", []))),
                    )
                else:
                    providers[key] = _clean_capability_names(value)

    if isinstance(dependencies, dict):
        for name, required in dependencies.items():
            key = str(name).strip()
            if key:
                add(key, required)
    return providers, declared


def default_prerequisites_with_sources(
    capability_providers: Any,
    capability_dependencies: dict[str, list[str]] | None = None,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Prérequis par défaut et leur source, déduits du registre réel puis du repli filtré.

    Seules les capacités présentes dans le registre et les dépendances qu'il porte sont retenues :
    une dépendance absente du registre est ignorée pour ne pas promettre un palier que cette Usine
    ne peut pas fournir. Si le registre ne déclare aucune dépendance exploitable pour une
    compétence avancée présente, l'enchaînement de repli est appliqué puis filtré sur les capacités
    présentes. La source vaut ``REGISTRY_PREREQUISITE_SOURCE`` ou ``FALLBACK_PREREQUISITE_SOURCE``.
    """
    providers, declared = _capability_graph(capability_providers, capability_dependencies)
    present = set(providers)
    out: dict[str, list[str]] = {}
    sources: dict[str, str] = {}
    for advanced in sorted(set(declared) | set(FALLBACK_SKILL_PREREQUISITES)):
        if advanced not in present:
            continue
        known = sorted({
            name for name in declared.get(advanced, []) if name in present and name != advanced
        })
        if known:
            out[advanced] = known
            sources[advanced] = REGISTRY_PREREQUISITE_SOURCE
            continue
        fallback = sorted({
            name for name in FALLBACK_SKILL_PREREQUISITES.get(advanced, [])
            if name in present and name != advanced
        })
        if fallback:
            out[advanced] = fallback
            sources[advanced] = FALLBACK_PREREQUISITE_SOURCE
    return out, sources


def default_prerequisites(
    capability_providers: Any,
    capability_dependencies: dict[str, list[str]] | None = None,
) -> dict[str, list[str]]:
    """Prérequis par défaut seuls, pour les appelants qui n'ont pas besoin de la source."""
    return default_prerequisites_with_sources(capability_providers, capability_dependencies)[0]


def _branch(capability: str) -> str:
    return capability.split(".", 1)[0] if "." in capability else "general"


def _branch_label(branch: str) -> str:
    return BRANCH_LABELS.get(branch, branch.replace("_", " ").capitalize())


def _capability_title(capability: str) -> str:
    return SKILL_TITLES.get(capability, capability.replace(".", " · "))


def _thresholds(capability: str, rules: dict[str, Any]) -> dict[str, Any]:
    base = rules["validation"]
    override = base.get("overrides", {}).get(capability, {})
    if not isinstance(override, dict):
        override = {}
    return {
        "min_successes": _int(override.get("min_successes"), base["min_successes"], 1),
        "min_distinct_requests": _int(override.get("min_distinct_requests"), base["min_distinct_requests"], 1),
        "min_reliability": min(1.0, max(0.0, _num(override.get("min_reliability"), base["min_reliability"]))),
    }


def _mission_xp(mission: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    xp_rules = rules["xp"]
    terms: list[dict[str, Any]] = []
    if not mission["success"]:
        return {
            "total": 0,
            "terms": [{"label": "Mission non réussie", "points": 0, "fact": "Aucun XP attribué sans résultat réussi."}],
        }
    criteria = min(mission["criteria_total"], xp_rules["max_criteria_counted"])
    methods = min(len(mission["method_ids_used"]), xp_rules["max_methods_counted"])
    all_criteria = mission["criteria_total"] > 0 and mission["criteria_satisfied"] >= mission["criteria_total"]
    terms.append({"label": "Mission réussie", "points": xp_rules["base_success"], "fact": "Critères complets, revue sans blocage."})
    if xp_rules["per_criterion"]:
        terms.append({
            "label": "Critères couverts", "points": criteria * xp_rules["per_criterion"],
            "fact": f"{criteria} critère(s) compté(s), plafond {xp_rules['max_criteria_counted']}.",
        })
    if xp_rules["per_method"]:
        terms.append({
            "label": "Méthodes mobilisées", "points": methods * xp_rules["per_method"],
            "fact": f"{len(mission['method_ids_used'])} méthode(s), plafond {xp_rules['max_methods_counted']}.",
        })
    if all_criteria and xp_rules["all_criteria_bonus"]:
        terms.append({"label": "Tous les critères explicites", "points": xp_rules["all_criteria_bonus"], "fact": "Aucun critère laissé de côté."})
    return {"total": sum(t["points"] for t in terms), "terms": terms}


def _level_metrics(successes: int, missions: int, mastered_skills: int, mastered_domains: int, transmissible: int) -> dict[str, Any]:
    reliability = successes / missions if missions else 0.0
    return {
        "successful_missions": successes,
        "reliability": round(reliability, 4),
        "mastered_skills": mastered_skills,
        "mastered_domains": mastered_domains,
        "transmissible_methods": transmissible,
    }


def _level_state(metrics: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    levels = sorted(rules["levels"], key=lambda item: int(item["level"]))
    reached = levels[0]
    for level in levels:
        if all(metrics.get(LEVEL_CRITERIA_LABELS[key][1], 0) >= threshold for key in LEVEL_CRITERIA_LABELS if (threshold := level.get(key)) is not None):
            reached = level
    next_level = next((level for level in levels if int(level["level"]) > int(reached["level"])), None)
    requirements: list[dict[str, Any]] = []
    percent = 100
    if next_level is not None:
        ratios = []
        for key, (label, metric, kind) in LEVEL_CRITERIA_LABELS.items():
            if key not in next_level:
                continue
            threshold = next_level[key]
            value = metrics.get(metric, 0)
            met = value >= threshold
            ratio = 1.0 if not threshold else min(1.0, float(value) / float(threshold))
            ratios.append(ratio)
            requirements.append({
                "key": key, "label": label, "metric": metric, "kind": kind,
                "value": value, "threshold": threshold, "met": met,
            })
        percent = int(round(100 * sum(ratios) / len(ratios))) if ratios else 100
    return {
        "number": int(reached["level"]),
        "label": str(reached["label"]),
        "next": {
            "number": int(next_level["level"]),
            "label": str(next_level["label"]),
            "requirements": requirements,
            "percent": percent,
        } if next_level else None,
        "basis": [
            {"label": "Missions réussies", "value": metrics["successful_missions"]},
            {"label": "Fiabilité observée", "value": metrics["reliability"], "kind": "ratio"},
            {"label": "Compétences maîtrisées", "value": metrics["mastered_skills"]},
            {"label": "Domaines maîtrisés", "value": metrics["mastered_domains"]},
            {"label": "Méthodes réutilisables", "value": metrics["transmissible_methods"]},
        ],
        "note": "Le niveau mesure la maturité opérationnelle par des faits observés ; l’XP cumule le travail réussi et ne fixe pas le niveau.",
    }


def _as_agent_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item)]
    return []


def _collect_context(
    home: str | Path, store: Any, *, capability_providers: dict[str, list[str]] | None,
) -> dict[str, Any]:
    profiles = agent_profiles.list_profiles(home)
    profile_by_id = {str(p["agent_id"]): p for p in profiles}
    histories = {agent_id: agent_profiles.history(home, agent_id) for agent_id in profile_by_id}
    tickets = {ticket.id: ticket for ticket in store.find(Ticket)}
    tasks_by_agent: dict[str, list[Task]] = {agent_id: [] for agent_id in profile_by_id}
    for task in store.find(Task):
        params = task.params if isinstance(task.params, dict) else {}
        for agent_id in _as_agent_ids(params.get("agent_id") or getattr(task, "agent_id", "")):
            if agent_id in tasks_by_agent:
                tasks_by_agent[agent_id].append(task)
    return {
        "home": Path(home), "providers": capability_providers, "profiles": profiles,
        "profile_by_id": profile_by_id, "histories": histories, "tickets": tickets,
        "tasks_by_agent": tasks_by_agent,
    }


def _normalised_missions(
    profile: dict[str, Any], tasks: list[Task], tickets: dict[str, Ticket],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_ticket: dict[str, dict[str, Any]] = {}
    for raw in profile.get("missions") or []:
        if not isinstance(raw, dict) or not raw.get("ticket_id"):
            continue
        preceding = by_ticket.get(str(raw["ticket_id"]))
        if preceding and str(preceding.get("recorded_at") or "") > str(raw.get("recorded_at") or ""):
            continue
        by_ticket[str(raw["ticket_id"])] = raw
    tasks_by_ticket: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        tasks_by_ticket.setdefault(task.ticket_id, []).append({
            "id": task.id, "title": task.title, "capability": task.capability,
            "status": str(task.status), "updated_at": _iso(_parse_dt(task.updated_at)),
        })
    missions: list[dict[str, Any]] = []
    for ticket_id, raw in by_ticket.items():
        ticket = tickets.get(ticket_id)
        mission_tasks = tasks_by_ticket.get(ticket_id, [])
        success = bool(raw.get("success"))
        mission_tasks_caps = sorted({str(task["capability"]) for task in mission_tasks})
        success_caps = sorted({str(task["capability"]) for task in mission_tasks if task["status"] == "succeeded"})
        request_key = str(getattr(ticket, "request_id", "") or ticket_id)
        recorded = _parse_dt(raw.get("recorded_at"))
        title = str(raw.get("title") or (ticket.title if ticket else ticket_id))
        mission = {
            "ticket_id": ticket_id,
            "title": title,
            "success": success,
            "recorded_at": _iso(recorded),
            "_recorded_at": recorded,
            "method_ids_used": [str(x) for x in raw.get("method_ids_used") or []],
            "criteria_satisfied": _int(raw.get("criteria_satisfied"), 0),
            "criteria_total": _int(raw.get("criteria_total"), 0),
            "review_blocks": _int(raw.get("review_blocks"), 0),
            "attribution": str(raw.get("attribution") or ""),
            "request_key": request_key,
            "capabilities": mission_tasks_caps,
            "successful_capabilities": success_caps,
            "tasks": mission_tasks,
            "request_id": request_key,
            "parent_id": str(getattr(ticket, "parent_id", "") or ""),
        }
        score = mission["criteria_total"] + len(mission["method_ids_used"])
        mission["complexity"] = "complexe" if score >= 6 else "structurée" if score >= 3 else "simple"
        mission["complexity_basis"] = "estimée : nombre de critères et de méthodes (information dérivée, pas une mesure externe)"
        mission["xp"] = _mission_xp(mission, DEFAULT_RULES)
        missions.append(mission)
    missions.sort(key=lambda item: (item["_recorded_at"] or datetime.min.replace(tzinfo=UTC), item["ticket_id"]))
    return missions, tasks_by_ticket


def _capability_evidence(missions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    evidence: dict[str, dict[str, Any]] = {}
    for mission in missions:
        for capability in mission["capabilities"]:
            item = evidence.setdefault(capability, {"attempts": [], "successes": []})
            attempt = {
                "ticket_id": mission["ticket_id"], "title": mission["title"],
                "request_key": mission["request_key"], "recorded_at": mission["recorded_at"],
                "success": bool(mission["success"] and capability in mission["successful_capabilities"]),
            }
            item["attempts"].append(attempt)
            if attempt["success"]:
                item["successes"].append(dict(attempt))
    return evidence


def _skill_nodes(
    profile: dict[str, Any], missions: list[dict[str, Any]], prerequisites: dict[str, list[str]],
    rules: dict[str, Any], defaults: dict[str, list[str]] | None = None,
    default_sources: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    declared = [str(x) for x in profile.get("required_capabilities") or []]
    gaps = [str(x) for x in profile.get("gaps") or []]
    evidence = _capability_evidence(missions)
    # ``gaps`` est un journal de manques en texte libre (par exemple « asset_missing:… ») :
    # ce n'est pas un catalogue de compétences. On ne crée un nœud que pour une capacité
    # réellement déclarée, attribuée dans une tâche ou citée comme prérequis.
    explicit = dict(prerequisites)
    initial = set(declared) | set(evidence) | set(explicit)
    for required in explicit.values():
        initial.update(required)
    # Les défauts ne s'activent que pour une compétence que cet agent exerce (déclarée, observée
    # ou déjà citée), et seulement si le registre porte le prérequis. Une déclaration explicite
    # remplace le défaut pour la compétence visée.
    effective = {key: list(value) for key, value in explicit.items()}
    effective_sources = {key: EXPLICIT_PREREQUISITE_SOURCE for key in explicit}
    queue = list(initial)
    seen: set[str] = set()
    while queue:
        capability = queue.pop()
        if capability in seen:
            continue
        seen.add(capability)
        if capability in explicit:
            continue
        required = list((defaults or {}).get(capability, []))
        if not required:
            continue
        effective[capability] = required
        effective_sources[capability] = (default_sources or {}).get(capability, "")
        for item in required:
            if item not in initial:
                initial.add(item)
            if item not in seen:
                queue.append(item)
    prerequisites = effective
    nodes: dict[str, dict[str, Any]] = {}

    def observed_state(capability: str) -> tuple[str, str, dict[str, Any]]:
        thresholds = _thresholds(capability, rules)
        item = evidence.get(capability, {"attempts": [], "successes": []})
        attempts = item["attempts"]
        successes = item["successes"]
        distinct_requests = len({entry["request_key"] for entry in successes})
        reliability = len(successes) / len(attempts) if attempts else 0.0
        mastery_ready = (
            len(successes) >= thresholds["min_successes"]
            and distinct_requests >= thresholds["min_distinct_requests"]
            and reliability >= thresholds["min_reliability"]
        )
        progress = 0
        if attempts:
            ratios = [
                min(1.0, len(successes) / thresholds["min_successes"]),
                min(1.0, distinct_requests / thresholds["min_distinct_requests"]),
                min(1.0, reliability / thresholds["min_reliability"]) if thresholds["min_reliability"] else 1.0,
            ]
            progress = int(round(100 * sum(ratios) / len(ratios)))
        if not attempts:
            state = "accessible"
            reason = "Manque identifié, aucun essai enregistré." if capability in gaps else "Accessible, aucune mission observée ne mobilise encore cette compétence."
        elif mastery_ready:
            state = MASTERED
            reason = (
                f"{len(successes)} mission(s) réussie(s) sur {distinct_requests} demande(s) distincte(s), "
                f"fiabilité {reliability:.0%} (seuil {thresholds['min_reliability']:.0%})."
            )
        elif len(successes) < thresholds["min_successes"]:
            state = "en_apprentissage"
            reason = f"{len(successes)}/{thresholds['min_successes']} mission(s) réussie(s) mobilisant cette compétence."
        else:
            state = "en_validation"
            missing = []
            if distinct_requests < thresholds["min_distinct_requests"]:
                missing.append(f"{distinct_requests}/{thresholds['min_distinct_requests']} demande(s) distincte(s)")
            if reliability < thresholds["min_reliability"]:
                missing.append(f"fiabilité {reliability:.0%} sous le seuil {thresholds['min_reliability']:.0%}")
            reason = "Les réussites existent, mais la validation exige encore : " + " ; ".join(missing or ["un cas différent"]) + "."
        return state, reason, {
            "attempts": len(attempts), "successes": len(successes),
            "distinct_requests": distinct_requests, "reliability": round(reliability, 4),
            "progress_percent": progress, "thresholds": thresholds,
            "attempt_ticket_ids": [entry["ticket_id"] for entry in attempts],
            "evidence": item,
        }

    visiting: set[str] = set()

    def build(capability: str) -> dict[str, Any]:
        if capability in nodes:
            return nodes[capability]
        if capability in visiting:
            missing = ["cycle de prérequis déclaré"]
            state, reason, stats = observed_state(capability)
            node = _skill_node(
                capability, state, "Prérequis cycliques : " + ", ".join(missing), stats,
                declared, gaps, prerequisites, rules, effective_sources,
            )
            node["missing_prerequisites"] = missing
            nodes[capability] = node
            return node
        visiting.add(capability)
        resolved = [build(required) for required in prerequisites.get(capability, [])]
        visiting.discard(capability)
        # Un cycle a pu poser ce nœud en « verrouillé » pendant la descente : on le conserve.
        if capability in nodes:
            return nodes[capability]
        missing = [item["capability"] for item in resolved if item["state"] != MASTERED]
        state, reason, stats = observed_state(capability)
        if missing:
            state = "verrouillee"
            reason = "Prérequis non maîtrisés : " + ", ".join(_capability_title(item) for item in missing) + "."
        node = _skill_node(
            capability, state, reason, stats, declared, gaps, prerequisites, rules,
            effective_sources,
        )
        node["missing_prerequisites"] = missing
        node["prerequisites"] = list(prerequisites.get(capability, []))
        nodes[capability] = node
        return node

    for capability in sorted(initial, key=lambda item: (_branch_label(_branch(item)), item)):
        build(capability)
    ordered = sorted(nodes.values(), key=lambda item: (item["branch_label"], item["title"]))
    edges = [
        {"from": prerequisite, "to": capability, "kind": "prerequis"}
        for capability, required in prerequisites.items() if capability in nodes
        for prerequisite in required if prerequisite in nodes
    ]
    return ordered, edges


def _skill_node(
    capability: str, state: str, reason: str, stats: dict[str, Any], declared: list[str], gaps: list[str],
    prerequisites: dict[str, list[str]], rules: dict[str, Any],
    prerequisite_sources: dict[str, str] | None = None,
) -> dict[str, Any]:
    branch = _branch(capability)
    required = list(prerequisites.get(capability, []))
    return {
        "capability": capability, "title": _capability_title(capability),
        "branch": branch, "branch_label": _branch_label(branch),
        "state": state, "state_label": SKILL_STATE_LABELS[state], "reason": reason,
        "declared": capability in declared, "gap": capability in gaps,
        "prerequisites": required, "missing_prerequisites": [],
        "prerequisites_source": (prerequisite_sources or {}).get(capability, "") if required else "",
        **stats, "thresholds": _thresholds(capability, rules),
    }


def _method_summary(profile: dict[str, Any]) -> dict[str, Any]:
    methods = []
    for method in profile.get("methods") or []:
        status = str(method.get("status") or "hypothesis")
        methods.append({
            "id": str(method.get("method_id") or method.get("claim_id") or ""),
            "claim_id": str(method.get("claim_id") or ""),
            "title": str(method.get("title") or method.get("method_id") or "Méthode"),
            "summary": str(method.get("summary") or ""),
            "conditions": [str(x) for x in method.get("conditions") or []],
            "status": status, "status_label": METHOD_STATUS_LABELS.get(status, status),
            "evidence_count": len(method.get("evidence") or []),
            "credited_count": sum(1 for e in method.get("evidence") or [] if e.get("credited", e.get("success")) and e.get("success")),
            "evidence": [
                {"ticket_id": str(e.get("ticket_id") or ""), "success": bool(e.get("success")),
                 "credited": bool(e.get("credited", e.get("success"))), "recorded_at": str(e.get("recorded_at") or "")}
                for e in method.get("evidence") or []
            ],
            "last_used_at": str(method.get("last_used_at") or "") or None,
            "source_ticket_id": str(method.get("source_ticket_id") or ""),
        })
    return {
        "methods": methods,
        "trusted_count": sum(1 for item in methods if item["status"] in TRUSTED_METHODS),
        "transmissible_count": sum(1 for item in methods if item["status"] == "reusable"),
        "contested_count": sum(1 for item in methods if item["status"] == "contested"),
    }


def _current_mission(agent_id: str, tasks: list[Task], tickets: dict[str, Ticket]) -> dict[str, Any] | None:
    open_states = {"pending", "ready", "running", "waiting_decision"}
    final_tickets = {"done", "failed", "cancelled", "interrupted"}
    active = []
    for task in tasks:
        ticket = tickets.get(task.ticket_id)
        if str(task.status) not in open_states or ticket is None or str(ticket.status) in final_tickets:
            continue
        active.append((task, ticket))
    if not active:
        return None
    grouped: dict[str, dict[str, Any]] = {}
    for task, ticket in active:
        row = grouped.setdefault(ticket.id, {
            "ticket_id": ticket.id, "title": ticket.title, "status": str(ticket.status),
            "task_titles": [], "capabilities": set(), "states": [], "updated_at": None,
            "priority": ticket.priority, "_running": False,
        })
        row["task_titles"].append(task.title)
        row["capabilities"].add(task.capability)
        row["states"].append(str(task.status))
        row["_running"] = row["_running"] or str(task.status) == "running"
        stamp = _parse_dt(task.updated_at)
        if stamp and (row["updated_at"] is None or stamp > row["updated_at"]):
            row["updated_at"] = stamp
    choice = sorted(grouped.values(), key=lambda row: (not row["_running"], -(row["updated_at"] or datetime.min.replace(tzinfo=UTC)).timestamp(), row["priority"]))[0]
    choice["capabilities"] = sorted(choice["capabilities"])
    choice["state"] = "running" if "running" in choice["states"] else choice["states"][0]
    choice["updated_at"] = _iso(choice["updated_at"])
    choice.pop("_running", None)
    return choice


def _provider_info(capability: str, providers: dict[str, list[str]] | None) -> dict[str, Any]:
    if providers is None:
        return {"state": "inconnu", "count": None, "providers": []}
    names = list(dict.fromkeys(str(x) for x in (providers.get(capability) or [])))
    return {"state": "disponible" if names else "a_couvrir", "count": len(names), "providers": names[:8]}


def _mentor_for(agent: dict[str, Any], capability: str, agents: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = []
    for other in agents:
        if other["agent_id"] == agent["agent_id"]:
            continue
        skill = next((item for item in other["skills"] if item["capability"] == capability), None)
        if skill and skill["state"] == MASTERED:
            candidates.append(other)
    if not candidates:
        return None
    candidates.sort(key=lambda other: (-other["reliability"], -other["successful_missions"], other["agent_id"]))
    other = candidates[0]
    return {
        "agent_id": other["agent_id"], "name": other["name"],
        "why": f"Il/elle maîtrise déjà « {_capability_title(capability)} » avec une fiabilité observée de {other['reliability']:.0%}.",
    }


def _mission_suggestion(
    agent: dict[str, Any], capability: str, providers: dict[str, list[str]] | None,
    missions: list[dict[str, Any]],
) -> dict[str, Any]:
    provider = _provider_info(capability, providers)
    observed = [mission for mission in reversed(missions) if capability in mission["capabilities"]]
    example = next((mission["title"] for mission in observed if mission["title"]), "")
    label = _capability_title(capability)
    if provider["state"] == "disponible":
        text = f"Confier à {agent['name']} une mission mobilisant « {label} », sur un cas différent de ceux déjà observés."
        availability = "Le registre connaît au moins un fournisseur pour cette capacité."
    elif provider["state"] == "a_couvrir":
        text = f"Avant de solliciter {agent['name']}, créer ou connecter une mission mobilisant « {label} » : aucun fournisseur n’est disponible dans le registre."
        availability = "Capacité réelle mais non couverte par un fournisseur actif : la mission doit d’abord être rendue exécutable."
    else:
        text = f"Confier à {agent['name']} une mission mobilisant « {label} », sur un cas différent de ceux déjà observés."
        availability = "La disponibilité des fournisseurs n’a pas été vérifiée dans cette lecture."
    return {
        "text": text, "capability": capability, "providers": provider,
        "available": provider["state"] != "a_couvrir",
        "example_task": example or None, "availability": availability,
    }


def _make_recommendation(
    kind: str, priority: int, title: str, why: str, agent: dict[str, Any], capability: str,
    agents: list[dict[str, Any]], providers: dict[str, list[str]] | None, missions: list[dict[str, Any]],
    rules: dict[str, Any],
) -> dict[str, Any]:
    thresholds = _thresholds(capability, rules)
    suggestion = _mission_suggestion(agent, capability, providers, missions)
    suggestion["mentor"] = _mentor_for(agent, capability, agents)
    skill = next((item for item in agent["skills"] if item["capability"] == capability), None)
    validation = {
        "min_successes": thresholds["min_successes"],
        "min_distinct_requests": thresholds["min_distinct_requests"],
        "min_reliability": thresholds["min_reliability"],
    }
    return {
        "id": f"{agent['agent_id']}:{kind}:{capability}",
        "kind": kind, "priority": priority, "title": title, "why": why,
        "agent_id": agent["agent_id"], "agent_name": agent["name"], "capability": capability,
        "capability_title": _capability_title(capability),
        "current": {
            "state": skill["state"] if skill else "accessible",
            "successes": skill["successes"] if skill else 0,
            "distinct_requests": skill["distinct_requests"] if skill else 0,
            "reliability": skill["reliability"] if skill else 0.0,
        },
        "mission": suggestion, "validation": validation,
        "quest": {
            "title": f"Valider « {_capability_title(capability)} » sur de nouveaux cas",
            "capability": capability, "target_successes": thresholds["min_successes"],
            "target_distinct_requests": thresholds["min_distinct_requests"],
            "min_reliability": thresholds["min_reliability"],
        },
    }


def _advisor(
    agent: dict[str, Any], agents: list[dict[str, Any]], missions: list[dict[str, Any]],
    providers: dict[str, list[str]] | None, rules: dict[str, Any],
) -> dict[str, Any]:
    programs: list[dict[str, Any]] = []
    usable = [skill for skill in agent["skills"] if skill["state"] in (MASTERED, "en_validation", "en_apprentissage")]
    if agent["team_status"] == "sous_utilise":
        target = sorted(
            [skill for skill in usable if skill["state"] == MASTERED]
            or [skill for skill in agent["skills"] if skill["state"] == "accessible"],
            key=lambda skill: (skill["state"] != MASTERED, -skill["successes"], skill["capability"]),
        )
        if target:
            skill = target[0]
            programs.append(_make_recommendation(
                "remettre_en_activite", 0, f"Remettre {agent['name']} en activité",
                agent["status_reason"], agent, skill["capability"], agents, providers, missions, rules,
            ))
    for skill in agent["skills"]:
        capability = skill["capability"]
        if skill["state"] == "verrouillee" and skill["missing_prerequisites"]:
            prerequisite = skill["missing_prerequisites"][0]
            pre_skill = next((item for item in agent["skills"] if item["capability"] == prerequisite), None)
            if pre_skill:
                programs.append(_make_recommendation(
                    "deblocage", 1, f"Débloquer « {skill['title']} »",
                    f"Le prérequis « {_capability_title(prerequisite)} » n’est pas maîtrisé. Commencer par ce palier.",
                    agent, prerequisite, agents, providers, missions, rules,
                ))
        elif skill["state"] == "en_validation":
            programs.append(_make_recommendation(
                "validation", 1, f"Confirmer la maîtrise de « {skill['title']} »",
                skill["reason"], agent, capability, agents, providers, missions, rules,
            ))
        elif skill["state"] == "en_apprentissage":
            programs.append(_make_recommendation(
                "apprentissage", 2, f"Développer « {skill['title']} »",
                skill["reason"], agent, capability, agents, providers, missions, rules,
            ))
        elif skill["state"] == "accessible" and skill["gap"]:
            programs.append(_make_recommendation(
                "manque", 2, f"Ouvrir le manque « {skill['title']} »",
                "Ce manque est déclaré dans la fiche de l’agent et n’a encore aucune mission d’apprentissage observée.",
                agent, capability, agents, providers, missions, rules,
            ))
        elif skill["state"] == "accessible" and skill["declared"] and len(programs) < 4:
            programs.append(_make_recommendation(
                "decouverte", 3, f"Explorer « {skill['title']} »",
                "Capacité déclarée pour le métier, encore sans mission observée.", agent, capability,
                agents, providers, missions, rules,
            ))
    # Une réussite sur une compétence non encore validée passe avant une découverte.
    programs.sort(key=lambda item: (item["priority"], -item["current"]["successes"], item["capability"]))
    seen_caps: set[str] = set()
    distinct: list[dict[str, Any]] = []
    for item in programs:
        if item["capability"] in seen_caps:
            continue
        seen_caps.add(item["capability"])
        distinct.append(item)
    programs = distinct[:4]
    if not programs:
        programs = [{
            "id": f"{agent['agent_id']}:observer", "kind": "observer", "priority": 4,
            "title": "Observer avant de recommander", "why": "La fiche ne contient encore ni manque déclaré ni pratique exploitable.",
            "agent_id": agent["agent_id"], "agent_name": agent["name"], "capability": "",
            "capability_title": "", "mission": None, "quest": None, "validation": None,
            "current": None,
        }]
    return {
        "programs": programs,
        "summary": (
            f"{len(programs)} action(s) prioritaire(s), calculées à partir des preuves de la fiche et des missions observées."
            if programs else "Aucune action recommandable pour l’instant."
        ),
        "sources": ["compétences et manques de la fiche", "missions réussies et échouées", "capacités des tâches attribuées", "registre des fournisseurs"],
    }


def _compute_agent(
    profile: dict[str, Any], history: list[dict[str, Any]], tasks: list[Task], tickets: dict[str, Ticket],
    all_profiles: list[dict[str, Any]], rules: dict[str, Any], prerequisites: dict[str, list[str]],
    now: datetime, defaults: dict[str, list[str]] | None = None,
    default_sources: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    agent_id = str(profile["agent_id"])
    missions, _tasks_by_ticket = _normalised_missions(profile, tasks, tickets)
    for mission in missions:
        mission["xp"] = _mission_xp(mission, rules)
    xp_total = sum(mission["xp"]["total"] for mission in missions)
    xp_ledger = [
        {
            "ticket_id": mission["ticket_id"], "title": mission["title"], "success": mission["success"],
            "recorded_at": mission["recorded_at"], "xp": mission["xp"]["total"], "terms": mission["xp"]["terms"],
            "criteria_satisfied": mission["criteria_satisfied"], "criteria_total": mission["criteria_total"],
            "methods_used": len(mission["method_ids_used"]), "complexity": mission["complexity"],
            "complexity_basis": mission["complexity_basis"],
        }
        for mission in missions
    ]
    successes = sum(1 for mission in missions if mission["success"])
    failures = len(missions) - successes
    reliability = successes / len(missions) if missions else 0.0
    skills, edges = _skill_nodes(profile, missions, prerequisites, rules, defaults, default_sources)
    mastered = [skill for skill in skills if skill["state"] == MASTERED]
    mastered_domains = len({skill["branch"] for skill in mastered})
    methods = _method_summary(profile)
    current_ticket = _current_mission(agent_id, tasks, tickets)
    latest_mission = missions[-1] if missions else None
    last_activity = latest_mission["_recorded_at"] if latest_mission else None
    last_activity_days = _days_since(last_activity, now)
    current_updated = _parse_dt(current_ticket.get("updated_at")) if current_ticket else None
    if current_updated and (last_activity is None or current_updated > last_activity):
        last_activity = current_updated
        last_activity_days = _days_since(last_activity, now)
    created_at = _parse_dt(profile.get("created_at")) or (_parse_dt(history[0].get("created_at")) if history else None)
    age_days = _days_since(created_at, now) or 0
    activity = rules["activity"]
    status_reason = ""
    if current_ticket:
        team_status = "actif"
        status_reason = f"Mission en cours : « {current_ticket['title']} »."
    else:
        inactive_for = last_activity_days if last_activity_days is not None else age_days
        if age_days >= activity["new_agent_grace_days"] and latest_mission is None:
            team_status, status_reason = "sous_utilise", f"Aucune mission observée depuis la création de la fiche il y a {age_days} j (grâce : {activity['new_agent_grace_days']} j)."
        elif last_activity_days is not None and last_activity_days >= activity["underused_after_days"]:
            team_status, status_reason = "sous_utilise", f"Dernière activité il y a {last_activity_days} j (seuil : {activity['underused_after_days']} j)."
        elif (
            len(missions) <= activity["thin_activity_max_missions"]
            and age_days >= activity["thin_activity_min_age_days"]
        ):
            team_status, status_reason = "sous_utilise", f"{len(missions)} mission(s) observée(s) en {age_days} j : les compétences restent peu exploitées."
        else:
            team_status = "disponible"
            status_reason = (
                f"Disponible : dernière activité il y a {inactive_for} j."
                if last_activity is not None else f"Disponible : fiche créée il y a {age_days} j, aucune mission observée."
            )
    if current_ticket:
        state = "en_mission"
    elif latest_mission and not latest_mission["success"]:
        state = "en_difficulte"
    elif latest_mission is None:
        state = "inactif" if age_days >= activity["new_agent_grace_days"] else "disponible"
    elif team_status == "sous_utilise":
        state = "en_attente"
    else:
        state = "disponible"
    metrics = _level_metrics(successes, len(missions), len(mastered), mastered_domains, methods["transmissible_count"])
    level = _level_state(metrics, rules)
    strengths = [
        {"label": skill["title"], "why": skill["reason"], "capability": skill["capability"]}
        for skill in sorted(mastered, key=lambda item: (-item["successes"], item["capability"]))[:4]
    ]
    strengths += [
        {"label": method["title"], "why": f"Méthode {method['status_label'].lower()} avec {method['credited_count']} preuve(s) créditée(s).", "method_id": method["id"]}
        for method in methods["methods"] if method["status"] in TRUSTED_METHODS
    ][:2]
    weaknesses = [
        {"label": skill["title"], "why": skill["reason"], "capability": skill["capability"], "state": skill["state"]}
        for skill in skills if skill["state"] in ("en_validation", "verrouillee", "en_apprentissage") or skill["gap"]
    ][:4]
    if failures:
        weaknesses.append({"label": "Missions non réussies", "why": f"{failures} mission(s) non réussie(s) sur {len(missions)} : consulter l’historique avant de conclure.", "ticket_id": latest_mission["ticket_id"] if latest_mission and not latest_mission["success"] else None})
    top_skills = sorted(
        skills,
        key=lambda item: (
            {MASTERED: 0, "en_validation": 1, "en_apprentissage": 2, "verrouillee": 4, "accessible": 3}.get(item["state"], 5),
            -item["successes"], item["title"],
        ),
    )[:4]
    specialties = [str(x) for x in profile.get("specialties") or []]
    if not specialties:
        specialties = sorted({skill["branch_label"] for skill in mastered})[:2]
    # Le statut de la fiche demeure une information de méthode, jamais un niveau.
    profile_status = str(profile.get("status") or "hypothesis")
    public_missions = [{key: value for key, value in mission.items() if not key.startswith("_")} for mission in missions]
    agent = {
        "agent_id": agent_id, "name": str((profile.get("profession") or {}).get("title") or agent_id),
        "role": str((profile.get("profession") or {}).get("title") or agent_id),
        "profession_id": str((profile.get("profession") or {}).get("id") or ""),
        "mandate": str((profile.get("profession") or {}).get("mandate") or ""),
        "specialties": specialties, "required_capabilities": [str(x) for x in profile.get("required_capabilities") or []],
        "gaps": [str(x) for x in profile.get("gaps") or []],
        "created_at": _iso(_parse_dt(profile.get("created_at"))), "updated_at": _iso(_parse_dt(profile.get("updated_at"))),
        "age_days": age_days, "revision": profile.get("revision"),
        "profile_status": profile_status, "profile_status_label": METHOD_STATUS_LABELS.get(profile_status, profile_status),
        "team_status": team_status, "team_status_label": TEAM_STATUS_LABELS[team_status], "status_reason": status_reason,
        "state": state, "state_label": STATE_LABELS[state],
        "current_mission": current_ticket, "last_activity_at": _iso(last_activity), "days_since_activity": last_activity_days,
        "last_mission": {key: value for key, value in latest_mission.items() if not key.startswith("_")} if latest_mission else None,
        "mission_count": len(missions), "successful_missions": successes, "failed_missions": failures,
        "reliability": round(reliability, 4), "reliability_sample": len(missions) >= 3,
        "xp": xp_total, "xp_ledger": xp_ledger, "level": level,
        "skills": skills, "skill_tree": {"edges": edges, "branches": []},
        "skills_summary": {"total": len(skills), "mastered": len(mastered), "in_validation": sum(1 for s in skills if s["state"] == "en_validation"), "in_progress": sum(1 for s in skills if s["state"] == "en_apprentissage"), "accessible": sum(1 for s in skills if s["state"] == "accessible"), "locked": sum(1 for s in skills if s["state"] == "verrouillee")},
        "mastered_skills": len(mastered), "mastered_domains": mastered_domains,
        "methods": methods["methods"], "method_counts": {key: methods[key] for key in ("trusted_count", "transmissible_count", "contested_count")},
        "top_skills": [skill["capability"] for skill in top_skills],
        "strengths": strengths, "weaknesses": weaknesses, "missions": public_missions,
        "recent_missions": public_missions[-4:][::-1],
        "traits": [
            f"Spécialités déclarées : {', '.join(specialties)}." if specialties else "Aucune spécialité déclarée.",
            f"Profil de méthode : {METHOD_STATUS_LABELS.get(profile_status, profile_status)} (information de fiche, distincte du niveau).",
        ],
    }
    branches: dict[str, dict[str, Any]] = {}
    for skill in skills:
        branch = branches.setdefault(skill["branch"], {
            "id": skill["branch"], "label": skill["branch_label"], "nodes": [], "mastered": 0, "total": 0,
        })
        branch["nodes"].append(skill["capability"])
        branch["total"] += 1
        branch["mastered"] += int(skill["state"] == MASTERED)
    for branch in branches.values():
        branch["state"] = "maitrisee" if branch["total"] and branch["mastered"] == branch["total"] else "en_cours"
    agent["skill_tree"]["branches"] = [branches[key] for key in sorted(branches)]
    advice = _advisor(agent, [], missions, None, rules)  # rempli après la construction de tous les agents
    context = {
        "profile": profile, "history": history, "missions": missions, "advice": advice,
        "all_profiles": all_profiles, "tasks_by_ticket": _tasks_by_ticket,
    }
    return agent, context


def _relation(
    a: dict[str, Any], b: dict[str, Any], ctx: dict[str, Any], rules: dict[str, Any], now: datetime,
) -> dict[str, Any]:
    is_a_first = a["agent_id"] < b["agent_id"]
    left, right = (a, b) if is_a_first else (b, a)
    left_ctx, right_ctx = ctx[left["agent_id"]], ctx[right["agent_id"]]
    left_missions = {mission["ticket_id"]: mission for mission in left_ctx["missions"]}
    right_missions = {mission["ticket_id"]: mission for mission in right_ctx["missions"]}
    shared_ids = sorted(set(left_missions) & set(right_missions))
    shared = []
    for ticket_id in shared_ids:
        lm, rm = left_missions[ticket_id], right_missions[ticket_id]
        success = bool(lm["success"] and rm["success"])
        latest = max(
            [stamp for stamp in (lm["_recorded_at"], rm["_recorded_at"]) if stamp is not None],
            default=None,
        )
        shared.append({
            "ticket_id": ticket_id, "title": lm["title"] or rm["title"], "success": success,
            "left_success": lm["success"], "right_success": rm["success"], "recorded_at": _iso(latest),
            "capabilities": sorted(set(lm["capabilities"]) & set(rm["capabilities"])),
            "capabilities_any": sorted(set(lm["capabilities"]) | set(rm["capabilities"])),
            "method_ids_left": lm["method_ids_used"], "method_ids_right": rm["method_ids_used"],
        })
    shared.sort(key=lambda item: item["recorded_at"] or "", reverse=True)
    success_count = sum(1 for item in shared if item["success"])
    quality = success_count / len(shared) if shared else 0.0
    last_shared = max((_parse_dt(item["recorded_at"]) for item in shared), default=None)
    activity = rules["activity"]
    left_mastered = {skill["capability"] for skill in left["skills"] if skill["state"] == MASTERED}
    right_mastered = {skill["capability"] for skill in right["skills"] if skill["state"] == MASTERED}
    left_only = sorted(left_mastered - right_mastered)
    right_only = sorted(right_mastered - left_mastered)
    types = []
    if shared:
        types.append("collaboration")
    if len(shared) >= activity["affinity_min_shared"] and success_count >= activity["affinity_min_successes"] and quality >= activity["affinity_min_quality"]:
        types.append("affinite")
    if left_only and right_only:
        types.append("complementarite")
    if last_shared and (now - last_shared).days <= activity["recent_collaboration_days"]:
        types.append("recente")
    frequency = "aucune"
    if shared:
        frequency = "frequente" if len(shared) >= activity["frequent_collaboration"] else "reguliere" if len(shared) >= 2 else "ponctuelle"
    types_labels = {
        "collaboration": "Collaboration observée", "affinite": "Affinité opérationnelle",
        "complementarite": "Complémentarité", "recente": "Collaboration récente",
    }
    return {
        "id": f"{left['agent_id']}::{right['agent_id']}", "a": left["agent_id"], "b": right["agent_id"],
        "a_name": left["name"], "b_name": right["name"], "types": types,
        "types_labels": [types_labels[item] for item in types], "shared_count": len(shared),
        "success_count": success_count, "quality": round(quality, 4), "last_shared_at": _iso(last_shared),
        "frequency": frequency, "width": min(5, 1 + len(shared)) if shared else 1,
        "a_mastered_only": left_only, "b_mastered_only": right_only,
        "a_only": left_only, "b_only": right_only,
        "interpretation": (
            f"{len(shared)} mission(s) commune(s), {success_count} réussie(s) ensemble ({quality:.0%}). "
            "La fréquence et la qualité sont deux mesures distinctes."
            if shared else "Aucune mission commune enregistrée ; la complémentarité porte sur ce que chacun maîtrise déjà."
        ),
        "_shared": shared,
    }


def _capability_for_new_work(agent: dict[str, Any]) -> str | None:
    candidates = [skill for skill in agent["skills"] if skill["state"] in (MASTERED, "en_validation", "accessible")]
    if not candidates:
        return None
    candidates.sort(key=lambda skill: (
        {MASTERED: 0, "en_validation": 1, "accessible": 2}.get(skill["state"], 3),
        skill["successes"], skill["capability"],
    ))
    return candidates[0]["capability"]


def _build_events(
    agents: list[dict[str, Any]], contexts: dict[str, dict[str, Any]], relations: list[dict[str, Any]],
    rules: dict[str, Any], now: datetime,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for agent in agents:
        agent_id = agent["agent_id"]
        context = contexts[agent_id]
        created = _parse_dt(context["profile"].get("created_at"))
        events.append({
            "id": f"created:{agent_id}", "at": _iso(created), "type": "recrutement", "tone": "info",
            "agent_ids": [agent_id], "title": f"{agent['name']} rejoint l’équipe",
            "detail": "Fiche professionnelle initiale créée ; aucune maîtrise n’est déclarée d’office.",
            "ticket_id": None, "capability": None,
        })
        for mission in context["missions"]:
            executed = mission["xp"]["total"]
            events.append({
                "id": f"mission:{agent_id}:{mission['ticket_id']}", "at": mission["recorded_at"],
                "type": "mission_reussie" if mission["success"] else "mission_echouee",
                "tone": "ok" if mission["success"] else "warn", "agent_ids": [agent_id],
                "title": f"Mission {'réussie' if mission['success'] else 'non réussie'} : {mission['title']}",
                "detail": (
                    f"{executed} XP attribués pour cette mission (critères et méthodes comptés)."
                    if mission["success"] else "Aucun XP attribué. L’échec reste dans l’historique et peut être analysé."
                ),
                "ticket_id": mission["ticket_id"], "capability": None,
            })
        history = context["history"]
        for revision in history[1:]:
            change = revision.get("change") or {}
            for promoted in change.get("promoted") or []:
                title = str(promoted.get("title") or promoted.get("claim_id") or "Méthode")
                method = next((item for item in revision.get("methods") or [] if item.get("method_id") == promoted.get("method_id") or item.get("claim_id") == promoted.get("claim_id")), {})
                title = str(method.get("title") or title)
                target = str(promoted.get("to") or "")
                tone = "warn" if target == "contested" else "ok" if target in TRUSTED_METHODS else "info"
                verb = "rendue réutilisable" if target == "reusable" else "validée" if target == "validated" else "contestée" if target == "contested" else "expérimentée"
                events.append({
                    "id": f"method:{agent_id}:{revision.get('revision')}:{promoted.get('claim_id')}",
                    "at": revision.get("updated_at"), "type": "methode_" + target, "tone": tone,
                    "agent_ids": [agent_id], "title": f"Méthode {verb} : {title}",
                    "detail": f"Statut de preuve : {METHOD_STATUS_LABELS.get(str(promoted.get('from')), promoted.get('from'))} → {METHOD_STATUS_LABELS.get(target, target)}.",
                    "ticket_id": change.get("ticket_id"), "capability": None,
                })
        for skill in agent["skills"]:
            if skill["state"] != MASTERED:
                continue
            successes = skill["evidence"]["successes"]
            thresholds = skill["thresholds"]
            moment = None
            for index in range(thresholds["min_successes"] - 1, len(successes)):
                subset = successes[:index + 1]
                distinct = len({item["request_key"] for item in subset})
                cutoff = _parse_dt(subset[-1]["recorded_at"])
                attempts_until = [
                    mission for mission in context["missions"]
                    if skill["capability"] in mission["capabilities"]
                    and mission["_recorded_at"] is not None and cutoff is not None and mission["_recorded_at"] <= cutoff
                ]
                reliability = len(subset) / len(attempts_until) if attempts_until else 0
                if distinct >= thresholds["min_distinct_requests"] and reliability >= thresholds["min_reliability"]:
                    moment = cutoff
                    break
            events.append({
                "id": f"mastery:{agent_id}:{skill['capability']}", "at": _iso(moment or _parse_dt(successes[-1]["recorded_at"])),
                "type": "competence_maitrisee", "tone": "ok", "agent_ids": [agent_id],
                "title": f"Compétence maîtrisée : {skill['title']}",
                "detail": skill["reason"], "ticket_id": successes[-1]["ticket_id"], "capability": skill["capability"],
            })
        if agent["team_status"] == "sous_utilise":
            events.append({
                "id": f"underused:{agent_id}", "at": _iso(now), "type": "sous_utilisation", "tone": "warn",
                "agent_ids": [agent_id], "title": f"Sous-utilisation détectée : {agent['name']}",
                "detail": agent["status_reason"], "ticket_id": None, "capability": _capability_for_new_work(agent),
            })
    for relation in relations:
        shared = relation["_shared"]
        successes = sorted([item for item in shared if item["success"]], key=lambda item: item["recorded_at"] or "")
        if "affinite" in relation["types"] and len(successes) >= rules["activity"]["affinity_min_successes"]:
            moment = _parse_dt(successes[rules["activity"]["affinity_min_successes"] - 1]["recorded_at"])
            events.append({
                "id": f"affinity:{relation['id']}", "at": _iso(moment), "type": "affinite_confirmee", "tone": "ok",
                "agent_ids": [relation["a"], relation["b"]], "title": f"Affinité opérationnelle confirmée : {relation['a_name']} + {relation['b_name']}",
                "detail": relation["interpretation"], "ticket_id": successes[rules["activity"]["affinity_min_successes"] - 1]["ticket_id"],
                "capability": None,
            })
    events.sort(key=lambda item: (item["at"] or "", item["id"]), reverse=True)
    return events


def _game_master(agents: list[dict[str, Any]], rules: dict[str, Any]) -> dict[str, Any]:
    recommendations: list[dict[str, Any]] = []
    for agent in agents:
        for program in (agent.get("advisor") or {}).get("programs") or []:
            if program.get("mission") is None:
                continue
            recommendations.append({
                "id": program["id"], "priority": program["priority"], "kind": program["kind"],
                "agent_id": agent["agent_id"], "agent_name": agent["name"], "title": program["title"],
                "why": program["why"], "capability": program["capability"],
                "capability_title": program["capability_title"], "mission": program["mission"],
                "quest": program["quest"],
            })
    recommendations.sort(key=lambda item: (item["priority"], item["agent_name"], item["capability"]))
    underused = [agent for agent in agents if agent["team_status"] == "sous_utilise"]
    in_validation = [
        f"{agent['name']} — {skill['title']}" for agent in agents for skill in agent["skills"] if skill["state"] == "en_validation"
    ]
    return {
        "mode": "deterministe", "label": "Conseiller d’équipe",
        "summary": (
            f"{len(agents)} agent(s) suivi(s) ; {len(underused)} sous-utilisé(s) ; "
            f"{len(in_validation)} compétence(s) en validation ; {len(recommendations)} action(s) proposée(s)."
        ),
        "signals": {
            "underused": [{"agent_id": agent["agent_id"], "name": agent["name"], "reason": agent["status_reason"]} for agent in underused],
            "in_validation": in_validation,
            "gaps": [{"agent_id": agent["agent_id"], "name": agent["name"], "gaps": agent["gaps"]} for agent in agents if agent["gaps"]],
        },
        "recommendations": recommendations[:10],
        "limits": [
            "Aucun modèle n’est appelé : les recommandations sont des règles déterministes sur les données de l’Usine.",
            "Le mentorat et la dépendance opérationnelle ne sont pas déduits sans déclaration explicite.",
            "Une capacité sans fournisseur disponible est signalée à couvrir, pas présentée comme une mission exécutable.",
        ],
    }


def _quests_file(home: str | Path) -> Path:
    return Path(home) / "equipe" / "quetes.json"


def _read_quests(home: str | Path) -> list[dict[str, Any]]:
    path = _quests_file(home)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = payload.get("items") if isinstance(payload, dict) else payload
    return [copy.deepcopy(item) for item in items or [] if isinstance(item, dict) and item.get("id")]


def _write_quests(home: str | Path, items: list[dict[str, Any]]) -> None:
    path = _quests_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"schema": QS_SCHEMA, "items": items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _quest_progress(stored: dict[str, Any], agent: dict[str, Any], now: datetime) -> dict[str, Any]:
    skill = next((item for item in agent["skills"] if item["capability"] == stored.get("capability")), None)
    if skill is None or skill["state"] == "verrouillee":
        return {
            "status": "abandonnee" if stored.get("status") == "abandonnee" else "indisponible",
            "reason": "La compétence n’est plus accessible dans la fiche actuelle.",
            "successes": 0, "distinct_requests": 0, "reliability": 0.0, "percent": 0,
            "targets": {"successes": stored.get("target_successes", 1), "distinct_requests": stored.get("target_distinct_requests", 1), "reliability": stored.get("min_reliability", 0.67)},
        }
    baseline = set(stored.get("baseline_ticket_ids") or [])
    baseline_requests = set(stored.get("baseline_requests") or [])
    new_attempts = [entry for entry in skill["evidence"]["attempts"] if entry["ticket_id"] not in baseline]
    new_successes = [entry for entry in new_attempts if entry["success"]]
    distinct_requests = len({entry["request_key"] for entry in new_successes} - baseline_requests)
    reliability = len(new_successes) / len(new_attempts) if new_attempts else 0.0
    targets = {
        "successes": _int(stored.get("target_successes"), skill["thresholds"]["min_successes"], 1),
        "distinct_requests": _int(stored.get("target_distinct_requests"), skill["thresholds"]["min_distinct_requests"], 1),
        "reliability": min(1.0, max(0.0, _num(stored.get("min_reliability"), skill["thresholds"]["min_reliability"]))),
    }
    complete = (
        len(new_successes) >= targets["successes"]
        and distinct_requests >= targets["distinct_requests"]
        and reliability >= targets["reliability"]
    )
    ratios = [
        min(1.0, len(new_successes) / targets["successes"]),
        min(1.0, distinct_requests / targets["distinct_requests"]),
        min(1.0, reliability / targets["reliability"]) if targets["reliability"] else 1.0,
    ]
    abandoned = stored.get("status") == "abandonnee"
    return {
        "status": "abandonnee" if abandoned else "terminee" if complete else "en_cours",
        "reason": (
            "Mission abandonnée par l’utilisateur." if abandoned else
            f"Objectif atteint : {len(new_successes)} nouvelle(s) réussite(s) sur {distinct_requests} demande(s) distincte(s), fiabilité {reliability:.0%}."
            if complete else
            f"{len(new_successes)}/{targets['successes']} nouvelle(s) réussite(s), "
            f"{distinct_requests}/{targets['distinct_requests']} demande(s) distincte(s), fiabilité {reliability:.0%}."
        ),
        "successes": len(new_successes), "distinct_requests": distinct_requests,
        "reliability": round(reliability, 4), "percent": int(round(100 * sum(ratios) / len(ratios))),
        "targets": targets,
        "evidence_ticket_ids": sorted({entry["ticket_id"] for entry in new_successes}),
        "remaining_attempts": len(new_attempts),
    }


def _quest_public(stored: dict[str, Any], agent: dict[str, Any], now: datetime) -> dict[str, Any]:
    progress = _quest_progress(stored, agent, now)
    return {
        "id": stored["id"], "agent_id": agent["agent_id"], "agent_name": agent["name"],
        "title": stored.get("title") or "Mission de progression", "capability": stored.get("capability"),
        "capability_title": _capability_title(str(stored.get("capability") or "")),
        "created_at": stored.get("created_at"), "created_by": stored.get("created_by") or "utilisateur",
        "source": stored.get("source") or "utilisateur", "status": progress["status"],
        "status_label": {"en_cours": "En cours", "terminee": "Terminée", "abandonnee": "Abandonnée", "indisponible": "Indisponible"}.get(progress["status"], progress["status"]),
        "progress": progress,
    }


def _build_all(
    home: str | Path, store: Any, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None, _rules_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = now or _now()
    rules, rules_source = load_rules(home)
    if _rules_override is not None:
        rules = _normalise_rules(_rules_override)
    all_prerequisites = load_prerequisites(home)
    if capability_providers is None and not capability_dependencies:
        providers = None
        declared_dependencies: dict[str, list[str]] = {}
    else:
        providers, declared_dependencies = _capability_graph(capability_providers, capability_dependencies)
    defaults, default_sources = default_prerequisites_with_sources(providers or {}, declared_dependencies)
    context = _collect_context(home, store, capability_providers=providers)
    profiles = context["profiles"]
    prerequisites = {str(profile["agent_id"]): all_prerequisites.get(str(profile["agent_id"]), {}) for profile in profiles}
    agents: list[dict[str, Any]] = []
    contexts: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        agent_id = str(profile["agent_id"])
        agent, agent_context = _compute_agent(
            profile, context["histories"][agent_id], context["tasks_by_agent"][agent_id],
            context["tickets"], profiles, rules, prerequisites[agent_id], now, defaults,
            default_sources,
        )
        agents.append(agent)
        contexts[agent_id] = agent_context
    agents.sort(key=lambda item: (-item["level"]["number"], -item["successful_missions"], item["name"].casefold()))
    # Le conseiller a besoin de toute l'équipe pour proposer un mentor réel.
    for agent in agents:
        agent["advisor"] = _advisor(agent, agents, contexts[agent["agent_id"]]["missions"], providers, rules)
    relations: list[dict[str, Any]] = []
    for index, left in enumerate(agents):
        for right in agents[index + 1:]:
            relation = _relation(left, right, contexts, rules, now)
            if relation["shared_count"] or "complementarite" in relation["types"]:
                relations.append(relation)
    public_relations = [{key: value for key, value in relation.items() if not key.startswith("_")} for relation in relations]
    events = _build_events(agents, contexts, relations, rules, now)
    events = events[:160]
    stored_quests = _read_quests(home)
    by_id = {agent["agent_id"]: agent for agent in agents}
    quests = [_quest_public(stored, by_id[stored["agent_id"]], now) for stored in stored_quests if stored.get("agent_id") in by_id]
    for agent in agents:
        agent["quests"] = [quest for quest in quests if quest["agent_id"] == agent["agent_id"]]
    counts = {status: sum(1 for agent in agents if agent["team_status"] == status) for status in ("actif", "disponible", "sous_utilise")}
    total_successes = sum(agent["successful_missions"] for agent in agents)
    total_missions = sum(agent["mission_count"] for agent in agents)
    summary = {
        "agent_count": len(agents), "active": counts["actif"], "available": counts["disponible"],
        "underused": counts["sous_utilise"], "missions": total_missions, "successful_missions": total_successes,
        "failures": total_missions - total_successes, "reliability": round(total_successes / total_missions, 4) if total_missions else 0.0,
        "xp_total": sum(agent["xp"] for agent in agents), "mastered_skills": sum(agent["mastered_skills"] for agent in agents),
        "transmissible_methods": sum(agent["method_counts"]["transmissible_count"] for agent in agents),
        "relations": len(public_relations), "quests_active": sum(1 for quest in quests if quest["status"] == "en_cours"),
        "quests_done": sum(1 for quest in quests if quest["status"] == "terminee"),
        "underused_names": [agent["name"] for agent in agents if agent["team_status"] == "sous_utilise"],
    }
    game_master = _game_master(agents, rules)
    rules_public = copy.deepcopy(rules)
    rules_public["source"] = rules_source
    rules_public["prerequisites_source"] = str(Path(home) / "equipe" / "parcours.json")
    rules_public["default_prerequisites"] = defaults
    rules_public["default_prerequisites_sources"] = default_sources
    rules_public["prerequisites_defaults_source"] = (
        "dépendances déclarées par les capacités présentes dans le registre, "
        "repli filtré sur les capacités présentes"
    )
    rules_public["explanation"] = {
        "xp": (
            "XP = missions réussies uniquement : base + critères explicites (plafonnés) + méthodes mobilisées (plafonnées) "
            "+ bonus si tous les critères sont satisfaits. Une mission non réussie donne 0 XP."
        ),
        "level": "Le niveau exige des missions réussies, des compétences maîtrisées, une fiabilité minimale, des domaines et des méthodes réutilisables selon le palier. L’XP ne remplace pas ces critères.",
        "mastery": "Une compétence est maîtrisée après plusieurs missions réussies, sur des demandes distinctes, avec une fiabilité suffisante. Les pratiques répétées sur une même demande ne suffisent pas.",
        "relations": "La collaboration mesure le nombre de missions communes ; la qualité mesure la part de ces missions réussies par les deux agents. L’affinité exige les deux. La complémentarité compare uniquement les compétences déjà maîtrisées.",
    }
    return {
        "schema": SCHEMA, "generated_at": _iso(now), "summary": summary, "agents": agents,
        "relations": public_relations, "events": events, "quests": quests,
        "game_master": game_master, "rules": rules_public,
        "sources": [
            "fiches agent_profiles versionnées et leur historique",
            "missions et méthodes observées dans ces fiches",
            "tickets, demandes, tâches attribuées (params.agent_id) et statuts réels",
            "registre des fournisseurs de capacités pour vérifier qu’une mission est exécutable",
        ],
        "limits": [
            "Aucune activité n’est simulée : un agent sans fiche ou sans mission observée n’obtient ni XP ni maîtrise.",
            "La complexité d’une mission est une estimation explicite à partir des critères et méthodes ; ce n’est pas une mesure externe.",
            "Les relations automatisées sont la collaboration, l’affinité, la complémentarité et la récence. Le mentorat et la dépendance ne sont pas inventés.",
            "Les missions suivent uniquement les nouvelles preuves enregistrées après leur ouverture.",
            "Le conseiller est déterministe et local ; aucun modèle externe n’est appelé pour recommander.",
        ],
        "_contexts": contexts, "_relations_full": relations, "_rules": rules,
    }


def public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove internal objects before JSON serialisation or return to the dashboard."""
    return {key: value for key, value in payload.items() if not key.startswith("_")}


def build_team(
    home: str | Path, store: Any, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None, rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return public_payload(_build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now, _rules_override=rules,
    ))


def agent_detail(
    home: str | Path, store: Any, agent_id: str, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    payload = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    agent = next((item for item in payload["agents"] if item["agent_id"] == agent_id), None)
    if agent is None:
        raise KeyError(agent_id)
    public = public_payload(payload)
    return {
        **public, "agent": agent,
        "relations": [relation for relation in public["relations"] if agent_id in (relation["a"], relation["b"])],
        "events": [event for event in public["events"] if agent_id in event["agent_ids"]],
        "game_master": payload["game_master"],
    }


def relation_detail(
    home: str | Path, store: Any, a: str, b: str, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    payload = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    if a == b:
        raise ValueError("deux agents différents sont nécessaires pour examiner une relation")
    left, right = sorted((a, b))
    by_id = {agent["agent_id"]: agent for agent in payload["agents"]}
    if left not in by_id or right not in by_id:
        raise KeyError(f"{left}::{right}")
    relation = next(
        (item for item in payload["_relations_full"] if item["a"] == left and item["b"] == right),
        None,
    )
    if relation is None:
        # Deux agents sans mission commune ni complémentarité restent une relation lisible :
        # l'inspecteur explique l'absence de signal au lieu de renvoyer une erreur.
        relation = _relation(by_id[left], by_id[right], payload["_contexts"], payload["_rules"], now or _now())
    return {
        **{key: value for key, value in relation.items() if not key.startswith("_")},
        "missions": relation["_shared"], "generated_at": payload["generated_at"],
        "rules": {"affinity": payload["rules"]["activity"]},
        "note": "Les compétences mobilisées sont celles des tâches réellement attribuées aux deux agents sur les missions communes.",
    }


def export_agent(
    home: str | Path, store: Any, agent_id: str, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    detail = agent_detail(
        home, store, agent_id, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    agent = detail["agent"]
    request = {
        "role": "conseiller de développement d’agents",
        "instruction": (
            "Tu reçois la fiche d’un agent de l’Usine. Propose uniquement des missions réalistes et mesurables, "
            "fondées sur ses preuves, ses manques et les fournisseurs disponibles. Ne déclare aucune maîtrise à sa place. "
            "Réponds exclusivement par un objet JSON de la forme {\"quetes\":[{\"title\":\"…\",\"capability\":\"…\","
            "\"target_successes\":2,\"target_distinct_requests\":2,\"min_reliability\":0.67}]}."
        ),
        "available_capabilities": [skill["capability"] for skill in agent["skills"]],
        "rules": detail["rules"]["validation"],
        "quetes": [{
            "title": "…", "capability": "une capacité listée ci-dessus",
            "target_successes": 2, "target_distinct_requests": 2, "min_reliability": 0.67,
        }],
    }
    return {
        "schema": EXPORT_SCHEMA, "exported_at": detail["generated_at"],
        "agent": agent, "team_context": {"summary": detail["summary"], "sources": detail["sources"], "limits": detail["limits"]},
        "external_ai_request": request,
        "quest_import_contract": {
            "endpoint": "/api/equipe/quetes/import", "body": {"agent_id": agent_id, "payload": {"quetes": [{"title": "…", "capability": "software.test", "target_successes": 2, "target_distinct_requests": 2, "min_reliability": 0.67}]}},
            "note": "Les cibles inférieures aux seuils de validation sont relevées aux seuils ; une capacité inconnue est refusée.",
        },
    }


def _find_agent(payload: dict[str, Any], agent_id: str) -> dict[str, Any]:
    agent = next((item for item in payload["agents"] if item["agent_id"] == agent_id), None)
    if agent is None:
        raise KeyError(agent_id)
    return agent


def _create_quest_in(
    home: Path, payload: dict[str, Any], items: list[dict[str, Any]], *, agent_id: str, capability: str,
    title: str = "", targets: dict[str, Any] | None = None, by: str = "dashboard", source: str = "utilisateur",
    now: datetime | None = None,
) -> tuple[dict[str, Any], bool]:
    agent = _find_agent(payload, agent_id)
    skill = next((item for item in agent["skills"] if item["capability"] == capability), None)
    if skill is None:
        raise ValueError(f"capacité inconnue pour cet agent : {capability}")
    if skill["state"] == "verrouillee":
        raise ValueError("cette compétence est verrouillée par un prérequis non maîtrisé")
    active = next((item for item in items if item.get("agent_id") == agent_id and item.get("capability") == capability and item.get("status") != "abandonnee"), None)
    if active is not None and _quest_progress(active, agent, now or _now())["status"] != "terminee":
        return active, False
    stamp = _iso(now or _now())
    thresholds = skill["thresholds"]
    targets = targets or {}
    unique = f"{agent_id}|{capability}|{stamp}|{len(items)}"
    stored = {
        "id": "qte_" + hashlib.sha1(unique.encode("utf-8")).hexdigest()[:10],
        "agent_id": agent_id, "capability": capability, "title": str(title or f"Valider « {_capability_title(capability)} »").strip()[:160],
        "created_at": stamp, "created_by": str(by or "dashboard"), "source": source, "status": "active",
        "target_successes": max(thresholds["min_successes"], _int(targets.get("target_successes"), thresholds["min_successes"], 1)),
        "target_distinct_requests": max(thresholds["min_distinct_requests"], _int(targets.get("target_distinct_requests"), thresholds["min_distinct_requests"], 1)),
        "min_reliability": max(thresholds["min_reliability"], min(1.0, max(0.0, _num(targets.get("min_reliability"), thresholds["min_reliability"])))),
        "baseline_ticket_ids": sorted({entry["ticket_id"] for entry in skill["evidence"]["attempts"]}),
        "baseline_requests": sorted({entry["request_key"] for entry in skill["evidence"]["attempts"]}),
    }
    items.append(stored)
    return stored, True


def create_quest(
    home: str | Path, store: Any, agent_id: str, capability: str, *, title: str = "",
    targets: dict[str, Any] | None = None, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None, by: str = "dashboard", source: str = "utilisateur",
) -> dict[str, Any]:
    now = now or _now()
    home = Path(home)
    payload = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    items = _read_quests(home)
    stored, created = _create_quest_in(
        home, payload, items, agent_id=agent_id, capability=capability, title=title, targets=targets,
        by=by, source=source, now=now,
    )
    if created:
        _write_quests(home, items)
    refreshed = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    quest = next(item for item in refreshed["quests"] if item["id"] == stored["id"])
    return {"quest": quest, "created": created, "team": public_payload(refreshed)}


def quest_action(
    home: str | Path, store: Any, quest_id: str, action: str, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if action not in ("abandon", "reopen"):
        raise ValueError("action de mission inconnue")
    items = _read_quests(home)
    item = next((entry for entry in items if entry.get("id") == quest_id), None)
    if item is None:
        raise KeyError(quest_id)
    item["status"] = "abandonnee" if action == "abandon" else "active"
    _write_quests(home, items)
    payload = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now or _now(),
    )
    quest = next((entry for entry in payload["quests"] if entry["id"] == quest_id), None)
    if quest is None:
        raise KeyError(quest_id)
    return {"quest": quest, "team": public_payload(payload)}


def import_quests(
    home: str | Path, store: Any, agent_id: str, payload: Any, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ValueError(f"réponse JSON invalide : {exc.msg}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("quetes"), list):
        raise ValueError("format attendu : {\"quetes\": [...]}")
    if len(payload["quetes"]) > 20:
        raise ValueError("20 missions au maximum par import")
    now = now or _now()
    home = Path(home)
    current = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    items = _read_quests(home)
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    changed = False
    for raw in payload["quetes"]:
        if not isinstance(raw, dict):
            skipped.append({"title": "", "reason": "proposition non objet"})
            continue
        title = str(raw.get("title") or "").strip()[:160]
        capability = str(raw.get("capability") or "").strip()
        if not capability:
            skipped.append({"title": title, "reason": "capacité manquante"})
            continue
        try:
            stored, was_created = _create_quest_in(
                home, current, items, agent_id=agent_id, capability=capability, title=title,
                targets=raw, by="ia_externe", source="import_ia", now=now,
            )
        except (KeyError, ValueError) as exc:
            skipped.append({"title": title, "capability": capability, "reason": str(exc)})
            continue
        if was_created:
            changed = True
            created.append(stored)
        else:
            skipped.append({"title": title, "capability": capability, "reason": "mission déjà active"})
    if changed:
        _write_quests(home, items)
    refreshed = _build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now,
    )
    created_ids = {item["id"] for item in created}
    return {
        "created": [quest for quest in refreshed["quests"] if quest["id"] in created_ids],
        "skipped": skipped, "team": public_payload(refreshed),
    }


def default_rules() -> dict[str, Any]:
    """Copie publique des valeurs par défaut, utile à la documentation et aux tests."""
    return copy.deepcopy(DEFAULT_RULES)
