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
import logging
import math
import os
import re
import threading
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import agent_profiles, agent_roster, lifecycle
from .contracts import Artifact, Request, Run, Task, Ticket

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
TEAM_STATUS_LABELS = {"actif": "Au travail", "en_attente": "En attente", "disponible": "Disponible", "sous_utilise": "Sous-utilisé"}
STATE_LABELS = {
    "en_mission": "Au travail",
    "disponible": "Disponible",
    "en_attente": "En attente",
    "inactif": "Inactif",
}
METHOD_STATUS_HELP = {
    "hypothesis": "Proposée (par une règle de l'usine à partir d'un échec ou d'une réussite observés, ou par un modèle) mais jamais confirmée : aucune mission réussie ne l'a encore utilisée. Elle n'est pas présentée comme une maîtrise et n'est pas montrée au planificateur, sauf en entraînement.",
    "experimented": "Appliquée avec succès par une première mission créditée à cet agent (seul concerné, résultat accepté). Pas encore assez de preuves indépendantes.",
    "validated": "Confirmée par plusieurs missions réussies, attribuées à cet agent et indépendantes (demandes distinctes) : elle peut être proposée au planificateur.",
    "reusable": "Validée puis réussie encore sur une demande nouvelle : elle peut être transmise à d'autres agents.",
    "contested": "Une mission où elle était appliquée a échoué alors qu'elle était de confiance : elle attend une décision du propriétaire.",
    "rejected": "Écartée : l'usine ne l'utilise plus.",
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
        "base_min": 5,
        "base_max": 20,
        "novelty_bonus": 5,
        "repeat_decay": 0.7,
        "repeat_floor": 0.25,
        "max_task_xp_per_ticket": 60,
        "mission_bonus": 100,
        "difficulty_run_weight": 0.15,
        "difficulty_criterion_weight": 0.05,
        "difficulty_capability_weight": 0.05,
        "max_runs_counted": 8,
        "max_difficulty_bonus": 1.0,
        # Anciennes cles conservees uniquement pour le total historique xp_legacy_missions.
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
    "selection": {
        # "observe" (défaut) : calcule et journalise le choix recommandé sans l'appliquer ;
        # "active" : applique la stratégie et les ajustements ; "off" : ne calcule rien.
        "mode": "observe",
        # Seuils du choix d'équipe (team_selection) : preuve minimale, lissage qualitatif
        # des tâches validées, poids du niveau et de l'ancienneté, bornes des ajustements.
        "min_tasks": 3,
        "smoothing_validated": 1.0,
        "smoothing_prior": 2.0,
        "level_weight": 0.05,
        "seniority_weight": 0.03,
        "seniority_days": 30,
        "reliable_threshold": 0.6,
        "low_reliability_threshold": 0.5,
        "unstable_spread": 0.3,
        "reliability_bound": 1.0,
        "quality_bound": 0.15,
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
        {"level": 1, "label": "Observé", "min_tasks": 0, "min_points": 0, "min_missions": 0},
        {"level": 2, "label": "Opérationnel", "min_tasks": 1, "min_points": 5, "min_missions": 0},
        {"level": 3, "label": "Fiable", "min_tasks": 5, "min_points": 40, "min_missions": 0},
        {"level": 4, "label": "Spécialiste", "min_tasks": 10, "min_points": 100, "min_missions": 0},
        {"level": 5, "label": "Référence", "min_tasks": 20, "min_points": 250, "min_missions": 1},
        {"level": 6, "label": "Confirmé", "min_tasks": 35, "min_points": 450, "min_missions": 2},
        {"level": 7, "label": "Chevronné", "min_tasks": 60, "min_points": 750, "min_missions": 3},
        {"level": 8, "label": "Expert", "min_tasks": 100, "min_points": 1200, "min_missions": 5},
        {"level": 9, "label": "Maître", "min_tasks": 160, "min_points": 1900, "min_missions": 8},
        {"level": 10, "label": "Émérite", "min_tasks": 250, "min_points": 3000, "min_missions": 12},
    ],
    "experts": {
        "seuil": 0.80,
        # Petit dictionnaire FR/EN de mots génériques seulement ; surchargeable
        # dans <home>/equipe/regles.json (section "experts", clé "synonymes").
        "synonymes": [
            ["design", "conception", "concepteur", "conceptuel", "concept"],
            ["personnage", "character"],
            ["modelisation", "modeleur", "modeler", "modeling"],
            ["animation", "animateur", "animator"],
            ["texture", "texturation", "texturing", "shader", "shading", "rendu", "rendering"],
            ["qa", "qualite", "quality", "assurance", "test", "testeur", "tester", "controle", "controleur"],
            ["direction", "directeur", "director", "directrice"],
            ["ingenieur", "engineer"],
            ["developpeur", "developer"],
        ],
    },
}

LEVEL_CRITERIA_LABELS = {
    "min_tasks": ("Tâches validées", "validated_tasks", "nombre"),
    "min_points": ("Points d’XP", "xp_points", "nombre"),
    "min_missions": ("Missions réussies", "missions_participated", "nombre"),
}

LEGACY_LEVEL_CRITERIA_LABELS = {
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


def _bounded_num(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(number) or number < minimum or number > maximum:
        return float(default)
    return number


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return int(default)
    if number < minimum or number > maximum:
        return int(default)
    return number


def _level_int(value: Any, default: int) -> int:
    """Entier de palier : une valeur invalide ou négative retombe sur le défaut."""
    if isinstance(value, bool) or value is None:
        return int(default)
    try:
        number = int(value)
    except (TypeError, ValueError):
        return int(default)
    return number if number >= 0 else int(default)


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _xp_comments_from(value: Any) -> dict[str, str]:
    """Normalise la cle documentaire _commentaires en dictionnaire cle -> phrase."""
    if isinstance(value, dict):
        return {
            str(key): str(comment) for key, comment in value.items()
            if str(key).strip() and str(comment).strip()
        }
    if isinstance(value, (list, tuple)):
        phrases = [str(item).strip() for item in value if str(item).strip()]
        return {"_general": " ".join(phrases)} if phrases else {}
    if isinstance(value, str) and value.strip():
        return {"_general": value.strip()}
    return {}


def _strip_comment_keys(value: Any) -> None:
    """Retire _commentaires partout : JSON sans commentaires, ignore par la validation."""
    if isinstance(value, dict):
        value.pop("_commentaires", None)
        for item in value.values():
            _strip_comment_keys(item)
    elif isinstance(value, list):
        for item in value:
            _strip_comment_keys(item)


def _normalise_experts_rules(raw: Any) -> dict[str, Any]:
    """Valide la section experts : synonymes en groupes et seuil 0..1, repli sur défaut."""
    default = copy.deepcopy(DEFAULT_RULES["experts"])
    if not isinstance(raw, dict):
        return default
    raw_threshold = raw.get("seuil", raw.get("threshold", default["seuil"]))
    threshold = default["seuil"]
    if isinstance(raw_threshold, (int, float)) and not isinstance(raw_threshold, bool):
        value = float(raw_threshold)
        if math.isfinite(value) and 0.0 < value <= 1.0:
            threshold = value
    raw_synonyms = raw.get("synonymes", default["synonymes"])
    if not isinstance(raw_synonyms, list):
        synonyms = copy.deepcopy(default["synonymes"])
    else:
        cleaned: list[list[str]] = []
        for group in raw_synonyms:
            if isinstance(group, str):
                group = [group]
            if not isinstance(group, (list, tuple)):
                continue
            items = [str(item).strip() for item in group if isinstance(item, str) and str(item).strip()]
            if len(items) >= 2:
                cleaned.append(list(dict.fromkeys(items)))
        synonyms = cleaned if cleaned or not raw_synonyms else copy.deepcopy(default["synonymes"])
    return {"seuil": threshold, "synonymes": copy.deepcopy(synonyms)}


def _normalise_rules(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep a malformed local override from turning the API into an exception."""
    raw_map = raw if isinstance(raw, dict) else {}
    raw_xp = raw_map.get("xp") if isinstance(raw_map.get("xp"), dict) else {}
    xp_comments = _xp_comments_from(raw_map.get("_commentaires"))
    xp_comments.update(_xp_comments_from(raw_xp.get("_commentaires")))
    raw_selection = raw_map.get("selection") if isinstance(raw_map.get("selection"), dict) else {}
    selection_comments = _xp_comments_from(raw_selection.get("_commentaires"))
    rules = _merge(DEFAULT_RULES, raw_map)
    _strip_comment_keys(rules)
    for key in list(rules):
        if key not in DEFAULT_RULES:
            rules.pop(key, None)
    if not isinstance(rules.get("xp"), dict):
        rules["xp"] = copy.deepcopy(DEFAULT_RULES["xp"])
    xp = rules["xp"]
    # Les cles inconnues ou retirees (ancienne formule, bonus par critere) sont ignorees sans erreur.
    for key in list(xp):
        if key not in DEFAULT_RULES["xp"]:
            xp.pop(key, None)
    for ignored in ("partial_ticket_factor", "unverified_factor", "mission_bonus_per_criterion"):
        xp.pop(ignored, None)
    for key in (
        "base_min", "base_max", "novelty_bonus", "max_task_xp_per_ticket", "mission_bonus",
        "base_success", "per_criterion", "max_criteria_counted", "per_method", "max_methods_counted",
        "all_criteria_bonus",
    ):
        xp[key] = _bounded_int(xp.get(key), DEFAULT_RULES["xp"][key], 0, 1_000_000)
    if xp["base_min"] > xp["base_max"]:
        xp["base_min"] = DEFAULT_RULES["xp"]["base_min"]
        xp["base_max"] = DEFAULT_RULES["xp"]["base_max"]
    for key in ("repeat_decay", "repeat_floor"):
        xp[key] = _bounded_num(xp.get(key), DEFAULT_RULES["xp"][key], 0.0, 1.0)
    for key in ("difficulty_run_weight", "difficulty_criterion_weight", "difficulty_capability_weight"):
        xp[key] = _bounded_num(xp.get(key), DEFAULT_RULES["xp"][key], 0.0, 100.0)
    xp["max_difficulty_bonus"] = _bounded_num(
        xp.get("max_difficulty_bonus"), DEFAULT_RULES["xp"]["max_difficulty_bonus"], 0.0, 100.0,
    )
    xp["max_runs_counted"] = _bounded_int(
        xp.get("max_runs_counted"), DEFAULT_RULES["xp"]["max_runs_counted"], 1, 10000,
    )
    rules["_xp_comments"] = xp_comments
    rules["experts"] = _normalise_experts_rules(rules.get("experts"))

    selection = rules.get("selection")
    if not isinstance(selection, dict):
        selection = copy.deepcopy(DEFAULT_RULES["selection"])
        rules["selection"] = selection
    for key in list(selection):
        if key not in DEFAULT_RULES["selection"]:
            selection.pop(key, None)
    if str(selection.get("mode") or "").strip().lower() not in ("off", "observe", "active"):
        selection["mode"] = "observe"
    else:
        selection["mode"] = str(selection["mode"]).strip().lower()
    selection["min_tasks"] = _bounded_int(
        selection.get("min_tasks"), DEFAULT_RULES["selection"]["min_tasks"], 1, 10000,
    )
    selection["seniority_days"] = _bounded_int(
        selection.get("seniority_days"), DEFAULT_RULES["selection"]["seniority_days"], 1, 3650,
    )
    for key in ("smoothing_validated", "smoothing_prior"):
        selection[key] = _bounded_num(
            selection.get(key), DEFAULT_RULES["selection"][key], 0.0, 100.0,
        )
    for key in (
        "level_weight", "seniority_weight", "reliable_threshold",
        "low_reliability_threshold", "unstable_spread",
    ):
        selection[key] = _bounded_num(
            selection.get(key), DEFAULT_RULES["selection"][key], 0.0, 1.0,
        )
    selection["reliability_bound"] = _bounded_num(
        selection.get("reliability_bound"), DEFAULT_RULES["selection"]["reliability_bound"], 0.0, 1.0,
    )
    selection["quality_bound"] = _bounded_num(
        selection.get("quality_bound"), DEFAULT_RULES["selection"]["quality_bound"], 0.0, 0.15,
    )
    rules["_selection_comments"] = selection_comments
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
    defaults_by_number = {
        int(item["level"]): item for item in DEFAULT_RULES["levels"]
    }
    defaults_by_index = list(DEFAULT_RULES["levels"])
    if not isinstance(levels, list) or len(levels) < 2:
        rules["levels"] = copy.deepcopy(DEFAULT_RULES["levels"])
    else:
        clean = []
        for index, level in enumerate(levels):
            if not isinstance(level, dict):
                clean = copy.deepcopy(DEFAULT_RULES["levels"])
                break
            fallback = defaults_by_index[index] if index < len(defaults_by_index) else {}
            try:
                number = int(level.get("level", index + 1))
            except (TypeError, ValueError):
                number = int(fallback.get("level", index + 1))
            if number < 1:
                number = int(fallback.get("level", index + 1))
            base_level = defaults_by_number.get(number, fallback)
            item = copy.deepcopy(level)
            item["level"] = number
            raw_label = item.get("label")
            label = str(raw_label).strip() if raw_label is not None else ""
            if not label:
                label = str(base_level.get("label") or f"Niveau {number}")
            item["label"] = label
            for key in ("min_tasks", "min_points", "min_missions"):
                default_value = int(base_level.get(key, 0))
                raw_value = item.get(key, default_value)
                item[key] = _level_int(raw_value, default_value)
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


_REFUSED_DECISIONS = frozenset({
    "rejected", "refused", "refuse", "refusé", "refusee", "refusée", "redo", "correct",
    "reservations", "reservation", "evolution", "nonconforme", "non_conforme",
    "non conforme", "non_conforming", "insufficient_evidence", "failed", "echec", "échec",
    "rejete", "rejeté", "rejetee", "rejetée",
})
_ACCEPTED_DECISIONS = frozenset({
    "accepted", "accepted_with_reservations", "accepted_with_reservation",
    "validated", "valide", "validé", "validee", "validée", "approved",
    "accepte", "accepté", "acceptee", "acceptée", "ok", "conforme",
})
_ACCEPTED_ARTIFACT_STATES = frozenset({"validated", "accepted", "packaged", "delivered"})
_REFUSED_ARTIFACT_STATES = frozenset({"rejected", "refused", "failed"})
_CONTROL_PREFIXES = ("review.", "check.", "verify.", "test.", "inspect.")


def _status_of(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


def _normalised_text(value: Any) -> str:
    plain = unicodedata.normalize("NFKD", str(value or "").lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _points(value: Any) -> int:
    return int(round(float(value or 0.0)))


def _numeric_quality(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    if number <= 1:
        return max(0.0, min(1.0, number))
    if number <= 10:
        return max(0.0, min(1.0, number / 10.0))
    if number <= 100:
        return max(0.0, min(1.0, number / 100.0))
    return None


def _extract_quality(outputs: dict[str, Any], artifacts: list[Artifact]) -> tuple[float | None, str]:
    keys = ("quality_score", "quality", "score", "note", "rating", "grade", "confidence")
    containers = ("inspection", "verdict", "review", "judge", "evaluation")

    def from_mapping(mapping: Any, prefix: str) -> tuple[float | None, str]:
        if not isinstance(mapping, dict):
            return None, ""
        for key in keys:
            if key in mapping:
                quality = _numeric_quality(mapping.get(key))
                if quality is not None:
                    return quality, f"{prefix}{key}={mapping.get(key)}"
        for container in containers:
            nested = mapping.get(container)
            if isinstance(nested, dict):
                quality, source = from_mapping(nested, f"{prefix}{container}.")
                if quality is not None:
                    return quality, source
        return None, ""

    quality, source = from_mapping(outputs, "sortie ")
    if quality is not None:
        return quality, source
    for artifact in artifacts:
        quality, source = from_mapping(artifact.metadata or {}, "artefact ")
        if quality is not None:
            return quality, source
    return None, ""


def _task_artifacts_for(task: Task, context: dict[str, Any]) -> list[Artifact]:
    task_id = str(getattr(task, "id", "") or "")
    artifacts = list((context.get("artifacts_by_task") or {}).get(task_id, []))
    by_id = context.get("artifacts_by_id") or {}
    seen = {str(getattr(artifact, "id", "")) for artifact in artifacts}
    for artifact_id in getattr(task, "artifact_ids", []) or []:
        artifact = by_id.get(str(artifact_id))
        if artifact is not None and str(getattr(artifact, "id", "")) not in seen:
            seen.add(str(getattr(artifact, "id", "")))
            artifacts.append(artifact)
    latest: dict[str, Artifact] = {}
    for artifact in artifacts:
        name = str(getattr(artifact, "name", "") or getattr(artifact, "id", ""))
        current = latest.get(name)
        if current is None or int(getattr(artifact, "version", 1) or 1) > int(getattr(current, "version", 1) or 1):
            latest[name] = artifact
    return list(latest.values())


def _latest_review_verdict(ticket_tasks: list[Task]) -> dict[str, Any] | None:
    verdicts: list[tuple[int, datetime, dict[str, Any]]] = []
    for task in ticket_tasks:
        if str(getattr(task, "capability", "") or "") != "review.verdict":
            continue
        if _status_of(getattr(task, "status", "")) != "succeeded":
            continue
        outputs = task.outputs if isinstance(task.outputs, dict) else {}
        if not outputs:
            continue
        params = task.params if isinstance(task.params, dict) else {}
        round_ = _int(params.get("round"), 1, 1)
        moment = _parse_dt(getattr(task, "updated_at", None)) or _parse_dt(getattr(task, "created_at", None))
        verdicts.append((round_, moment or datetime.min.replace(tzinfo=UTC), outputs))
    if not verdicts:
        return None
    return max(verdicts, key=lambda item: (item[0], item[1]))[2]


def _is_control_capability(capability: str) -> bool:
    name = str(capability or "")
    return name.startswith(_CONTROL_PREFIXES) or any(
        word in name for word in ("verify", "verifie", "inspect", "check", "review", "test")
    )


def _is_self_validator_capability(capability: str) -> bool:
    name = str(capability or "")
    return (
        name.startswith("review.")
        or name in ("software.test", "software.verify", "deliver.package")
    )


def _reflect_refusal_reason(task: Task) -> str:
    """Signal de refus porté par la sortie de la tâche elle-même (sans artefact ni revue)."""
    outputs = task.outputs if isinstance(task.outputs, dict) else {}
    capability = str(getattr(task, "capability", "") or "")
    if outputs.get("verified") is False:
        return "sortie verified=false"
    if outputs.get("accepted") is False:
        return "sortie accepted=false"
    if outputs.get("passed") is False:
        return "sortie passed=false"
    if outputs.get("ok") is False:
        return "sortie ok=false"
    if outputs.get("valid") is False:
        return "sortie valid=false"
    if capability.startswith("review.") and outputs.get("approved") is False:
        return "sortie approved=false"
    for key in ("nonconforme", "non_conforme", "non_conforming", "refused"):
        if key not in outputs:
            continue
        value = outputs.get(key)
        if isinstance(value, (list, tuple, set, dict)):
            truthy = bool(value)
        elif isinstance(value, str):
            truthy = value.strip().lower() not in ("", "none", "false", "0", "[]", "non", "no")
        else:
            truthy = bool(value)
        if truthy:
            return f"sortie {key} refusée ou non conforme"
    for key in ("status", "state", "outcome", "verdict"):
        value = _status_of(outputs.get(key))
        if value and value in _REFUSED_DECISIONS:
            return f"sortie {key}={value}"
    decision = _status_of(outputs.get("decision"))
    if decision and decision in _REFUSED_DECISIONS:
        return f"décision du contrôle refusée : {decision}"
    return ""


def _ticket_work_validator(current_task: Task, ticket_tasks: list[Task]) -> str:
    """Validateur observable porté par une autre tâche du même ticket."""
    current_id = str(getattr(current_task, "id", "") or "")
    for item in ticket_tasks:
        if str(getattr(item, "id", "") or "") == current_id:
            continue
        if _status_of(getattr(item, "status", "")) != "succeeded":
            continue
        if _reflect_refusal_reason(item):
            continue
        capability = str(getattr(item, "capability", "") or "")
        outputs = item.outputs if isinstance(item.outputs, dict) else {}
        item_id = str(getattr(item, "id", "") or "")
        if capability in ("software.test", "software.verify"):
            return f"test ou vérification réussie sur ce travail ({capability}, {item_id})"
        if capability == "deliver.package":
            return f"vérification de livraison réussie sur ce travail (deliver.package, {item_id})"
        decision = _status_of(outputs.get("decision"))
        upheld = outputs.get("upheld") or []
        if capability.startswith("review.") and decision in _ACCEPTED_DECISIONS and not upheld:
            return f"revue acceptée sur ce travail ({capability}, {item_id})"
        if capability.startswith("review.") and outputs.get("approved") is True:
            return f"revue acceptée sur ce travail ({capability}, {item_id})"
    return ""


def _task_verification(
    task: Task,
    task_artifacts: list[Artifact],
    ticket_tasks: list[Task],
) -> dict[str, Any]:
    """Validation obligatoire de la tâche, indépendante de l'issue du ticket.

    Une tâche refusée par son validateur donne 0. Une tâche réussie sans aucun validateur
    observable donne 0 (terme « non validée : aucun validateur observé ») : aucun validateur
    n'est inventé. Les signaux observables sont la sortie acceptée, un artefact validé, une
    revue/juge accepté, un test ou une vérification réussi, une livraison réussie ; les tâches
    qui sont elles-mêmes des validatrices (review.*, software.test, software.verify,
    deliver.package) comptent comme validées si leur propre sortie est valide et non refusée.
    """
    status = _status_of(getattr(task, "status", ""))
    if status != "succeeded":
        return {
            "verified": False, "refused": False, "observable": True,
            "validated": False, "validator": "tâche non réussie", "counted": False,
            "quality": None, "quality_source": "",
            "reason": f"tâche non réussie (statut {status or 'inconnu'})",
        }
    outputs = task.outputs if isinstance(task.outputs, dict) else {}
    capability = str(getattr(task, "capability", "") or "")

    def refused(reason: str) -> dict[str, Any]:
        return {
            "verified": False, "refused": True, "observable": True,
            "validated": False, "validator": f"refusée par {reason}", "counted": False,
            "quality": 0.0, "quality_source": "résultat refusé",
            "reason": reason,
        }

    output_refusal = _reflect_refusal_reason(task)
    if output_refusal:
        return refused(output_refusal)
    states = [lifecycle.state_of(artifact.metadata or {}) for artifact in task_artifacts]
    raw_states = [
        str((artifact.metadata or {}).get("control_state") or "").strip().lower()
        for artifact in task_artifacts
    ]
    refused_states = sorted({
        state for state in (*states, *raw_states) if state in _REFUSED_ARTIFACT_STATES
    })
    if refused_states:
        return refused("artefact refusé par le contrôle (" + ", ".join(refused_states) + ")")
    if states:
        non_accepted = sorted({state for state in states if state not in _ACCEPTED_ARTIFACT_STATES})
        if non_accepted:
            listed = ", ".join(non_accepted)
            return {
                "verified": False, "refused": False, "observable": True,
                "validated": False, "validator": "artefact non accepté (état : " + listed + ")",
                "counted": False, "quality": None, "quality_source": "",
                "reason": (
                    "non validée : l'artefact n'a pas atteint l'état accepté (état : " + listed + ")"
                ),
            }

    verdict = _latest_review_verdict(ticket_tasks)
    verdict_decision = _status_of(verdict.get("decision")) if verdict else ""
    if verdict and verdict_decision in _REFUSED_DECISIONS:
        return refused(f"revue/juge de la tâche refusé : {verdict_decision}")
    decision = _status_of(outputs.get("decision"))
    quality, quality_source = _extract_quality(outputs, task_artifacts)
    if quality is None and verdict:
        verdict_quality, verdict_source = _extract_quality(verdict, [])
        if verdict_quality is not None:
            quality, quality_source = verdict_quality, "verdict " + verdict_source
    accepted_reason = ""
    if capability.startswith("review."):
        accepted_reason = f"tâche validatrice revue/juge ({capability}) : sortie valide, non refusée"
    elif capability in ("software.test", "software.verify"):
        accepted_reason = f"test ou vérification réussie ({capability}) : sortie valide, non refusée"
    elif capability == "deliver.package":
        accepted_reason = "vérification de livraison réussie (deliver.package) : sortie valide, non refusée"
    elif outputs.get("verified") is True:
        accepted_reason = "sortie verified=true"
    elif outputs.get("accepted") is True:
        accepted_reason = "sortie accepted=true"
    elif decision and decision in _ACCEPTED_DECISIONS:
        accepted_reason = "décision du contrôle acceptée : " + decision
    elif _status_of(outputs.get("status")) in ("ok", "accepted", "validated", "succeeded", "done", "approved"):
        accepted_reason = "sortie status=" + _status_of(outputs.get("status"))
    elif _status_of(outputs.get("outcome")) in ("ok", "accepted", "validated", "succeeded", "done", "approved"):
        accepted_reason = "sortie outcome=" + _status_of(outputs.get("outcome"))
    elif outputs.get("passed") is True:
        accepted_reason = "sortie passed=true"
    elif outputs.get("ok") is True and _is_control_capability(capability):
        accepted_reason = "sortie ok=true d'un contrôle"
    elif outputs.get("valid") is True:
        accepted_reason = "sortie valid=true"
    elif any(state in _ACCEPTED_ARTIFACT_STATES for state in states):
        state = next(state for state in states if state in _ACCEPTED_ARTIFACT_STATES)
        accepted_reason = f"artefact validé ou accepté par le contrôle (control_state={state})"
    elif verdict and verdict_decision in _ACCEPTED_DECISIONS and not (verdict.get("upheld") or []):
        accepted_reason = "verdict de revue accepté sans blocage (review.verdict)"
    if not accepted_reason:
        accepted_reason = _ticket_work_validator(task, ticket_tasks)
    if accepted_reason:
        if quality is None:
            quality, quality_source = 1.0, "accepté sans score (1.0)"
        return {
            "verified": True, "refused": False, "observable": True,
            "validated": True, "validator": accepted_reason, "counted": True,
            "quality": quality, "quality_source": quality_source, "reason": accepted_reason,
        }

    return {
        "verified": False, "refused": False, "observable": False,
        "validated": False, "validator": "aucun validateur observé", "counted": False,
        "quality": None, "quality_source": "",
        "reason": "non validée : aucun validateur observé",
    }


def _mission_succeeded(
    ticket: Ticket | None, mission_summary: dict[str, Any] | None, ticket_outcome: str,
) -> bool:
    """Mission réussie : ticket terminé, conforme, sans blocage de revue, outcome succeeded."""
    if ticket is None or _status_of(getattr(ticket, "status", "")) != "done":
        return False
    if str(ticket_outcome or "") != "succeeded":
        return False
    if mission_summary is not None:
        if not mission_summary.get("success"):
            return False
        if _int(mission_summary.get("review_blocks"), 0) > 0:
            return False
        total = _int(mission_summary.get("criteria_total"), 0)
        satisfied = _int(mission_summary.get("criteria_satisfied"), 0)
        if total > 0 and satisfied < total:
            return False
    return True


def _xp_case_key(task: Task, ticket: Ticket | None, requests: dict[str, Request]) -> str:
    raw = ""
    if ticket is not None:
        request_id = str(getattr(ticket, "request_id", "") or "")
        request = requests.get(request_id) if request_id else None
        if request is not None:
            raw = str(getattr(request, "text", "") or "")
        if not _normalised_text(raw):
            raw = str(getattr(ticket, "title", "") or "") or str(getattr(ticket, "goal", "") or "")
    if not _normalised_text(raw):
        raw = str(getattr(task, "title", "") or "")
    return f"{str(getattr(task, 'capability', '') or '')}|{_normalised_text(raw)}"


def _ticket_outcomes(store: Any, ticket_ids: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if not ticket_ids:
        return out
    try:
        from . import outcome as outcome_module
    except Exception:
        return out
    for ticket_id in ticket_ids:
        try:
            out[str(ticket_id)] = str(outcome_module.for_ticket(store, str(ticket_id)).get("outcome") or "")
        except Exception:
            out[str(ticket_id)] = ""
    return out


def _xp_ledger(
    xp_tasks: list[Task],
    missions: list[dict[str, Any]],
    tickets: dict[str, Ticket],
    context: dict[str, Any],
    rules: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    xp_rules = rules["xp"]
    mission_by_ticket = {str(mission["ticket_id"]): mission for mission in missions}
    tickets_by_id = context.get("tasks_by_ticket_all") or {}
    requests = context.get("requests") or {}
    runs_by_task = context.get("runs_by_task") or {}
    ticket_outcomes = context.get("ticket_outcomes") or {}
    seen_cases: dict[str, int] = {}
    seen_capabilities: set[str] = set()
    seen_task_ids: set[str] = set()
    ticket_task_xp: dict[str, int] = {}
    records: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    successful_tickets: dict[str, datetime] = {}
    ticket_criteria: dict[str, int] = {}
    sequence = 0
    min_dt = datetime.min.replace(tzinfo=UTC)

    ordered = sorted(
        xp_tasks,
        key=lambda task: (
            _parse_dt(getattr(task, "created_at", None)) or _parse_dt(getattr(task, "updated_at", None)) or min_dt,
            str(getattr(task, "ticket_id", "") or ""),
            str(getattr(task, "id", "") or ""),
        ),
    )
    for task in ordered:
        task_id = str(getattr(task, "id", "") or "")
        if task_id and task_id in seen_task_ids:
            # Une tâche relancée ou relue plusieurs fois ne compte qu'une seule fois (clé task.id).
            continue
        if task_id:
            seen_task_ids.add(task_id)
        ticket_id = str(getattr(task, "ticket_id", "") or "")
        ticket = tickets.get(ticket_id)
        capability = str(getattr(task, "capability", "") or "")
        task_title = str(getattr(task, "title", "") or "")
        ticket_title = str(getattr(ticket, "title", "") or task_title or ticket_id)
        mission_summary = mission_by_ticket.get(ticket_id)
        ticket_tasks = list(tickets_by_id.get(ticket_id) or [task])
        task_artifacts = _task_artifacts_for(task, context)
        verification = _task_verification(task, task_artifacts, ticket_tasks)
        runs_raw = max(
            1, _int(getattr(task, "attempts", 0), 0),
            _int(runs_by_task.get(task_id, 0), 0),
        )
        criteria_ticket = len(list(getattr(ticket, "acceptance", []) or [])) if ticket is not None else 0
        if mission_summary is not None:
            criteria_ticket = max(criteria_ticket, _int(mission_summary.get("criteria_total"), 0))
        ticket_criteria[ticket_id] = max(ticket_criteria.get(ticket_id, 0), criteria_ticket)
        capabilities_count = max(1, len({
            str(getattr(item, "capability", "") or "")
            for item in ticket_tasks if str(getattr(item, "capability", "") or "")
        }))
        if mission_summary is not None and mission_summary.get("complexity"):
            complexity = str(mission_summary["complexity"])
            complexity_basis = str(mission_summary.get("complexity_basis") or "")
        else:
            score = criteria_ticket + capabilities_count
            complexity = "complexe" if score >= 6 else "structurée" if score >= 3 else "simple"
            complexity_basis = "mesurée : nombre de critères du ticket et de capacités distinctes mobilisées"
        recorded = _parse_dt(getattr(task, "updated_at", None)) or _parse_dt(getattr(task, "created_at", None))
        order_stamp = _parse_dt(getattr(task, "created_at", None)) or recorded or min_dt
        criteria_total = _int(mission_summary.get("criteria_total"), criteria_ticket, 0) if mission_summary else criteria_ticket
        criteria_satisfied = _int(mission_summary.get("criteria_satisfied"), 0, 0) if mission_summary else 0
        entry: dict[str, Any] = {
            "kind": "task",
            "ticket_id": ticket_id,
            "ticket": ticket_id,
            "title": task_title or ticket_title,
            "ticket_title": ticket_title,
            "task_id": task_id,
            "task": task_id,
            "task_title": task_title,
            "capability": capability,
            "points": 0,
            "xp": 0,
            "terms": [],
            "success": _status_of(getattr(task, "status", "")) == "succeeded",
            "task_status": _status_of(getattr(task, "status", "")),
            "verified": bool(verification["verified"]),
            "refused": bool(verification["refused"]),
            "validated": bool(verification["validated"]),
            "validator": str(verification["validator"]),
            "counted": bool(verification["counted"]),
            "verification": str(verification["reason"]),
            "recorded_at": _iso(recorded),
            "criteria_satisfied": criteria_satisfied,
            "criteria_total": criteria_total,
            "methods_used": len(mission_summary["method_ids_used"]) if mission_summary else 0,
            "complexity": complexity,
            "complexity_basis": complexity_basis,
            "runs": runs_raw,
            "quality": verification["quality"] if verification["verified"] else None,
            "repeat_count": 0,
            "repeat_signature": _xp_case_key(task, ticket, requests),
        }
        sequence += 1
        status = _status_of(getattr(task, "status", ""))
        if status != "succeeded":
            entry.update({"validated": False, "validator": "tâche non réussie", "counted": False})
            entry["terms"] = [{
                "label": "Tâche non réussie",
                "points": 0,
                "fact": f"Aucun XP attribué : tâche au statut {status or 'inconnu'}.",
            }]
            records.append(((order_stamp, 0, ticket_id, task_id, sequence), entry))
            continue
        if verification["refused"]:
            entry.update({
                "validated": False, "validator": str(verification["validator"]), "counted": False,
            })
            entry["terms"] = [{
                "label": "Refusée par sa vérification",
                "points": 0,
                "fact": "Refusée par sa vérification : " + str(verification["reason"]) + ".",
            }]
            records.append(((order_stamp, 0, ticket_id, task_id, sequence), entry))
            continue
        if not verification["validated"]:
            non_validated_reason = str(
                verification.get("reason") or "non validée : aucun validateur observé"
            )
            non_validated_validator = str(
                verification.get("validator") or "aucun validateur observé"
            )
            entry.update({
                "validated": False, "validator": non_validated_validator, "counted": False,
                "verified": False, "reason": non_validated_reason,
            })
            entry["terms"] = [{
                "label": "Non validée",
                "points": 0,
                "fact": non_validated_reason + ". Aucun XP attribué et tâche non comptée pour le niveau.",
            }]
            records.append(((order_stamp, 0, ticket_id, task_id, sequence), entry))
            continue

        case_key = entry["repeat_signature"]
        repeat_index = seen_cases.get(case_key, 0)
        repeat_decay = float(xp_rules["repeat_decay"])
        repeat_floor = float(xp_rules["repeat_floor"])
        repeat_factor = max(repeat_floor, repeat_decay ** repeat_index) if repeat_index > 0 else 1.0
        runs_counted = min(runs_raw, int(xp_rules["max_runs_counted"]))
        max_bonus = float(xp_rules["max_difficulty_bonus"])
        difficulty_raw = (
            runs_counted * float(xp_rules["difficulty_run_weight"])
            + criteria_ticket * float(xp_rules["difficulty_criterion_weight"])
            + capabilities_count * float(xp_rules["difficulty_capability_weight"])
        )
        difficulty_raw = max(0.0, difficulty_raw)
        difficulty_ratio = min(1.0, difficulty_raw / max_bonus) if max_bonus > 0 else 0.0
        difficulty_percent = int(round(difficulty_ratio * 100))
        base_min = int(xp_rules["base_min"])
        base_max = int(xp_rules["base_max"])
        base_points = base_min + int(round((base_max - base_min) * difficulty_ratio))
        quality_score = (
            max(0.0, min(1.0, float(verification["quality"])))
            if verification["verified"] and verification["quality"] is not None else None
        )
        quality_factor = 0.5 + 0.5 * quality_score if quality_score is not None else 1.0
        quality_points = int(round(base_points * quality_factor)) - base_points
        exact_after_repeat = (base_points * quality_factor) * repeat_factor
        first_capability_success = capability not in seen_capabilities
        novelty_points = int(xp_rules["novelty_bonus"]) if first_capability_success else 0
        if first_capability_success:
            seen_capabilities.add(capability)
        total = max(1, int(round(exact_after_repeat + novelty_points)))
        repeat_points = (
            int(round(exact_after_repeat)) - (base_points + quality_points)
            if repeat_index > 0 else None
        )
        displayed_sum = base_points + quality_points + (repeat_points or 0) + novelty_points
        residual = total - displayed_sum
        if residual:
            if repeat_points is not None:
                repeat_points += residual
            else:
                base_points += residual
        terms: list[dict[str, Any]] = []
        base_fact = (
            (
                f"Tâche réussie et vérifiée « {task_title} » sur la capacité {capability} "
                f"({verification['reason']})."
                if verification["verified"] else
                f"Tâche réussie « {task_title} » sur la capacité {capability} ; "
                "vérification propre : aucune objection observée."
            )
            + f" Difficulté mesurée : {runs_raw} exécution(s) (comptées {runs_counted}/{int(xp_rules['max_runs_counted'])}), "
            f"{criteria_ticket} critère(s) du ticket, {capabilities_count} capacité(s) distincte(s) mobilisée(s) : "
            f"ratio {difficulty_percent}/100 ; base {base_min}..{base_max} XP, sans doublement."
        )
        if residual and repeat_points is None:
            base_fact += f" Écart d'arrondi absorbé dans la base ({residual:+d} XP)."
        terms.append({
            "label": f"Base (difficulté mesurée {difficulty_percent}/100)",
            "points": base_points,
            "fact": base_fact,
        })
        terms.append({
            "label": "Qualité",
            "points": quality_points,
            "fact": (
                f"Qualité acceptée {quality_score:.2f} ({verification['quality_source'] or 'score disponible'}) : "
                f"facteur continu {quality_factor:.2f} (0.50..1.00)."
                if quality_score is not None else
                "Qualité non évaluée : accepté sans score ou vérification propre sans objection, facteur neutre 1.00."
            ),
        })
        if repeat_points is not None:
            repeat_fact = (
                f"Cas identique déjà crédité {repeat_index} fois pour cet agent (même capacité et même titre normalisé) : "
                f"facteur {repeat_factor:.2f} (décroissance {repeat_decay}, plancher {repeat_floor}), réduction affichée. "
                "Termes arrondis à l'entier : l'écart d'arrondi est absorbé dans ce terme de répétition."
            )
            if residual:
                repeat_fact += f" Écart d'arrondi/plancher absorbé dans la répétition ({residual:+d} XP)."
            if exact_after_repeat + novelty_points < 1:
                repeat_fact += " Plancher de 1 XP appliqué à une tâche réussie et vérifiée."
            terms.append({
                "label": "Répétition",
                "points": repeat_points,
                "fact": repeat_fact,
            })
        if first_capability_success and novelty_points > 0:
            novelty_fact = (
                f"Première réussite vérifiée de la capacité {capability} par cet agent : "
                f"bonus de nouveauté {novelty_points} XP."
            )
        elif first_capability_success:
            novelty_fact = "Bonus de nouveauté désactivé par les règles (xp.novelty_bonus = 0)."
        else:
            novelty_fact = (
                f"Capacité {capability} déjà créditée avec succès par cet agent : "
                "aucun bonus de nouveauté."
            )
        terms.append({
            "label": "Nouveauté",
            "points": novelty_points,
            "fact": novelty_fact,
        })
        if not verification["verified"]:
            terms.append({
                "label": "Vérification propre",
                "points": 0,
                "fact": (
                    "Vérification propre : aucune objection observée. Le contrat du composant valide sa sortie ; "
                    "aucun facteur de réduction n'est appliqué."
                ),
            })
        gross_total = total
        ticket_accumulated = ticket_task_xp.get(ticket_id, 0) if ticket_id else 0
        cap_limit = int(xp_rules["max_task_xp_per_ticket"])
        capped_reason: str | None = None
        if cap_limit > 0 and ticket_id:
            remaining = max(0, cap_limit - ticket_accumulated)
            if gross_total > remaining:
                cap_fact = (
                    f"Plafond par mission atteint : {cap_limit} XP maximum par agent et par ticket ; "
                    f"{ticket_accumulated} XP déjà crédités sur ce ticket ; tâche créditée {remaining} XP "
                    f"au lieu de {gross_total} XP."
                )
                terms.append({
                    "label": "Plafond par mission atteint",
                    "points": remaining - gross_total,
                    "fact": cap_fact,
                })
                capped_reason = cap_fact
                total = remaining
            else:
                total = gross_total
            ticket_task_xp[ticket_id] = ticket_accumulated + total
        else:
            total = gross_total
        entry.update({
            "points": total,
            "xp": total,
            "terms": terms,
            "runs": runs_raw,
            "quality": quality_score,
            "repeat_count": repeat_index,
            "verified": bool(verification["verified"]),
            "validated": True,
            "validator": str(verification["validator"]),
            "counted": True,
            "reason": capped_reason,
        })
        seen_cases[case_key] = repeat_index + 1
        if ticket_id:
            stamp = recorded or order_stamp
            current_stamp = successful_tickets.get(ticket_id)
            successful_tickets[ticket_id] = stamp if current_stamp is None else max(current_stamp, stamp)
        records.append(((order_stamp, 0, ticket_id, task_id, sequence), entry))

    # Bonus de mission réussie : une ligne distincte par agent participant et par ticket.
    for ticket_id in sorted(successful_tickets, key=lambda tid: (successful_tickets[tid], tid)):
        ticket = tickets.get(ticket_id)
        mission_summary = mission_by_ticket.get(ticket_id)
        ticket_outcome = str(ticket_outcomes.get(ticket_id) or "")
        if not _mission_succeeded(ticket, mission_summary, ticket_outcome):
            continue
        ticket_title = str(getattr(ticket, "title", "") or ticket_id)
        criteria_counted = max(
            ticket_criteria.get(ticket_id, 0),
            len(list(getattr(ticket, "acceptance", []) or [])) if ticket is not None else 0,
            _int(mission_summary.get("criteria_total"), 0) if mission_summary else 0,
        )
        mission_bonus = int(xp_rules["mission_bonus"])
        bonus_terms: list[dict[str, Any]] = []
        if mission_bonus > 0:
            bonus_terms.append({
                "label": "Bonus de mission",
                "points": mission_bonus,
                "fact": (
                    "Mission réussie (ticket terminé, critères satisfaits, aucun blocage de revue, "
                    "outcome succeeded) : bonus fixe pour cet agent ayant participé avec au moins une tâche réussie et validée, "
                    "une seule fois par agent et par ticket, hors plafond par mission."
                ),
            })
        if not bonus_terms:
            bonus_terms.append({
                "label": "Bonus de mission",
                "points": 0,
                "fact": "Mission réussie, mais le bonus de mission est désactivé par les règles.",
            })
        bonus_points = _points(sum(int(term["points"]) for term in bonus_terms))
        mission_recorded = mission_summary.get("_recorded_at") if mission_summary else None
        stamp_candidates = [
            successful_tickets[ticket_id],
            _parse_dt(getattr(ticket, "updated_at", None)),
            _parse_dt(getattr(ticket, "created_at", None)),
            mission_recorded,
        ]
        bonus_stamp = max((stamp for stamp in stamp_candidates if stamp is not None), default=min_dt)
        criteria_total = _int(mission_summary.get("criteria_total"), criteria_counted, 0) if mission_summary else criteria_counted
        criteria_satisfied = _int(mission_summary.get("criteria_satisfied"), criteria_total, 0) if mission_summary else criteria_total
        bonus_entry: dict[str, Any] = {
            "kind": "mission_bonus",
            "ticket_id": ticket_id,
            "ticket": ticket_id,
            "title": ticket_title,
            "ticket_title": ticket_title,
            "task_id": "",
            "task": "",
            "task_title": "",
            "capability": "",
            "points": bonus_points,
            "xp": bonus_points,
            "terms": bonus_terms,
            "success": True,
            "verified": True,
            "refused": False,
            "validated": True,
            "validator": "mission réussie : au moins une tâche réussie et validée",
            "counted": True,
            "verification": "mission réussie : ticket terminé, critères satisfaits, aucun blocage de revue, outcome succeeded",
            "recorded_at": _iso(bonus_stamp),
            "criteria_satisfied": criteria_satisfied,
            "criteria_total": criteria_total,
            "methods_used": len(mission_summary["method_ids_used"]) if mission_summary else 0,
            "complexity": str(mission_summary.get("complexity") or "") if mission_summary else "",
            "complexity_basis": str(mission_summary.get("complexity_basis") or "") if mission_summary else "",
            "runs": 0,
            "quality": None,
            "repeat_count": 0,
            "repeat_signature": "",
        }
        sequence += 1
        records.append(((bonus_stamp, 1, ticket_id, "", sequence), bonus_entry))

    records.sort(key=lambda item: item[0])
    ledger = [entry for _, entry in records]
    return ledger, _points(sum(int(entry["points"]) for entry in ledger))


def _task_failure_reason(task: Task, entry: dict[str, Any] | None, store: Any) -> str:
    if entry is not None and entry.get("refused"):
        signal = str(entry.get("verification") or "").strip()
        return "refusée par sa vérification" + (f" : {signal}" if signal else "")
    reason = str(getattr(task, "status_reason", "") or "").strip()
    if reason:
        return reason[:240]
    try:
        runs = list(store.find(Run, task_id=task.id))
    except Exception:
        runs = []
    for run in reversed(runs):
        error = str(getattr(run, "error", "") or "").strip()
        if error:
            return error.splitlines()[0][:240]
    if entry is not None:
        terms = entry.get("terms") or []
        if terms and isinstance(terms[0], dict) and str(terms[0].get("fact") or "").strip():
            return str(terms[0]["fact"]).strip()[:240]
    status = _status_of(getattr(task, "status", ""))
    return f"tâche non réussie (statut {status or 'inconnu'})"


def ticket_task_agents(
    home: str | Path, store: Any, ticket_id: str, rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Agent et récompense de chaque tâche d'un ticket, lus depuis le ledger d'XP existant.

    Aucune formule n'est recalculée ici : le ledger par agent de ``_xp_ledger`` est
    réutilisé tel quel, puis ses lignes sont rattachées aux tâches du ticket. Lecture
    seule : aucune ancienne donnée n'est modifiée.
    """
    store.require(Ticket, ticket_id)  # refuse un ticket inconnu, sans jamais le modifier
    if rules is None:
        resolved_rules, _source = load_rules(home)
    else:
        resolved_rules = _normalise_rules(rules if isinstance(rules, dict) else {})
    context = _collect_context(home, store, capability_providers=None)
    profiles = context["profiles"]
    profile_by_id = context["profile_by_id"]
    tasks = sorted(
        list(store.find(Task, ticket_id=ticket_id)),
        key=lambda task: (
            _parse_dt(getattr(task, "created_at", None))
            or _parse_dt(getattr(task, "updated_at", None))
            or datetime.min.replace(tzinfo=UTC),
            str(getattr(task, "id", "") or ""),
        ),
    )
    task_entries: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    bonus_by_agent: dict[str, dict[str, Any]] = {}
    last_success_task: dict[str, str] = {}
    ledger_by_agent: dict[str, list[dict[str, Any]]] = {}
    for profile in profiles:
        agent_id = str(profile.get("agent_id") or "")
        if not agent_id:
            continue
        missions, _tasks_by_ticket = _normalised_missions(
            profile, context["tasks_by_agent"].get(agent_id, []), context["tickets"],
        )
        ledger, _total = _xp_ledger(
            list(context["xp_tasks_by_agent"].get(agent_id, [])),
            missions, context["tickets"], context, resolved_rules,
        )
        for entry in ledger:
            if str(entry.get("ticket_id") or "") != ticket_id:
                continue
            ledger_by_agent.setdefault(agent_id, []).append(entry)
            if entry.get("kind") == "mission_bonus":
                bonus_by_agent[agent_id] = {
                    "points": entry.get("points", 0),
                    "terms": list(entry.get("terms") or []),
                }
            elif entry.get("kind") == "task":
                task_id = str(entry.get("task_id") or "")
                if not task_id:
                    continue
                task_entries.setdefault(task_id, []).append((agent_id, entry))
                if entry.get("counted"):
                    last_success_task[agent_id] = task_id

    task_agents: dict[str, dict[str, Any]] = {}
    for task in tasks:
        task_id = str(getattr(task, "id", "") or "")
        params = task.params if isinstance(task.params, dict) else {}
        explicit_ids = _as_agent_ids(params.get("agent_id") or getattr(task, "agent_id", ""))
        explicit_id = explicit_ids[0] if explicit_ids else ""
        expert_label, expert_key = agent_roster.task_expert_request(task, home=home)
        resolved_explicit_id = explicit_id
        if explicit_id and explicit_id in profile_by_id:
            resolved_explicit_id = agent_roster._canonical_profile_id(explicit_id, profile_by_id)
        domain_profile = (
            agent_roster.find_expert_profile(home, expert_label, profiles=profiles)
            if expert_key and not resolved_explicit_id else None
        )
        missing_expert = False
        hits = task_entries.get(task_id, [])
        hit_by_agent = {agent_id: entry for agent_id, entry in hits}
        found_profile: dict[str, Any] | None = None
        entry: dict[str, Any] | None = None
        if resolved_explicit_id:
            if resolved_explicit_id in hit_by_agent:
                agent_id, attribution, entry = resolved_explicit_id, "explicite", hit_by_agent[resolved_explicit_id]
            elif hits:
                agent_id, entry = hits[0]
                attribution = "par_capacite"
            else:
                agent_id, attribution = resolved_explicit_id, "explicite"
        elif expert_key:
            if isinstance(domain_profile, dict) and str(domain_profile.get("agent_id") or "").strip():
                agent_id = str(domain_profile.get("agent_id") or "").strip()
                found_profile = domain_profile
                entry = hit_by_agent.get(agent_id)
                attribution = "par_domaine"
            else:
                agent_id, found_profile, entry = None, None, None
                attribution = "aucun"
                missing_expert = True
        elif hits:
            candidate_profile = agent_roster.agent_for_capability(
                home, str(getattr(task, "capability", "") or ""),
            )
            preferred = (
                str(candidate_profile.get("agent_id") or "")
                if isinstance(candidate_profile, dict) else ""
            )
            if preferred and preferred in hit_by_agent:
                agent_id, entry = preferred, hit_by_agent[preferred]
                found_profile = candidate_profile
            else:
                agent_id, entry = hits[0]
            attribution = "par_capacite"
        else:
            found_profile = agent_roster.agent_for_capability(home, str(getattr(task, "capability", "") or ""))
            if isinstance(found_profile, dict) and str(found_profile.get("agent_id") or "").strip():
                agent_id = str(found_profile.get("agent_id") or "").strip()
                attribution = "par_capacite"
            else:
                agent_id, attribution = None, "aucun"
        profile = found_profile if found_profile is not None else (
            profile_by_id.get(agent_id) if agent_id else None
        )
        if agent_id and profile is None and not resolved_explicit_id and not hits and not missing_expert:
            profile = agent_roster.agent_for_capability(home, str(getattr(task, "capability", "") or ""))
        agent_name = ""
        agent_role = ""
        agent_note = ""
        if missing_expert:
            agent_title = expert_label or agent_id
            agent_role = expert_label
            agent_note = "fiche d'expert à créer"
            profession_id = ""
        elif agent_id and profile is not None:
            profession = profile.get("profession") or {}
            agent_title = str(profession.get("title") or agent_id)
            profession_id = str(profession.get("id") or "")
            identity = agent_profiles.agent_identity(profile, home=home)
            agent_name = identity["name"]
            agent_role = identity["role"] or agent_title
        else:
            agent_title = agent_id
            profession_id = ""
        status = _status_of(getattr(task, "status", ""))
        xp: int | float | None
        reward: dict[str, Any] | None = None
        reason: str | None = None
        refused_flag = False
        validated = False
        validator = "aucun validateur observé"
        counted = False
        if status == "succeeded":
            if entry is not None and entry.get("validated"):
                xp = entry.get("xp", entry.get("points", 0))
                reward = {
                    "points": entry.get("points", xp),
                    "terms": list(entry.get("terms") or []),
                }
                reason = entry.get("reason") or None
                validated = True
                validator = str(entry.get("validator") or "validateur observé")
                counted = True
            elif entry is not None and entry.get("refused"):
                xp = 0
                reason = _task_failure_reason(task, entry, store)
                validated = False
                validator = str(entry.get("validator") or reason)
                counted = False
                refused_flag = True
            elif entry is not None:
                xp = 0
                reason = str(entry.get("reason") or "non validée : aucun validateur observé")
                validated = False
                validator = str(entry.get("validator") or "aucun validateur observé")
                counted = False
            else:
                xp = 0
                if agent_id is None:
                    reason = "fiche d'expert à créer" if missing_expert else "aucun agent porteur de la capacité"
                else:
                    reason = "non validée : aucun validateur observé"
                validated = False
                validator = "aucun validateur observé"
                counted = False
        elif status in ("failed", "blocked", "cancelled"):
            xp = 0
            reason = _task_failure_reason(task, entry, store)
            validated = False
            validator = "tâche non réussie"
            counted = False
        else:
            xp = None
            validated = False
            validator = ""
            counted = False
        mission_bonus = None
        if (
            agent_id and last_success_task.get(agent_id) == task_id
            and agent_id in bonus_by_agent
        ):
            mission_bonus = dict(bonus_by_agent[agent_id])
        task_agents[task_id] = {
            "agent_id": agent_id,
            "agent_title": agent_title,
            "agent_name": agent_name,
            "agent_role": agent_role,
            "expert_profile_missing": missing_expert,
            "agent_note": agent_note,
            "profession_id": profession_id,
            "attribution": attribution,
            "status": status,
            "xp": xp,
            "reward": reward,
            "reason": reason,
            "refused": refused_flag,
            "validated": validated,
            "validator": validator,
            "counted": counted,
            "mission_bonus": mission_bonus,
        }

    participant_ids = {
        str(item["agent_id"]) for item in task_agents.values() if item.get("agent_id")
    } | set(bonus_by_agent)
    participants: list[dict[str, Any]] = []
    for agent_id in sorted(participant_ids):
        entries = ledger_by_agent.get(agent_id, [])
        task_xp_total = int(sum(
            int(entry.get("points") or 0)
            for entry in entries if entry.get("kind") == "task"
        ))
        bonus_points = int(sum(
            int(entry.get("points") or 0)
            for entry in entries if entry.get("kind") == "mission_bonus"
        ))
        if agent_id in bonus_by_agent and not any(
            entry.get("kind") == "mission_bonus" for entry in entries
        ):
            bonus_points = int(bonus_by_agent[agent_id].get("points") or 0)
        total = task_xp_total + bonus_points
        profile = profile_by_id.get(agent_id) or {}
        profession = profile.get("profession") or {}
        identity = agent_profiles.agent_identity(profile, home=home) if profile else {"name": "", "role": ""}
        participants.append({
            "agent_id": agent_id,
            "agent_title": str(profession.get("title") or agent_id),
            "agent_name": identity["name"],
            "agent_role": identity["role"] or str(profession.get("title") or agent_id),
            "profession_id": str(profession.get("id") or ""),
            "task_xp_total": task_xp_total,
            "mission_bonus": bonus_points,
            "total": total,
        })
    participants.sort(key=lambda row: (-row["total"], str(row["agent_id"])))
    return {
        "task_agents": task_agents,
        "participants": participants,
        "bonus_by_agent": bonus_by_agent,
    }


def _level_metrics(
    successes: int, missions: int, mastered_skills: int, mastered_domains: int, transmissible: int,
    *, validated_tasks: int = 0, xp_points: int = 0, missions_participated: int = 0,
) -> dict[str, Any]:
    reliability = successes / missions if missions else 0.0
    return {
        "successful_missions": successes,
        "reliability": round(reliability, 4),
        "mastered_skills": mastered_skills,
        "mastered_domains": mastered_domains,
        "transmissible_methods": transmissible,
        "validated_tasks": validated_tasks,
        "xp_points": xp_points,
        "missions_participated": missions_participated,
    }


def _level_state(metrics: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    levels = sorted(rules["levels"], key=lambda item: int(item["level"]))
    reached = levels[0]
    for level in levels:
        if all(
            metrics.get(metric_key, 0) >= int(level.get(key, 0))
            for key, (_label, metric_key, _kind) in LEVEL_CRITERIA_LABELS.items()
        ):
            reached = level
        else:
            break  # pas de saut : un palier non rempli arrête la progression
    next_level = next((level for level in levels if int(level["level"]) > int(reached["level"])), None)
    requirements: list[dict[str, Any]] = []
    percent = 100
    if next_level is not None:
        ratios = []
        for key, (label, metric, kind) in LEVEL_CRITERIA_LABELS.items():
            threshold = int(next_level.get(key, 0))
            value = metrics.get(metric, 0)
            met = value >= threshold
            ratio = 1.0 if not threshold else min(1.0, float(value) / float(threshold))
            ratios.append(ratio)
            requirements.append({
                "key": key, "label": label, "metric": metric, "kind": kind,
                "value": value, "threshold": threshold, "met": met,
                "missing": max(0, threshold - value),
            })
        percent = int(round(100 * sum(ratios) / len(ratios))) if ratios else 100
    legacy_basis = [
        {"label": "Missions réussies", "value": metrics["successful_missions"], "information": True},
        {"label": "Fiabilité observée", "value": metrics["reliability"], "kind": "ratio", "information": True},
        {"label": "Compétences maîtrisées", "value": metrics["mastered_skills"], "information": True},
        {"label": "Domaines maîtrisés", "value": metrics["mastered_domains"], "information": True},
        {"label": "Méthodes réutilisables", "value": metrics["transmissible_methods"], "information": True},
    ]
    basis = [
        {"label": "Tâches validées", "value": metrics["validated_tasks"]},
        {"label": "Points d’XP", "value": metrics["xp_points"]},
        {"label": "Missions réussies auxquelles l’agent a participé", "value": metrics["missions_participated"]},
        *legacy_basis,
    ]
    return {
        "number": int(reached["level"]),
        "label": str(reached["label"]),
        "next": {
            "number": int(next_level["level"]),
            "label": str(next_level["label"]),
            "requirements": requirements,
            "percent": percent,
        } if next_level else None,
        "basis": basis,
        "maturity": {
            "information_seule": True,
            "successful_missions": metrics["successful_missions"],
            "reliability": metrics["reliability"],
            "mastered_skills": metrics["mastered_skills"],
            "mastered_domains": metrics["mastered_domains"],
            "transmissible_methods": metrics["transmissible_methods"],
            "basis": legacy_basis,
            "note": (
                "Ancienne grille conservée comme information de fiche (missions réussies, "
                "compétences maîtrisées, fiabilité, domaines, méthodes) ; elle ne conditionne plus le niveau."
            ),
        },
        "note": (
            "Le niveau exige des tâches réussies et validées, un total de points d’XP et, aux paliers "
            "supérieurs, des missions réussies auxquelles l’agent a participé. Les autres faits restent "
            "des informations de fiche."
        ),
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
    all_tasks = list(store.find(Task))
    tasks_by_ticket_all: dict[str, list[Task]] = {}
    for task in all_tasks:
        tasks_by_ticket_all.setdefault(str(task.ticket_id), []).append(task)
        params = task.params if isinstance(task.params, dict) else {}
        for agent_id in _as_agent_ids(params.get("agent_id") or getattr(task, "agent_id", "")):
            if agent_id in tasks_by_agent:
                tasks_by_agent[agent_id].append(task)
    xp_tasks_by_agent = agent_roster._tasks_by_agent(store, profiles, home=home)
    artifacts_by_task: dict[str, list[Artifact]] = {}
    artifacts_by_id: dict[str, Artifact] = {}
    try:
        artifacts = list(store.find(Artifact))
    except Exception:
        artifacts = []
    for artifact in artifacts:
        artifact_id = str(getattr(artifact, "id", "") or "")
        if artifact_id:
            artifacts_by_id[artifact_id] = artifact
        task_id = str(getattr(artifact, "task_id", "") or "")
        if task_id:
            artifacts_by_task.setdefault(task_id, []).append(artifact)
    runs_by_task: dict[str, int] = {}
    try:
        runs = list(store.find(Run))
    except Exception:
        runs = []
    for run in runs:
        task_id = str(getattr(run, "task_id", "") or "")
        if task_id:
            runs_by_task[task_id] = runs_by_task.get(task_id, 0) + 1
    requests: dict[str, Request] = {}
    try:
        requests = {str(request.id): request for request in store.find(Request)}
    except Exception:
        requests = {}
    xp_ticket_ids = sorted({
        str(getattr(task, "ticket_id", "") or "")
        for tasks in xp_tasks_by_agent.values() for task in tasks
        if str(getattr(task, "ticket_id", "") or "")
    })
    ticket_outcomes = _ticket_outcomes(store, xp_ticket_ids)
    return {
        "home": Path(home), "providers": capability_providers, "profiles": profiles,
        "profile_by_id": profile_by_id, "histories": histories, "tickets": tickets,
        "tasks_by_agent": tasks_by_agent, "xp_tasks_by_agent": xp_tasks_by_agent,
        "all_tasks": all_tasks, "tasks_by_ticket_all": tasks_by_ticket_all,
        "artifacts_by_task": artifacts_by_task, "artifacts_by_id": artifacts_by_id,
        "runs_by_task": runs_by_task, "requests": requests, "ticket_outcomes": ticket_outcomes,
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
            "withdrawn": bool(method.get("withdrawn")),
        })
    live = [item for item in methods if not item["withdrawn"]]
    return {
        "methods": methods,
        "trusted_count": sum(1 for item in live if item["status"] in TRUSTED_METHODS),
        "transmissible_count": sum(1 for item in live if item["status"] == "reusable"),
        "contested_count": sum(1 for item in live if item["status"] == "contested"),
    }


def _current_mission(agent_id: str, tasks: list[Task], tickets: dict[str, Ticket]) -> dict[str, Any] | None:
    """Ce que l'agent fait réellement à cet instant : une tâche au statut ``running`` d'une mission en cours.

    Une tâche seulement planifiée (pending/ready) ne compte pas : c'est une prochaine mission, voir ``_next_mission``.
    """
    final_tickets = {"done", "failed", "cancelled", "interrupted"}
    running = []
    for task in tasks:
        ticket = tickets.get(task.ticket_id)
        if str(task.status) != "running" or ticket is None or str(ticket.status) in final_tickets:
            continue
        running.append((task, ticket))
    if not running:
        return None
    running.sort(key=lambda pair: -(_parse_dt(pair[0].updated_at) or datetime.min.replace(tzinfo=UTC)).timestamp())
    task, ticket = running[0]
    stamp = _parse_dt(task.updated_at)
    return {
        "ticket_id": ticket.id, "title": ticket.title, "status": str(ticket.status),
        "task_id": task.id, "task_title": task.title, "task_titles": [t.title for t, _ in running],
        "capabilities": sorted({t.capability for t, _ in running}), "states": ["running"], "state": "running",
        "updated_at": _iso(stamp), "priority": ticket.priority, "running_count": len(running),
    }


def _next_mission(tasks: list[Task], tickets: dict[str, Ticket]) -> dict[str, Any] | None:
    """La prochaine tâche de l'agent dans la file (prête avant à venir) d'une mission active (jamais en pause)."""
    rows = []
    for task in tasks:
        ticket = tickets.get(task.ticket_id)
        if ticket is None or str(ticket.status) != "active":
            continue
        status = str(task.status)
        if status not in ("ready", "pending"):
            continue
        stamp = _parse_dt(task.updated_at) or datetime.min.replace(tzinfo=UTC)
        rows.append((0 if status == "ready" else 1, ticket.priority, -stamp.timestamp(), task, ticket))
    if not rows:
        return None
    rows.sort(key=lambda row: row[:3])
    _a, _b, _c, task, ticket = rows[0]
    return {
        "ticket_id": ticket.id, "title": ticket.title, "task_id": task.id, "task_title": task.title,
        "capability": task.capability, "state": str(task.status),
        "queued_tasks": len(rows), "queued_missions": len({row[4].id for row in rows}),
    }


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
        "agent_name": other.get("agent_name") or other["name"],
        "agent_role": other.get("agent_role") or other.get("role") or "",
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
    skill = next((item for item in (agent.get("skills") or []) if item["capability"] == capability), None)
    thresholds = skill["thresholds"] if skill else {
        "min_successes": 2, "min_distinct_requests": 2, "min_reliability": 0.67,
    }
    blocked = _howto_blocked(skill, provider, availability, agent["agent_id"], label)
    primary = _howto_primary(capability, label)
    howto = _howto(
        [
            f"Préparer une demande dans le compositeur de l’Accueil pour « {label} ».",
            f"Relire puis lancer la demande avec l’agent {agent['name']} sur un cas nouveau.",
            f"Réunir de nouvelles preuves sur cette capacité : {thresholds['min_successes']} réussite(s) sur "
            f"{thresholds['min_distinct_requests']} demande(s) distincte(s).",
        ],
        primary,
        (
            f"Nouvelles preuves sur « {label} » enregistrées après l’ouverture de la mission : "
            f"{thresholds['min_successes']} réussite(s) sur {thresholds['min_distinct_requests']} demande(s) distincte(s), "
            f"fiabilité ≥ {_pct_text(thresholds['min_reliability'])}."
        ),
        None if blocked is not None else 0,
        blocked,
    )
    return {
        "text": text, "capability": capability, "providers": provider,
        "available": provider["state"] != "a_couvrir",
        "example_task": example or None, "availability": availability,
        "howto": howto,
    }


def _howto(
    steps: list[str], primary: dict[str, Any], validation: str,
    current_step: int | None = None, blocked: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "steps": [str(step) for step in steps],
        "primary": primary,
        "validation": str(validation),
        "current_step": current_step,
        "blocked": blocked,
    }


def _pct_text(value: Any) -> str:
    return f"{round(float(value or 0) * 100)} %"


def _capability_prompt_and_domain(capability: str, title: str) -> tuple[str, str | None]:
    """Texte de demande fondé sur la capacité ; réutilise les départs réels du parcours."""
    from . import parcours as parcours_module

    domain = None
    for domain_id in parcours_module._CAPABILITY_DOMAINS.get(capability, []):
        domain = next((item for item in parcours_module.DOMAINS if item["id"] == domain_id), None)
        if domain is not None:
            break
    if domain is not None:
        route = None
        for candidate in domain["routes"]:
            spec = parcours_module.tax.get(candidate) or {}
            names = {candidate, *[str(x) for x in spec.get("satisfied_by") or []]}
            if capability in names:
                route = candidate
                break
        if route is None and domain["routes"]:
            route = domain["routes"][0]
        starter = parcours_module.STARTERS.get(route or "")
        if starter and starter.get("prompt"):
            return str(starter["prompt"]), str(domain["id"])
    return (
        f"Prépare une mission pour « {title} » sur un cas nouveau : décris le résultat attendu, "
        "les contraintes et ce qui prouve que c’est réussi.",
        None,
    )


def _howto_primary(capability: str, title: str, label: str = "Préparer la demande") -> dict[str, Any]:
    prompt, domain_id = _capability_prompt_and_domain(capability, title)
    primary = {"label": label, "kind": "prefill", "capability": capability, "prompt": prompt}
    if domain_id:
        primary["domain_id"] = domain_id
    return primary


def _howto_blocked(
    skill: dict[str, Any] | None, provider: dict[str, Any] | None, availability: str,
    agent_id: str, title: str,
) -> dict[str, Any] | None:
    if skill is not None and skill.get("state") == "verrouillee":
        missing = [str(item) for item in skill.get("missing_prerequisites") or []]
        first = _capability_title(missing[0]) if missing else "le prérequis"
        return {
            "reason": str(skill.get("reason") or f"Prérequis non maîtrisés : {first}."),
            "unblock": f"Commencer par le palier « {first} » avant cette mission.",
            "href": f"#/agents/{agent_id}",
        }
    if provider is not None and provider.get("state") == "a_couvrir":
        reason = str(availability or f"Aucun fournisseur n’est disponible dans le registre pour « {title} ».")
        return {
            "reason": reason,
            "unblock": f"Connecter ou enregistrer un fournisseur pour « {title} » dans Compétences.",
            "href": "#/components",
        }
    return None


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
        "howto": suggestion["howto"],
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
        observer_primary = {"label": "Ouvrir la fiche de l’agent", "kind": "link", "href": f"#/agents/{agent['agent_id']}"}
        programs = [{
            "id": f"{agent['agent_id']}:observer", "kind": "observer", "priority": 4,
            "title": "Observer avant de recommander", "why": "La fiche ne contient encore ni manque déclaré ni pratique exploitable.",
            "agent_id": agent["agent_id"], "agent_name": agent["name"], "capability": "",
            "capability_title": "", "mission": None, "quest": None, "validation": None,
            "current": None,
            "howto": _howto(
                [
                    "Confier à l’agent une mission observée sur une capacité de sa fiche.",
                    "Enregistrer le résultat réel dans sa fiche.",
                    "Revenir lire les recommandations calculées.",
                ],
                observer_primary,
                "Une mission observée réussie dans la fiche suffit à calculer une première recommandation.",
                0,
                None,
            ),
        }]
    return {
        "programs": programs,
        "summary": (
            f"{len(programs)} action(s) prioritaire(s), calculées à partir des preuves de la fiche et des missions observées."
            if programs else "Aucune action recommandable pour l’instant."
        ),
        "sources": ["compétences et manques de la fiche", "missions réussies et échouées", "capacités des tâches attribuées", "registre des fournisseurs"],
    }


def _participations(
    xp_ledger: list[dict[str, Any]], tickets: dict[str, Ticket],
    context: dict[str, Any], missions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Missions auxquelles l'agent a participé, calculées depuis le MÊME registre d'XP que ses points.

    Une ligne par ticket où l'agent a au moins une tâche (en cours, réussie, ratée) : statut de la
    mission, tâches réussies et validées sur demandées, points gagnés. Lecture seule, aucun second calcul.
    """
    ticket_outcomes = context.get("ticket_outcomes") or {}
    mission_by_ticket = {str(mission["ticket_id"]): mission for mission in missions}
    rows: dict[str, dict[str, Any]] = {}
    orphan_validated = orphan_requested = 0
    for entry in xp_ledger:
        kind = entry.get("kind")
        ticket_id = str(entry.get("ticket_id") or "")
        if kind == "task" and not ticket_id:
            orphan_requested += 1
            orphan_validated += 1 if entry.get("counted") else 0
            continue
        if not ticket_id or kind not in ("task", "mission_bonus"):
            continue
        row = rows.get(ticket_id)
        if row is None:
            ticket = tickets.get(ticket_id)
            row = rows[ticket_id] = {
                "ticket_id": ticket_id,
                "title": str(getattr(ticket, "title", "") or entry.get("ticket_title") or ticket_id),
                "tasks_requested": 0, "tasks_succeeded_validated": 0, "tasks_unvalidated": 0,
                "tasks_failed": 0, "tasks_running": 0, "xp": 0, "last_at": "",
            }
        if kind == "task":
            row["tasks_requested"] += 1
            if entry.get("counted"):
                row["tasks_succeeded_validated"] += 1
            elif entry.get("success"):
                row["tasks_unvalidated"] += 1
            elif str(entry.get("task_status") or "") in ("running", "pending", "ready", "waiting"):
                row["tasks_running"] += 1
            else:
                row["tasks_failed"] += 1
        row["xp"] += int(entry.get("xp") or 0)
        stamp = str(entry.get("recorded_at") or "")
        if stamp > row["last_at"]:
            row["last_at"] = stamp
    for ticket_id, row in rows.items():
        ticket = tickets.get(ticket_id)
        status = _status_of(getattr(ticket, "status", "")) if ticket is not None else ""
        if _mission_succeeded(ticket, mission_by_ticket.get(ticket_id), str(ticket_outcomes.get(ticket_id) or "")):
            row["status"], row["status_label"] = "succeeded", "réussie"
        elif status in ("done", "failed", "cancelled"):
            row["status"], row["status_label"] = "failed", "non réussie"
        elif ticket is None:
            row["status"], row["status_label"] = "unknown", "mission introuvable"
        elif status in ("paused", "waiting_decision", "interrupted"):
            row["status"], row["status_label"] = "paused", "en pause"
        else:
            row["status"], row["status_label"] = "running", "en cours"
    ordered = sorted(rows.values(), key=lambda item: (item["last_at"], item["ticket_id"]), reverse=True)
    totals = {
        "listed": len(ordered),
        "succeeded": sum(1 for item in ordered if item["status"] == "succeeded"),
        "failed": sum(1 for item in ordered if item["status"] == "failed"),
        "running": sum(1 for item in ordered if item["status"] in ("running", "paused")),
        "tasks_validated_listed": sum(item["tasks_succeeded_validated"] for item in ordered),
        "tasks_validated_without_mission": orphan_validated,
        "tasks_without_mission": orphan_requested,
    }
    return ordered, totals


def _compute_agent(
    profile: dict[str, Any], history: list[dict[str, Any]], tasks: list[Task], tickets: dict[str, Ticket],
    all_profiles: list[dict[str, Any]], rules: dict[str, Any], prerequisites: dict[str, list[str]],
    now: datetime, defaults: dict[str, list[str]] | None = None,
    default_sources: dict[str, str] | None = None,
    *, xp_tasks: list[Task] | None = None, xp_context: dict[str, Any] | None = None,
    home: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    agent_id = str(profile["agent_id"])
    missions, _tasks_by_ticket = _normalised_missions(profile, tasks, tickets)
    for mission in missions:
        mission["xp"] = _mission_xp(mission, rules)
    xp_legacy_total = sum(mission["xp"]["total"] for mission in missions)
    xp_ledger, xp_total = _xp_ledger(
        list(xp_tasks) if xp_tasks is not None else list(tasks),
        missions, tickets, xp_context or {}, rules,
    )
    validated_tasks = sum(
        1 for entry in xp_ledger if entry.get("kind") == "task" and entry.get("counted")
    )
    missions_participated = len({
        str(entry.get("ticket_id") or "")
        for entry in xp_ledger
        if entry.get("kind") == "mission_bonus" and entry.get("ticket_id")
    })
    task_stats_by_ticket: dict[str, dict[str, int]] = {}
    for entry in xp_ledger:
        if entry.get("kind") != "task":
            continue
        ticket_id = str(entry.get("ticket_id") or "")
        if not ticket_id:
            continue
        bucket = task_stats_by_ticket.setdefault(ticket_id, {
            "tasks_requested": 0, "tasks_succeeded_validated": 0, "tasks_unvalidated": 0,
        })
        bucket["tasks_requested"] += 1
        if entry.get("counted"):
            bucket["tasks_succeeded_validated"] += 1
        elif entry.get("success"):
            bucket["tasks_unvalidated"] += 1
    for mission in missions:
        bucket = task_stats_by_ticket.get(str(mission["ticket_id"]), {})
        mission["tasks_requested"] = int(bucket.get("tasks_requested", 0))
        mission["tasks_succeeded_validated"] = int(bucket.get("tasks_succeeded_validated", 0))
        mission["tasks_unvalidated"] = int(bucket.get("tasks_unvalidated", 0))
    participations, participation_totals = _participations(xp_ledger, tickets, xp_context or {}, missions)
    successes = sum(1 for mission in missions if mission["success"])
    failures = len(missions) - successes
    reliability = successes / len(missions) if missions else 0.0
    skills, edges = _skill_nodes(profile, missions, prerequisites, rules, defaults, default_sources)
    mastered = [skill for skill in skills if skill["state"] == MASTERED]
    mastered_domains = len({skill["branch"] for skill in mastered})
    methods = _method_summary(profile)
    current_ticket = _current_mission(agent_id, tasks, tickets)
    next_ticket = None if current_ticket else _next_mission(tasks, tickets)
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
        status_reason = f"Au travail : tâche « {current_ticket['task_title']} » en cours d'exécution (mission « {current_ticket['title']} »)."
    elif next_ticket:
        team_status = "en_attente"
        status_reason = (
            f"En attente : prochaine tâche « {next_ticket['task_title']} » (mission « {next_ticket['title']} »), "
            f"{next_ticket['queued_tasks']} tâche(s) dans la file ; rien ne s'exécute pour cet agent maintenant."
        )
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
    # Une seule étiquette d'activité, issue de l'état réel des tâches : au travail (tâche running),
    # en attente (tâche à venir dans la file), sinon disponible ou inactif. Un échec récent n'est pas un état
    # d'activité : il reste visible par la fiabilité et ``last_mission_issue``.
    if current_ticket:
        state = "en_mission"
    elif next_ticket:
        state = "en_attente"
    elif team_status == "sous_utilise" or (latest_mission is None and age_days >= activity["new_agent_grace_days"]):
        state = "inactif"
    else:
        state = "disponible"
    last_mission_issue = None
    if latest_mission and not latest_mission["success"]:
        row = next((item for item in participations if item["ticket_id"] == latest_mission["ticket_id"]), None)
        detail = (
            f"{row['tasks_succeeded_validated']} tâche(s) validée(s) sur {row['tasks_requested']}"
            if row else "détail des tâches indisponible"
        )
        last_mission_issue = {
            "ticket_id": latest_mission["ticket_id"], "title": latest_mission["title"],
            "text": f"Dernière mission enregistrée « {latest_mission['title']} » non réussie ({detail}).",
        }
    metrics = _level_metrics(
        successes, len(missions), len(mastered), mastered_domains, methods["transmissible_count"],
        validated_tasks=validated_tasks, xp_points=xp_total,
        missions_participated=missions_participated,
    )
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
    identity = agent_profiles.agent_identity(profile, home=home)
    agent = {
        "agent_id": agent_id, "name": str((profile.get("profession") or {}).get("title") or agent_id),
        "role": str((profile.get("profession") or {}).get("title") or agent_id),
        "agent_name": identity["name"], "agent_role": identity["role"],
        "profession_id": str((profile.get("profession") or {}).get("id") or ""),
        "mandate": str((profile.get("profession") or {}).get("mandate") or ""),
        "specialties": specialties, "required_capabilities": [str(x) for x in profile.get("required_capabilities") or []],
        "gaps": [str(x) for x in profile.get("gaps") or []],
        "created_at": _iso(_parse_dt(profile.get("created_at"))), "updated_at": _iso(_parse_dt(profile.get("updated_at"))),
        "age_days": age_days, "revision": profile.get("revision"),
        "profile_status": profile_status, "profile_status_label": METHOD_STATUS_LABELS.get(profile_status, profile_status),
        "team_status": team_status, "team_status_label": TEAM_STATUS_LABELS[team_status], "status_reason": status_reason,
        "state": state, "state_label": STATE_LABELS[state],
        "current_mission": current_ticket, "next_mission": next_ticket, "last_mission_issue": last_mission_issue, "last_activity_at": _iso(last_activity), "days_since_activity": last_activity_days,
        "last_mission": {key: value for key, value in latest_mission.items() if not key.startswith("_")} if latest_mission else None,
        "mission_count": len(missions), "successful_missions": successes, "failed_missions": failures,
        "reliability": round(reliability, 4), "reliability_sample": len(missions) >= 3,
        "xp": xp_total, "xp_legacy_missions": xp_legacy_total, "xp_ledger": xp_ledger, "level": level,
        "tasks_validated": validated_tasks, "missions_participated": missions_participated,
        "participations": participations, "participation_totals": participation_totals,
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


def _agent_label(agent: dict[str, Any]) -> str:
    name = str(agent.get("agent_name") or agent.get("name") or "").strip()
    role = str(agent.get("agent_role") or agent.get("role") or "").strip()
    return f"{name} — {role}" if name and role else (name or role)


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
        "a_name": _agent_label(left), "b_name": _agent_label(right), "types": types,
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
            "agent_ids": [agent_id], "title": f"{_agent_label(agent)} rejoint l’équipe",
            "detail": "Fiche professionnelle initiale créée ; aucune maîtrise n’est déclarée d’office.",
            "ticket_id": None, "capability": None,
        })
        for mission in context["missions"]:
            events.append({
                "id": f"mission:{agent_id}:{mission['ticket_id']}", "at": mission["recorded_at"],
                "type": "mission_reussie" if mission["success"] else "mission_echouee",
                "tone": "ok" if mission["success"] else "warn", "agent_ids": [agent_id],
                "title": f"Mission {'réussie' if mission['success'] else 'non réussie'} : {mission['title']}",
                "detail": (
                    "Mission réussie : chaque tâche réussie et validée crédite l'XP de son agent et un bonus de mission "
                    "est ajouté aux agents ayant au moins une tâche réussie et validée dans ce ticket."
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
                "agent_ids": [agent_id], "title": f"Sous-utilisation détectée : {_agent_label(agent)}",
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
                "agent_id": agent["agent_id"],
                "agent_name": agent.get("agent_name") or agent["name"],
                "agent_role": agent.get("agent_role") or agent.get("role") or "",
                "title": program["title"],
                "why": program["why"], "capability": program["capability"],
                "capability_title": program["capability_title"], "mission": program["mission"],
                "quest": program["quest"],
                "howto": program.get("howto"),
            })
    recommendations.sort(key=lambda item: (item["priority"], item["agent_name"], item["capability"]))
    underused = [agent for agent in agents if agent["team_status"] == "sous_utilise"]
    in_validation = [
        f"{_agent_label(agent)} — {skill['title']}" for agent in agents for skill in agent["skills"] if skill["state"] == "en_validation"
    ]
    return {
        "mode": "deterministe", "label": "Conseiller d’équipe",
        "summary": (
            f"{len(agents)} agent(s) suivi(s) ; {len(underused)} sous-utilisé(s) ; "
            f"{len(in_validation)} compétence(s) en validation ; {len(recommendations)} action(s) proposée(s)."
        ),
        "signals": {
            "underused": [
                {
                    "agent_id": agent["agent_id"], "name": agent["name"],
                    "agent_name": agent.get("agent_name") or agent["name"],
                    "agent_role": agent.get("agent_role") or agent.get("role") or "",
                    "reason": agent["status_reason"],
                }
                for agent in underused
            ],
            "in_validation": in_validation,
            "gaps": [
                {
                    "agent_id": agent["agent_id"], "name": agent["name"],
                    "agent_name": agent.get("agent_name") or agent["name"],
                    "agent_role": agent.get("agent_role") or agent.get("role") or "",
                    "gaps": agent["gaps"],
                }
                for agent in agents if agent["gaps"]
            ],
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


def _quest_public(
    stored: dict[str, Any], agent: dict[str, Any], now: datetime,
    providers: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    progress = _quest_progress(stored, agent, now)
    capability = str(stored.get("capability") or "")
    title = _capability_title(capability) or "cette capacité"
    skill = next((item for item in agent["skills"] if item["capability"] == capability), None)
    provider = _provider_info(capability, providers)
    targets = progress.get("targets") or {}
    blocked = None
    if progress["status"] == "indisponible":
        blocked = {
            "reason": str(progress.get("reason") or "La compétence n’est plus accessible dans la fiche actuelle."),
            "unblock": "Rétablir cette compétence dans la fiche de l’agent.",
            "href": f"#/agents/{agent['agent_id']}",
        }
    elif progress["status"] == "en_cours":
        blocked = _howto_blocked(
            skill, provider,
            f"Aucun fournisseur n’est disponible dans le registre pour « {title} ».",
            agent["agent_id"], title,
        )
    if progress["status"] in ("terminee", "indisponible"):
        primary = {
            "label": "Voir la fiche de l’agent", "kind": "link",
            "href": f"#/agents/{agent['agent_id']}",
        }
    else:
        primary = _howto_primary(capability, title)
    current_step = None
    if progress["status"] in ("en_cours",):
        current_step = 1 if int(progress.get("successes") or 0) > 0 else 0
    howto = _howto(
        [
            f"Préparer une demande pour « {title} » dans le compositeur de l’Accueil.",
            "Lancer la demande ; seules les preuves enregistrées après l’ouverture de la mission comptent.",
            f"Atteindre {targets.get('successes', 1)} nouvelle(s) réussite(s) sur "
            f"{targets.get('distinct_requests', 1)} demande(s) distincte(s).",
        ],
        primary,
        (
            f"Nouvelles preuves enregistrées après l’ouverture de la mission : "
            f"{targets.get('successes', 1)} réussite(s) sur {targets.get('distinct_requests', 1)} demande(s) distincte(s), "
            f"fiabilité ≥ {_pct_text(targets.get('reliability', 0.67))}."
        ),
        current_step,
        blocked,
    )
    return {
        "id": stored["id"], "agent_id": agent["agent_id"], "agent_name": agent["name"],
        "title": stored.get("title") or "Mission de progression", "capability": stored.get("capability"),
        "capability_title": _capability_title(capability),
        "created_at": stored.get("created_at"), "created_by": stored.get("created_by") or "utilisateur",
        "source": stored.get("source") or "utilisateur", "status": progress["status"],
        "status_label": {"en_cours": "En cours", "terminee": "Terminée", "abandonnee": "Abandonnée", "indisponible": "Indisponible"}.get(progress["status"], progress["status"]),
        "progress": progress,
        "howto": howto,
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
    profiles = [
        profile for profile in context["profiles"]
        if str(profile.get("status") or "") != "retire"
    ]
    prerequisites = {str(profile["agent_id"]): all_prerequisites.get(str(profile["agent_id"]), {}) for profile in profiles}
    agents: list[dict[str, Any]] = []
    contexts: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        agent_id = str(profile["agent_id"])
        agent, agent_context = _compute_agent(
            profile, context["histories"][agent_id], context["tasks_by_agent"][agent_id],
            context["tickets"], profiles, rules, prerequisites[agent_id], now, defaults,
            default_sources, xp_tasks=context["xp_tasks_by_agent"].get(agent_id, []),
            xp_context=context, home=home,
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
    quests = [
        _quest_public(stored, by_id[stored["agent_id"]], now, providers)
        for stored in stored_quests if stored.get("agent_id") in by_id
    ]
    for agent in agents:
        agent["quests"] = [quest for quest in quests if quest["agent_id"] == agent["agent_id"]]
    counts = {status: sum(1 for agent in agents if agent["team_status"] == status) for status in ("actif", "en_attente", "disponible", "sous_utilise")}
    total_successes = sum(agent["successful_missions"] for agent in agents)
    total_missions = sum(agent["mission_count"] for agent in agents)
    summary = {
        "agent_count": len(agents), "active": counts["actif"], "waiting": counts["en_attente"], "available": counts["disponible"],
        "underused": counts["sous_utilise"], "missions": total_missions, "successful_missions": total_successes,
        "failures": total_missions - total_successes, "reliability": round(total_successes / total_missions, 4) if total_missions else 0.0,
        "xp_total": sum(agent["xp"] for agent in agents),
        "xp_legacy_missions_total": sum(agent["xp_legacy_missions"] for agent in agents),
        "mastered_skills": sum(agent["mastered_skills"] for agent in agents),
        "transmissible_methods": sum(agent["method_counts"]["transmissible_count"] for agent in agents),
        "relations": len(public_relations), "quests_active": sum(1 for quest in quests if quest["status"] == "en_cours"),
        "quests_done": sum(1 for quest in quests if quest["status"] == "terminee"),
        "underused_names": [_agent_label(agent) for agent in agents if agent["team_status"] == "sous_utilise"],
    }
    game_master = _game_master(agents, rules)
    xp_comments = copy.deepcopy(rules.get("_xp_comments") or {})
    selection_comments = copy.deepcopy(rules.get("_selection_comments") or {})
    rules_public = copy.deepcopy(rules)
    rules_public.pop("_xp_comments", None)
    rules_public.pop("_selection_comments", None)
    rules_public["source"] = rules_source
    rules_public["prerequisites_source"] = str(Path(home) / "equipe" / "parcours.json")
    rules_public["default_prerequisites"] = defaults
    rules_public["default_prerequisites_sources"] = default_sources
    rules_public["prerequisites_defaults_source"] = (
        "dépendances déclarées par les capacités présentes dans le registre, "
        "repli filtré sur les capacités présentes"
    )
    rules_public["xp_comments"] = xp_comments
    rules_public["selection_comments"] = selection_comments
    rules_public["explanation"] = {
        "xp": (
            "Ce sont les tâches réalisées par les agents qui donnent l'XP, pas les missions : chaque tâche réussie "
            "et VALIDÉE (statut succeeded et validateur réel observable) crédite l'agent qui l'a réalisée (rôle porteur de "
            "la capacité ou agent_id explicite), même si le ticket ou la mission n'aboutit pas. Un validateur réel est "
            "une revue/juge accepté (review.*, verdict accepté), un contrôle de sortie accepté (artefact control_state "
            "validated/accepted/packaged/delivered, sortie verified/accepted/passed), un test ou une vérification réussi "
            "sur ce travail (software.test/software.verify), ou une vérification de livraison réussie (deliver.package) ; "
            "les tâches review.* et les autres tâches validatrices (software.test, software.verify, deliver.package) "
            "comptent comme validées si leur propre sortie est valide et non refusée. Une tâche réussie sans aucun "
            "validateur observable donne 0 XP et n'est pas comptée pour le niveau (terme « non validée : aucun validateur "
            "observé ») ; aucun validateur n'est inventé. Une tâche refusée par son validateur (sortie invalide ou non "
            "conforme, contrôle, revue/juge, artefact rejeté) donne aussi 0 XP avec le terme « refusée par sa "
            "vérification : <signal> ». Un artefact seulement non accepté (par exemple inspected, non refusé) donne 0 XP "
            "sans le mot « refusée », avec « non validée : l'artefact n'a pas atteint l'état accepté (état : <état>) ». Le barème "
            "est modeste et computé en entiers : la base d'une tâche réussie va de xp.base_min à xp.base_max selon la "
            "difficulté mesurée (exécutions bornées de la tâche, critères du ticket, capacités distinctes mobilisées, "
            "normalisée en ratio 0..100) et la difficulté n'est jamais ajoutée une seconde fois. La qualité est un facteur "
            "continu de 0.50 à 1.00 quand un score existe (1.00 si accepté sans score). La répétition d'un cas identique "
            "applique une réduction affichée de facteur max(xp.repeat_floor, xp.repeat_decay ** n), mais une tâche "
            "réellement réussie et vérifiée rapporte au moins 1 XP. La nouveauté donne xp.novelty_bonus à la première "
            "réussite vérifiée d'une capacité par l'agent, 0 ensuite. Chaque terme est arrondi à l'entier et la somme des "
            "termes d'une tâche égale son total entier (l'écart d'arrondi est absorbé dans la répétition ou la base). Le "
            "plafond par mission (xp.max_task_xp_per_ticket) limite l'XP des tâches d'un agent sur un même ticket : les "
            "tâches suivantes, dans l'ordre chronologique, sont créditées partiellement puis à 0 avec le terme négatif "
            "« Plafond par mission atteint » et restent visibles dans xp_ledger. Une tâche ne compte qu'une fois (clé "
            "task.id). En plus, une mission réussie (ticket terminé, critères satisfaits, aucun blocage de revue, outcome "
            "succeeded) ajoute un bonus fixe xp.mission_bonus, une seule fois par agent participant (au moins une tâche "
            "réussie et validée dans ce ticket), sur une ligne distincte de xp_ledger (kind mission_bonus) et hors du plafond par "
            "mission. L'ancien total par mission reste exposé dans xp_legacy_missions pour comparaison. Chaque tâche "
            "expose validated, validator et counted."
        ),
        "level": (
            "Le niveau exige des tâches réussies et validées, un total de points d’XP et, aux paliers supérieurs, des "
            "missions réussies auxquelles l’agent a participé (ticket terminé, outcome succeeded, critères satisfaits, "
            "aucun blocage de revue, au moins une tâche réussie et validée de l’agent dans ce ticket). L’ancienne grille "
            "(missions réussies, compétences maîtrisées, fiabilité, domaines, méthodes) reste une information de fiche "
            "exposée dans maturity/basis et ne conditionne plus le niveau. Le niveau ne dépend pas des statuts d’équipe."
        ),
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
            "tickets, demandes, tâches attribuées (params.agent_id ou capacité de la fiche de métier), exécutions, artefacts, contrôles et statuts réels",
            "registre des fournisseurs de capacités pour vérifier qu’une mission est exécutable",
        ],
        "limits": [
            "Aucune activité n’est simulée : sans tâche réussie et validée un agent n’obtient aucun XP et sans mission observée aucune maîtrise ; l’XP par tâche et le bonus de mission sont une lecture dérivée des faits stockés.",
            "La complexité d’une mission est une estimation explicite à partir des critères et méthodes ; ce n’est pas une mesure externe.",
            "Les relations automatisées sont la collaboration, l’affinité, la complémentarité et la récence. Le mentorat et la dépendance ne sont pas inventés.",
            "Les missions suivent uniquement les nouvelles preuves enregistrées après leur ouverture.",
            "Le conseiller est déterministe et local ; aucun modèle externe n’est appelé pour recommander.",
        ],
        "_contexts": contexts, "_relations_full": relations, "_rules": rules,
    }


_ALL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ALL_REFRESHING: set[str] = set()
_ALL_LOCK = threading.Lock()


def invalidate_cache() -> None:
    """Oublie les calculs d'équipe mémorisés (après une écriture qui change le résultat)."""
    with _ALL_LOCK:
        _ALL_CACHE.clear()


def build_all_cached(
    home: str | Path, store: Any, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    ttl: float = 20.0, stale_max: float = 600.0,
) -> dict[str, Any]:
    """``_build_all`` pour l'interface : valeur récente servie tout de suite, jamais bloquée par le calcul.

    < ``ttl`` s : valeur en cache. Entre ``ttl`` et ``stale_max`` s : dernière valeur servie immédiatement et
    recalcul en arrière-plan (un seul à la fois). Au-delà, ou sans valeur : calcul synchrone. Le résultat est le
    même que ``_build_all`` ; seule la métadonnée ``cache`` (instant du calcul, âge) est ajoutée.
    """
    key = str(home)

    def compute() -> dict[str, Any]:
        payload = _build_all(
            home, store, capability_providers=capability_providers,
            capability_dependencies=capability_dependencies,
        )
        with _ALL_LOCK:
            _ALL_CACHE[key] = (time.monotonic(), payload)
        return payload

    def refresh() -> None:
        try:
            compute()
        except Exception:  # noqa: BLE001 - la valeur précédente reste servie
            logging.getLogger("usine.equipe").warning("recalcul de l'équipe en arrière-plan impossible", exc_info=True)
        finally:
            with _ALL_LOCK:
                _ALL_REFRESHING.discard(key)

    with _ALL_LOCK:
        hit = _ALL_CACHE.get(key)
        age = time.monotonic() - hit[0] if hit else None
        start_refresh = bool(hit) and ttl <= (age or 0) < stale_max and key not in _ALL_REFRESHING
        if start_refresh:
            _ALL_REFRESHING.add(key)
    if hit and age is not None and age < stale_max:
        if start_refresh:
            threading.Thread(target=refresh, name="equipe-refresh", daemon=True).start()
        return {**hit[1], "cache": {"age_seconds": round(age), "stale": age >= ttl}}
    return {**compute(), "cache": {"age_seconds": 0, "stale": False}}


def public_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Remove internal objects before JSON serialisation or return to the dashboard."""
    return {key: value for key, value in payload.items() if not key.startswith("_")}


HTTP_CACHE_SECONDS = 0.0  # l'interface web l'active (web.py) ; 0 = toujours recalculer (tests, CLI)


def build_team(
    home: str | Path, store: Any, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None, rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if now is None and rules is None and HTTP_CACHE_SECONDS > 0:
        return public_payload(build_all_cached(
            home, store, capability_providers=capability_providers,
            capability_dependencies=capability_dependencies, ttl=HTTP_CACHE_SECONDS,
        ))
    return public_payload(_build_all(
        home, store, capability_providers=capability_providers,
        capability_dependencies=capability_dependencies, now=now, _rules_override=rules,
    ))


def agent_detail(
    home: str | Path, store: Any, agent_id: str, *, capability_providers: Any = None,
    capability_dependencies: dict[str, list[str]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    payload = (
        build_all_cached(
            home, store, capability_providers=capability_providers,
            capability_dependencies=capability_dependencies, ttl=HTTP_CACHE_SECONDS,
        ) if (now is None and HTTP_CACHE_SECONDS > 0) else _build_all(
            home, store, capability_providers=capability_providers,
            capability_dependencies=capability_dependencies, now=now,
        )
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


def _validator_classification(capability: str) -> str:
    """Classe de validateur observable d'une capacité, d'après le code et le registre."""
    name = str(capability or "")
    low = name.lower()
    if low.startswith("review."):
        return "revue_juge"
    if low.startswith("deliver.") or low == "deliver.package":
        return "verification_de_livraison"
    if low in ("software.test", "software.verify") or _is_control_capability(name):
        return "test_ou_controle_integre"
    return "aucun_validateur"


def _registry_capability_names(home: str | Path, registry: Any) -> list[str]:
    names: set[str] = set()

    def add_capabilities(manifest: Any) -> None:
        if isinstance(manifest, dict):
            values = manifest.get("capabilities") or []
        else:
            values = getattr(manifest, "capabilities", None) or []
        for item in values:
            name = item.get("name", "") if isinstance(item, dict) else getattr(item, "name", "")
            if str(name or "").strip():
                names.add(str(name).strip())

    if isinstance(registry, dict):
        if registry and all(
            isinstance(value, dict) and "capabilities" in value
            for value in registry.values()
        ):
            for manifest in registry.values():
                add_capabilities(manifest)
        else:
            names.update(str(key).strip() for key in registry if str(key).strip())
    else:
        components = agent_roster._registry_components(registry, home)
        for manifest in components.values():
            add_capabilities(manifest)
        if not names and registry is not None:
            capability_list = getattr(registry, "capabilities", None)
            if callable(capability_list):
                try:
                    raw = capability_list()
                except Exception:
                    raw = {}
                if isinstance(raw, dict):
                    names.update(str(key).strip() for key in raw if str(key).strip())
    return sorted(names)


def validator_coverage(
    home: str | Path, store: Any, registry: Any = None,
) -> list[dict[str, Any]]:
    """Couverture en validateurs par capacité du registre, avec les tâches réelles du store.

    Lecture seule : la classification vient du code (revue/juge, test ou contrôle intégré,
    vérification de livraison, aucun validateur) et les compteurs des tâches réussies
    validées / non validées sont calculés avec la même validation que l'XP et les niveaux.
    """
    context = _collect_context(home, store, capability_providers=None)
    tasks_by_ticket = context.get("tasks_by_ticket_all") or {}
    counts: dict[str, dict[str, int]] = {}
    for task in context.get("all_tasks") or []:
        if _status_of(getattr(task, "status", "")) != "succeeded":
            continue
        capability = str(getattr(task, "capability", "") or "")
        ticket_id = str(getattr(task, "ticket_id", "") or "")
        ticket_tasks = list(tasks_by_ticket.get(ticket_id) or [task])
        verification = _task_verification(
            task, _task_artifacts_for(task, context), ticket_tasks,
        )
        bucket = counts.setdefault(capability, {"tasks_succeeded": 0, "tasks_validated": 0})
        bucket["tasks_succeeded"] += 1
        if verification.get("validated") and verification.get("counted"):
            bucket["tasks_validated"] += 1
    rows: list[dict[str, Any]] = []
    for capability in _registry_capability_names(home, registry):
        bucket = counts.get(capability, {"tasks_succeeded": 0, "tasks_validated": 0})
        succeeded = int(bucket["tasks_succeeded"])
        validated = int(bucket["tasks_validated"])
        classification = _validator_classification(capability)
        rows.append({
            "capability": capability,
            "classification": classification,
            "classe": classification,
            "tasks_succeeded": succeeded,
            "tasks_validated": validated,
            "tasks_unvalidated": succeeded - validated,
            "succeeded": succeeded,
            "validated": validated,
            "unvalidated": succeeded - validated,
        })
    return rows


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
