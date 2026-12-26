"""Choix d'équipe fondé sur les capacités réelles, la difficulté et la fiabilité qualitative.

Ce module est une couche de décision déterministe, sans appel de modèle et sans second moteur :

- la difficulté d'une mission est estimée par des règles lisibles (familles de livrables,
  livrables listés, longueur, contraintes de qualité, missions passées proches) ;
- les capacités disponibles viennent du registre réel des composants activés et disponibles ;
- la fiabilité qualitative d'un agent est lue depuis ``equipe.build_team`` (tâches validées /
  tâches réussies, lissées, pondérées par le niveau et l'ancienneté) ; sans preuve suffisante,
  elle vaut ``None`` et l'agent reste neutre ;
- toute exception ou absence de données retombe sur ``patterns.choose(request)`` inchangé,
  avec ``fallback: True``, sans jamais bloquer la planification.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from . import agent_profiles, agent_roster, equipe, patterns
from .contracts import Request, Task, Ticket

FAMILY_ORDER = ("image", "video", "audio", "3d", "logiciel", "texte")
FAMILY_LABELS = {
    "image": "image",
    "video": "vidéo",
    "audio": "audio",
    "3d": "3D",
    "logiciel": "logiciel",
    "texte": "texte",
}

_FAMILY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "image": (
        "image", "images", "illustration", "illustrations", "dessin", "dessins", "affiche",
        "portrait", "visuel", "visuels", "photo", "photos", "logo", "logos", "icone",
        "icones", "icone", "icones", "banniere", "bannieres", "couverture", "sprite",
        "sprites", "pictogramme", "pictogrammes", "schema", "schemas", "diagramme",
        "diagrammes", "qr code", "qrcode", "texture", "textures",
    ),
    "video": (
        "video", "videos", "clip", "clips", "film", "films", "court metrage",
        "court-metrage", "montage", "storyboard", "sequence video", "animation video",
        "video mp4", "sous-titres",
    ),
    "audio": (
        "audio", "audios", "musique", "musiques", "music", "chanson", "chansons",
        "sons", "sfx", "bruitage", "bruitages", "effet sonore", "effets sonores",
        "voix", "voix off", "narration", "podcast", "soundtrack", "bande son",
        "bande sonore", "son d'explosion", "son de",
    ),
    "3d": (
        "3d", "modele 3d", "modeles 3d", "modelisation 3d", "maillage", "maillages",
        "mesh", "glb", "gltf", "fbx", "stl", "blender", "openscad", "figurine",
        "figurines", "impression 3d", "print 3d", "objet 3d", "personnage 3d",
        "materiau pbr", "uv", "retopologie",
    ),
    "logiciel": (
        "logiciel", "logiciels", "application", "applications", "app", "apps",
        "site web", "sites web", "site", "sites", "page web", "pages web", "web",
        "code", "codes", "coder", "programme", "programmes", "script", "scripts",
        "jeu", "jeux", "api", "fonctionnalite", "fonctionnalites", "formulaire",
        "formulaires", "python", "javascript", "backend", "frontend", "base de donnees",
        "developpeur", "developpeuse", "developpement", "logicielle",
    ),
    "texte": (
        "texte", "textes", "rapport", "rapports", "document", "documents", "redige",
        "rediger", "redaction", "article", "articles", "note", "notes", "resume",
        "resumes", "lettre", "lettres", "markdown", "contenu", "contenus", "histoire",
        "scenario", "scenarios", "livret", "description ecrite",
        "redacteur", "redactrice", "ecrire", "ecris", "redaction",
    ),
}

_QUALITY_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("qualité", ("qualite", "qualite")),
    ("critère", ("critere", "criteres")),
    ("exigence", ("exigence", "exigences")),
    ("validation", ("validation", "valide", "valides", "valider", "validee", "validees")),
    ("vérification", ("verifie", "verifies", "verifier", "verifiee", "verifiees", "verification")),
    ("conformité", ("conforme", "conformite")),
    ("tests", ("test", "tests", "teste", "testes", "tester")),
    ("précision", ("precis", "precise", "precision")),
    ("sans défaut", ("sans defaut", "sans erreur", "zero defaut", "zero erreur")),
    ("doit", ("doit etre", "doivent etre", "doit contenir", "doivent contenir")),
)


def _ascii(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or "").lower())
    plain = raw.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _has_phrase(text: str, phrase: str) -> bool:
    wanted = _ascii(phrase)
    if not wanted:
        return False
    if " " in wanted:
        return f" {wanted} " in f" {text} "
    return re.search(rf"(?<![a-z0-9]){re.escape(wanted)}(?![a-z0-9])", text) is not None


def _contains_any(text: str, phrases: tuple[str, ...] | list[str]) -> bool:
    return any(_has_phrase(text, phrase) for phrase in phrases)


def requested_families(request: Any) -> list[str]:
    """Familles de livrables explicitement demandées, dans l'ordre stable des familles."""
    text = _ascii(request)
    if not text:
        return []
    return [
        family for family in FAMILY_ORDER
        if _contains_any(text, _FAMILY_KEYWORDS[family])
    ]


def _capability_family(capability: Any) -> str:
    name = str(capability or "").strip().lower()
    if not name:
        return ""
    if name == "media.image" or name.startswith(("image.", "photo.", "export.web_capture")):
        return "image"
    if name == "media.video" or name.startswith("video."):
        return "video"
    if name.startswith("audio."):
        return "audio"
    if (
        name.startswith(("3d.", "scene.", "render.", "media.3d."))
        or name == "media.workflow"
    ):
        return "3d"
    if name.startswith(("software.", "code.", "project.", "page.")):
        return "logiciel"
    if name.startswith(("content.", "text.", "document.")) or name == "data.profile":
        return "texte"
    return ""


def _families_for_capability(capability: Any) -> list[str]:
    family = _capability_family(capability)
    return [family] if family else []


def _count_listed_items(request: str) -> int:
    text = str(request or "")
    counts = [0]
    lines = text.splitlines()
    bullets = sum(1 for line in lines if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+\S", line))
    counts.append(bullets)
    segments = [part.strip() for part in re.split(r"[;\n]+", text) if part.strip()]
    if len(segments) > 1:
        counts.append(len(segments))
    for match in re.finditer(
        r"(?:livrables?|critères?|criteres?|exigences?|contraintes?|étapes?|etapes?)\s*:\s*([^\n;]+)",
        text,
        flags=re.IGNORECASE,
    ):
        body = match.group(1)
        parts = [part for part in re.split(r",|/|\bet\b", body) if part.strip()]
        if len(parts) > 1:
            counts.append(len(parts))
    return max(counts) if counts else 0


def _quality_constraints(request: str) -> list[str]:
    text = _ascii(request)
    found: list[str] = []
    for label, phrases in _QUALITY_PATTERNS:
        if _contains_any(text, phrases) and label not in found:
            found.append(label)
    return found


def _status_of(value: Any) -> str:
    return str(getattr(value, "value", value) or "").strip().lower()


def _past_mission_stats(request: str, store: Any, families: list[str]) -> dict[str, Any]:
    empty = {"total": 0, "failures": 0, "failure_rate": 0.0}
    if store is None or not families:
        return empty
    wanted = set(families)
    try:
        tickets = list(store.find(Ticket))
    except Exception:
        return empty
    try:
        requests = {str(item.id): item for item in store.find(Request)}
    except Exception:
        requests = {}
    tasks_by_ticket: dict[str, list[Any]] = {}
    try:
        for task in store.find(Task):
            tasks_by_ticket.setdefault(str(getattr(task, "ticket_id", "") or ""), []).append(task)
    except Exception:
        tasks_by_ticket = {}
    total = 0
    failures = 0
    for ticket in tickets:
        status = _status_of(getattr(ticket, "status", ""))
        if status not in ("done", "failed"):
            continue
        text = ""
        request_id = str(getattr(ticket, "request_id", "") or "")
        request_row = requests.get(request_id)
        if request_row is not None:
            text = str(getattr(request_row, "text", "") or "")
        if not text:
            text = " ".join(
                str(getattr(ticket, name, "") or "") for name in ("title", "goal", "spec")
            )
        past_families = set(requested_families(text))
        for task in tasks_by_ticket.get(str(getattr(ticket, "id", "") or ""), []):
            past_families.update(_families_for_capability(getattr(task, "capability", "")))
        if not (past_families & wanted):
            continue
        total += 1
        if status == "failed":
            failures += 1
    return {
        "total": total,
        "failures": failures,
        "failure_rate": round(failures / total, 4) if total else 0.0,
    }


def estimate_difficulty(request: str, store: Any = None) -> dict[str, Any]:
    """Estimation déterministe de la difficulté (0..1, simple / moyenne / difficile)."""
    text = str(request or "")
    families = requested_families(text)
    score = 0.0
    factors: list[str] = []
    if families:
        labels = ", ".join(FAMILY_LABELS[family] for family in families)
        if len(families) == 2:
            score += 0.30
        elif len(families) == 3:
            score += 0.50
        elif len(families) >= 4:
            score += 0.62
        factors.append(f"familles de livrables : {labels} ({len(families)})")
    else:
        factors.append("aucune famille de livrables explicite")

    listed = _count_listed_items(text)
    if listed >= 2:
        weight = 0.06 if listed == 2 else (0.10 if listed == 3 else (0.14 if listed == 4 else 0.16))
        score += weight
        factors.append(f"livrables/critères listés : {listed}")

    length = len(text.strip())
    length_weight = (
        0.0 if length < 240
        else (0.04 if length < 600 else (0.08 if length < 1200 else 0.12))
    )
    if length_weight:
        score += length_weight
        factors.append(f"longueur de la demande : {length} caractères")

    quality = _quality_constraints(text)
    if quality:
        score += 0.14
        factors.append("contraintes de qualité : " + ", ".join(quality[:6]))

    past = _past_mission_stats(text, store, families)
    if past["total"]:
        contribution = min(0.25, past["failure_rate"] * 0.25)
        score += contribution
        factors.append(
            f"missions passées proches ({past['total']}) : taux d'échec {past['failure_rate']:.2f}"
        )
    elif store is not None and families:
        factors.append("missions passées proches : aucune dans le store")

    score = round(max(0.0, min(1.0, score)), 4)
    if score < 0.25:
        level = "simple"
    elif score < 0.44:
        level = "moyenne"
    else:
        level = "difficile"
    return {"level": level, "score": score, "factors": factors}


def _manifest_capabilities(manifest: Any) -> list[str]:
    names: list[str] = []
    for capability in agent_roster._field(manifest, "capabilities", []) or []:
        name = str(agent_roster._field(capability, "name", "") or "").strip()
        if name:
            names.append(name)
    return names


def _component_available(registry: Any, cid: str, manifest: Any) -> bool:
    """Disponibilité connue du registre, sans provoquer de sonde externe."""
    if registry is None:
        return True
    cache = getattr(registry, "_avail", None)
    if isinstance(cache, dict):
        known = cache.get(cid)
        if known is not None:
            detail = str(getattr(known, "detail", "") or "")
            return bool(getattr(known, "ok", False)) or "vérification en cours" in detail
    checker = getattr(registry, "availability", None)
    if not callable(checker):
        return True
    adapters = getattr(registry, "adapters", None)
    execution = agent_roster._field(manifest, "execution", {})
    adapter_name = str(agent_roster._field(execution, "adapter", "") or "")
    if isinstance(adapters, dict) and adapter_name and adapter_name not in adapters:
        # Registre léger de test sans adaptateur enregistré : l'activation manifeste suffit.
        return True
    try:
        availability = checker(cid, allow_probe=False)
    except TypeError:
        try:
            availability = checker(cid)
        except Exception:
            return True
    except Exception:
        return True
    if bool(getattr(availability, "ok", True)):
        return True
    detail = str(getattr(availability, "detail", "") or "")
    return "vérification en cours" in detail


def available_capabilities(registry: Any = None, home: str | Path | None = None) -> list[str]:
    """Capacités fournies par les composants activés et disponibles du registre."""
    if isinstance(registry, dict) and not (
        registry and all(
            isinstance(value, dict) and "capabilities" in value
            for value in registry.values()
        )
    ):
        # Format historique capacité -> fournisseurs : une capacité est disponible si elle a un fournisseur.
        names: list[str] = []
        for name, providers in registry.items():
            key = str(name).strip()
            if not key:
                continue
            if isinstance(providers, dict):
                raw = providers.get("providers", providers.get("components"))
                available = bool(raw) if raw is not None else True
            else:
                available = bool(providers)
            if available:
                names.append(key)
        return sorted(names)
    if registry is None:
        components = agent_roster._load_components_from_disk(home)
    elif isinstance(registry, dict):
        components = dict(registry)
    else:
        components = agent_roster._registry_components(registry, home)
    found: set[str] = set()
    for cid in sorted(components):
        manifest = components[cid]
        if not agent_roster._is_enabled(registry, str(cid), manifest):
            continue
        if not _component_available(registry, str(cid), manifest):
            continue
        found.update(_manifest_capabilities(manifest))
    return sorted(found)


def capability_gaps(
    request: str,
    registry: Any = None,
    home: str | Path | None = None,
    *,
    available: list[str] | set[str] | None = None,
) -> list[str]:
    """Familles demandées sans aucun composant qui fournit la capacité correspondante."""
    families = requested_families(request)
    if not families:
        return []
    caps = (
        list(available)
        if available is not None
        else available_capabilities(registry, home=home)
    )
    gaps: list[str] = []
    for family in families:
        if not any(_capability_family(cap) == family for cap in caps):
            gaps.append(FAMILY_LABELS.get(family, family))
    return gaps


def selection_rules(home: str | Path | None) -> dict[str, Any]:
    """Section ``selection`` de equipe/regles.json, complétée par les défauts."""
    defaults = dict(equipe.DEFAULT_RULES.get("selection") or {})
    if not home:
        return defaults
    try:
        rules, _source = equipe.load_rules(home)
        section = rules.get("selection")
        if isinstance(section, dict):
            defaults.update(section)
    except Exception:
        pass
    return defaults


def selection_mode(home: str | Path | None) -> str:
    """Mode du choix d'équipe : "off", "observe" (défaut, journalise sans appliquer) ou "active"."""
    mode = str(selection_rules(home).get("mode") or "observe").strip().lower()
    return mode if mode in ("off", "observe", "active") else "observe"


def _signals_from_payload(payload: dict[str, Any], rules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    min_tasks = max(1, int(rules.get("min_tasks", 3)))
    smooth_validated = float(rules.get("smoothing_validated", 1.0))
    smooth_prior = float(rules.get("smoothing_prior", 2.0))
    level_weight = float(rules.get("level_weight", 0.05))
    seniority_weight = float(rules.get("seniority_weight", 0.03))
    seniority_days = max(1, int(rules.get("seniority_days", 30)))
    out: dict[str, dict[str, Any]] = {}
    for agent in payload.get("agents") or []:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("agent_id") or "")
        if not agent_id:
            continue
        entries = [
            entry for entry in agent.get("xp_ledger") or []
            if isinstance(entry, dict) and entry.get("kind") == "task"
        ]
        observed_tasks = len(entries)
        successful_tasks = sum(1 for entry in entries if entry.get("success"))
        validated_tasks = int(agent.get("tasks_validated") or 0)
        if successful_tasks == 0 and validated_tasks > 0:
            successful_tasks = validated_tasks
        observed_tasks = max(observed_tasks, successful_tasks)
        level_number = int((agent.get("level") or {}).get("number") or 1)
        age_days = int(agent.get("age_days") or 0)
        reliability: float | None = None
        smoothed: float | None = None
        if observed_tasks >= min_tasks and min_tasks > 0:
            if successful_tasks == 0:
                smoothed = 0.0
            else:
                smoothed = (validated_tasks + smooth_validated) / (successful_tasks + smooth_prior)
            smoothed = max(0.0, min(1.0, smoothed))
            level_factor = max(0.0, min(1.0, (level_number - 1) / 9.0))
            seniority_factor = max(0.0, min(1.0, age_days / float(seniority_days)))
            reliability = max(
                0.0,
                min(1.0, smoothed + level_weight * level_factor + seniority_weight * seniority_factor),
            )
            reliability = round(reliability, 4)
        profession = agent.get("profession_id") or ""
        out[agent_id] = {
            "agent_id": agent_id,
            "name": str(agent.get("agent_name") or agent.get("name") or agent_id),
            "role": str(agent.get("agent_role") or agent.get("role") or agent.get("name") or agent_id),
            "profession_id": str(profession),
            "specialties": [str(x) for x in agent.get("specialties") or []],
            "capabilities": [str(x) for x in agent.get("required_capabilities") or []],
            "profile_status": str(agent.get("profile_status") or ""),
            "reliability": reliability,
            "smoothed": round(smoothed, 4) if smoothed is not None else None,
            "validated_tasks": validated_tasks,
            "successful_tasks": successful_tasks,
            "observed_tasks": observed_tasks,
            "level": level_number,
            "age_days": age_days,
        }
    return out


def _signals_from_profiles(home: str | Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    try:
        profiles = agent_profiles.list_profiles(home)
    except Exception:
        return out
    for profile in profiles:
        agent_id = str(profile.get("agent_id") or "")
        if not agent_id:
            continue
        identity = agent_profiles.agent_identity(profile, home=home)
        profession = profile.get("profession") or {}
        out[agent_id] = {
            "agent_id": agent_id,
            "name": identity.get("name") or agent_id,
            "role": identity.get("role") or str(profession.get("title") or agent_id),
            "profession_id": str(profession.get("id") or ""),
            "specialties": [str(x) for x in profile.get("specialties") or []],
            "capabilities": [str(x) for x in profile.get("required_capabilities") or []],
            "profile_status": str(profile.get("status") or ""),
            "reliability": None,
            "smoothed": None,
            "validated_tasks": 0,
            "successful_tasks": 0,
            "observed_tasks": 0,
            "level": 1,
            "age_days": 0,
        }
    return out


_TEAM_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_TEAM_CACHE_LOCK = threading.Lock()
TEAM_CACHE_SECONDS = 300.0
BACKGROUND_OBSERVATION = True  # l'observation ne ralentit jamais la planification (tests : False)


def _cached_team(home: str | Path, store: Any, registry: Any = None) -> dict[str, Any]:
    """``equipe.build_team`` mis en cache 5 minutes : le calcul complet coûte plusieurs secondes sur les
    vraies données et ne doit jamais être refait à chaque planification (la fiabilité évolue lentement)."""
    key = str(home)
    now = time.monotonic()
    with _TEAM_CACHE_LOCK:
        hit = _TEAM_CACHE.get(key)
        if hit is not None and now - hit[0] < TEAM_CACHE_SECONDS:
            return hit[1]
    payload = equipe.build_team(home, store, capability_providers=registry)
    with _TEAM_CACHE_LOCK:
        _TEAM_CACHE[key] = (time.monotonic(), payload)
    return payload


def agent_signals(home: str | Path, store: Any) -> dict[str, dict[str, Any]]:
    """Signaux de sélection par agent, lus depuis ``equipe.build_team`` (lecture seule)."""
    if not home or store is None:
        return {}
    try:
        rules = selection_rules(home)
        payload = _cached_team(home, store)
        return _signals_from_payload(payload, rules)
    except Exception:
        return {}


def agent_reliability(home: str | Path, store: Any) -> dict[str, float | None]:
    """Fiabilité qualitative par agent ; ``None`` quand la preuve est insuffisante."""
    signals = agent_signals(home, store)
    return {
        agent_id: signal.get("reliability")
        for agent_id, signal in signals.items()
    }


def recommendation_adjustment(
    signal: dict[str, Any], rules: dict[str, Any] | None = None,
) -> tuple[float, str]:
    """Terme borné (±1 au plus) tiré de la fiabilité qualitative et du niveau."""
    reliability = signal.get("reliability")
    if reliability is None:
        return 0.0, ""
    rules = rules or {}
    bound = max(0.0, min(1.0, float(rules.get("reliability_bound", 1.0))))
    rel_value = max(0.0, min(1.0, float(reliability)))
    level_number = int(signal.get("level") or 1)
    reliability_part = (rel_value - 0.5) * 2.0
    level_part = max(0.0, min(1.0, (level_number - 1) / 9.0))
    term = 0.65 * reliability_part + 0.35 * level_part
    term = max(-1.0, min(1.0, term))
    term = max(-bound, min(bound, term))
    motif = f"fiabilité qualitative {rel_value:.2f}, niveau {level_number}"
    return round(term, 3), motif


def _normalised(value: Any) -> str:
    return _ascii(value)


def _agent_matches_family(signal: dict[str, Any], family: str) -> bool:
    if str(signal.get("profile_status") or "") == "retire":
        return False
    profession_id = str(signal.get("profession_id") or "")
    if profession_id.startswith("expert-"):
        return False
    for capability in signal.get("capabilities") or []:
        if _capability_family(capability) == family:
            return True
    text = _normalised(" ".join([
        profession_id,
        str(signal.get("role") or ""),
        " ".join(signal.get("specialties") or []),
    ]))
    if not text:
        return False
    return _contains_any(text, _FAMILY_KEYWORDS[family])


def _sortable_reliability(value: Any) -> float:
    if value is None:
        return 0.5  # neutre : ni favorisé ni pénalisé
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.5


def _select_specialists(
    families: list[str], signals: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]], dict[str, list[dict[str, Any]]]]:
    by_family: dict[str, list[dict[str, Any]]] = {}
    for family in families:
        candidates = [
            signal for signal in signals.values()
            if _agent_matches_family(signal, family)
        ]
        candidates.sort(key=lambda signal: (
            -_sortable_reliability(signal.get("reliability")),
            -int(signal.get("level") or 1),
            str(signal.get("agent_id") or ""),
        ))
        by_family[family] = candidates
    selected: dict[str, dict[str, Any]] = {}
    assignments: dict[str, list[str]] = {}
    used: set[str] = set()
    for family in families:
        candidates = by_family.get(family) or []
        if not candidates:
            continue
        pick = next(
            (candidate for candidate in candidates if candidate["agent_id"] not in used),
            candidates[0],
        )
        assigned_families = assignments.setdefault(pick["agent_id"], [])
        assigned_families.append(family)
        selected[pick["agent_id"]] = pick
        used.add(pick["agent_id"])
    return selected, assignments, by_family


def _is_supervisor_profile(signal: dict[str, Any]) -> bool:
    text = _normalised(" ".join([
        str(signal.get("profession_id") or ""),
        str(signal.get("role") or ""),
    ]))
    return any(word in text for word in ("planif", "supervis", "orchestr"))


def _supervisor_candidate(
    signals: dict[str, dict[str, Any]], selected: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    active = [
        signal for signal in signals.values()
        if str(signal.get("profile_status") or "") != "retire"
    ]
    if not active:
        return None
    dedicated = [signal for signal in active if _is_supervisor_profile(signal)]
    dedicated.sort(key=lambda signal: (
        -_sortable_reliability(signal.get("reliability")),
        -int(signal.get("level") or 1),
        str(signal.get("agent_id") or ""),
    ))
    if dedicated:
        return dedicated[0]
    pool = list(selected.values()) or active
    pool.sort(key=lambda signal: (
        -_sortable_reliability(signal.get("reliability")),
        -int(signal.get("level") or 1),
        str(signal.get("agent_id") or ""),
    ))
    return pool[0] if pool else None


def _reliability_text(signal: dict[str, Any]) -> str:
    reliability = signal.get("reliability")
    if reliability is None:
        return "fiabilité qualitative neutre (preuve insuffisante)"
    return (
        f"fiabilité qualitative {float(reliability):.2f} "
        f"(niveau {int(signal.get('level') or 1)})"
    )


def _family_labels(families: list[str]) -> str:
    return ", ".join(FAMILY_LABELS.get(family, family) for family in families)


def _team_entry(
    signal: dict[str, Any],
    why: str,
    *,
    role_override: str = "",
) -> dict[str, Any]:
    return {
        "agent_id": str(signal.get("agent_id") or ""),
        "name": str(signal.get("name") or signal.get("agent_id") or ""),
        "role": role_override or str(signal.get("role") or ""),
        "why": why,
    }


def _build_team(
    pattern: str,
    families: list[str],
    signals: dict[str, dict[str, Any]],
    selected: dict[str, dict[str, Any]],
    assignments: dict[str, list[str]],
) -> list[dict[str, Any]]:
    if pattern == "supervisor":
        supervisor = _supervisor_candidate(signals, selected)
        team: list[dict[str, Any]] = []
        supervisor_id = str(supervisor.get("agent_id") or "") if supervisor else ""
        if supervisor is not None:
            covered = assignments.get(supervisor_id) or []
            why = (
                f"supervise l'équipe pour {_family_labels(families) or 'la mission'} "
                f"({_reliability_text(supervisor)} ; rôle d'origine : {supervisor.get('role')})"
            )
            if covered:
                why += f" ; couvre aussi {_family_labels(covered)}"
            team.append(_team_entry(supervisor, why, role_override="superviseur"))
        for agent_id, signal in selected.items():
            if agent_id == supervisor_id:
                continue
            covered = assignments.get(agent_id) or []
            why = (
                f"spécialiste {_family_labels(covered) or 'de la mission'} "
                f"({_reliability_text(signal)})"
            )
            team.append(_team_entry(signal, why))
        return team
    if pattern == "parallel_fan_out":
        team = []
        for agent_id, signal in selected.items():
            covered = assignments.get(agent_id) or []
            why = (
                f"tentative concurrente sur {_family_labels(covered) or 'la mission'} "
                f"({_reliability_text(signal)})"
            )
            team.append(_team_entry(signal, why))
        return team
    # plan_execute : le généraliste s'appuie sur les agents réels qui couvrent la demande.
    team = []
    for agent_id, signal in selected.items():
        covered = assignments.get(agent_id) or []
        why = (
            f"prise en charge {_family_labels(covered) or 'de la mission'} "
            f"en plan & exécute ({_reliability_text(signal)})"
        )
        team.append(_team_entry(signal, why))
    if not team:
        fallback_agent = _supervisor_candidate(signals, selected)
        if fallback_agent is not None:
            team.append(_team_entry(
                fallback_agent,
                f"agent généraliste disponible pour {_family_labels(families) or 'la mission'} "
                f"({_reliability_text(fallback_agent)})",
            ))
    return team


def _family_instability(
    families: list[str],
    signals: dict[str, dict[str, Any]],
    by_family: dict[str, list[dict[str, Any]]],
    *,
    home: str | Path,
    store: Any,
    registry: Any,
    rules: dict[str, Any],
    past: dict[str, Any],
) -> tuple[str, str]:
    threshold = float(rules.get("low_reliability_threshold", 0.5))
    spread_threshold = float(rules.get("unstable_spread", 0.3))
    matched_ids: set[str] = set()
    for family in families:
        matched_ids.update(
            str(signal.get("agent_id") or "")
            for signal in by_family.get(family) or []
        )
    rels = [
        float(signals[agent_id]["reliability"])
        for agent_id in sorted(matched_ids)
        if agent_id in signals and signals[agent_id].get("reliability") is not None
    ]
    if rels:
        average = sum(rels) / len(rels)
        spread = max(rels) - min(rels)
        if average < threshold:
            return "low", f"fiabilité agents basse ({average:.2f} < {threshold:.2f})"
        if spread >= spread_threshold:
            return "unstable", f"fiabilité agents instable (écart {spread:.2f})"
    if store is not None:
        try:
            rows = equipe.validator_coverage(home, store, registry)
        except Exception:
            rows = []
        succeeded = 0
        validated = 0
        for row in rows:
            capability = str(row.get("capability") or "")
            if _capability_family(capability) in families:
                succeeded += int(row.get("tasks_succeeded") or 0)
                validated += int(row.get("tasks_validated") or 0)
        min_tasks = max(1, int(rules.get("min_tasks", 3)))
        if succeeded >= min_tasks:
            rate = validated / succeeded
            if rate < threshold:
                return "low", f"tâches validées {validated}/{succeeded} sous le seuil {threshold:.2f}"
    if past.get("total"):
        if past["failure_rate"] >= 0.5:
            return "low", f"taux d'échec passé {past['failures']}/{past['total']}"
    return "", "aucune preuve de fiabilité basse ou instable"


def _explicit_pattern(request: str, explicit: str) -> tuple[str, str]:
    if explicit and explicit in patterns.PATTERNS:
        return explicit, f"choix explicite « {explicit} » prioritaire"
    historical = patterns.choose(request)
    if historical != patterns.DEFAULT:
        return historical, f"mot-clé historique de la demande ({historical}) prioritaire"
    return "", ""


def _fallback(
    request: str,
    explicit: str,
    reason: str,
    *,
    registry: Any = None,
    home: str | Path | None = None,
    store: Any = None,
) -> dict[str, Any]:
    try:
        pattern = patterns.choose(request, explicit=explicit)
    except Exception:
        pattern = patterns.DEFAULT
    try:
        difficulty = estimate_difficulty(request, store)
    except Exception:
        difficulty = {"level": "simple", "score": 0.0, "factors": ["difficulté non estimée (repli sûr)"]}
    try:
        gaps = capability_gaps(request, registry=registry, home=home)
    except Exception:
        gaps = []
    scores = {
        name: {
            "score": 1.0 if name == pattern else 0.0,
            "detail": "repli sûr : patterns.choose(request)",
        }
        for name in patterns.PATTERNS
    }
    if gaps:
        scores["recherche_outil"] = {
            "score": 0.5,
            "detail": (
                "lacune de capacité : " + ", ".join(gaps)
                + " ; aucun moteur de recherche construit, le Capability Engine existant traite la lacune"
            ),
        }
    why = f"Repli sûr ({reason}) : stratégie historique « {pattern} » (patterns.choose)."
    if gaps:
        why += " Lacune de capacité : " + ", ".join(gaps) + "."
    return {
        "pattern": pattern,
        "team": [],
        "difficulty": difficulty,
        "gaps": gaps,
        "scores": scores,
        "why": why,
        "fallback": True,
    }


def choose_team(
    request: str,
    *,
    explicit: str = "",
    registry: Any = None,
    home: str | Path | None = None,
    store: Any = None,
) -> dict[str, Any]:
    """Choisit une stratégie et une équipe explicables, avec repli sûr vers patterns.choose."""
    try:
        if not home or not Path(home).is_dir():
            return _fallback(
                request, explicit, "home inconnu",
                registry=registry, home=home, store=store,
            )
        difficulty = estimate_difficulty(request, store)
        families = requested_families(request)
        gaps = capability_gaps(request, registry=registry, home=home)
        rules = selection_rules(home)
        if store is not None:
            payload = _cached_team(home, store, registry)
            signals = _signals_from_payload(payload, rules)
        else:
            signals = _signals_from_profiles(home)
        selected, assignments, by_family = _select_specialists(families, signals)
        specialist_families = [family for family in families if by_family.get(family)]
        selected_ids = list(selected)
        reliable_threshold = float(rules.get("reliable_threshold", 0.6))
        reliable_specialists = [
            signal for signal in selected.values()
            if signal.get("reliability") is None
            or float(signal.get("reliability") or 0.0) >= reliable_threshold
        ]
        reliable_ok = bool(selected_ids) and len(reliable_specialists) == len(selected_ids)
        difficulty_level = str(difficulty.get("level") or "simple")
        past = _past_mission_stats(request, store, families)
        instability, instability_detail = _family_instability(
            families, signals, by_family,
            home=home, store=store, registry=registry, rules=rules, past=past,
        )
        # Tentatives concurrentes = plusieurs essais d'UNE même famille fragile ; une mission multi-familles
        # est mieux servie par une équipe de spécialistes sous superviseur (et coûte 3 fois moins de GPU).
        parallel_condition = (
            difficulty_level == "difficile" and instability in ("low", "unstable") and len(families) <= 1
        )

        multi = len(families) >= 2
        generalist_score = 0.70
        if len(families) <= 1:
            generalist_score += 0.05
        else:
            generalist_score -= 0.08 * min(len(families) - 1, 3)
        if difficulty_level == "simple":
            generalist_score += 0.10
        elif difficulty_level == "moyenne":
            generalist_score -= 0.05
        else:
            generalist_score -= 0.15
        generalist_score = max(0.05, min(0.95, generalist_score))
        generalist_detail = (
            f"généraliste : {len(families)} famille(s) de livrables, difficulté {difficulty_level}"
        )

        supervisor_score = 0.15
        supervisor_detail = "moins de deux familles de livrables : un généraliste suffit"
        if multi:
            supervisor_score += 0.35
            if len(specialist_families) >= 2:
                supervisor_score += 0.20
            if reliable_ok:
                supervisor_score += 0.12
            if difficulty_level == "moyenne":
                supervisor_score += 0.08
            elif difficulty_level == "difficile":
                supervisor_score += 0.12
            if not (len(specialist_families) >= 2 and reliable_ok) and difficulty_level != "difficile":
                supervisor_score = min(supervisor_score, 0.30)
            supervisor_score = max(0.05, min(0.90, supervisor_score))
            if supervisor_score > 0.30:
                supervisor_detail = (
                    f"équipe de spécialistes sous superviseur : {len(families)} famille(s), "
                    f"{len(specialist_families)} couverte(s) par un agent, "
                    + ("spécialistes fiables ou neutres" if reliable_ok else "spécialistes sans preuve fiable")
                )
            else:
                supervisor_detail = "spécialistes fiables insuffisants pour une supervision dédiée"
        if parallel_condition:
            supervisor_score = min(supervisor_score, 0.82)

        parallel_score = 0.05
        if parallel_condition:
            parallel_score = 0.95
            parallel_detail = (
                "plusieurs tentatives concurrentes : difficulté élevée et "
                f"fiabilité observée basse/instable ({instability_detail})"
            )
        elif difficulty_level != "difficile":
            parallel_detail = "tentatives concurrentes : difficulté pas assez élevée"
        else:
            parallel_detail = (
                "tentatives concurrentes : fiabilité de la famille non basse/instable "
                f"({instability_detail})"
            )
        parallel_score = max(0.05, min(0.98, parallel_score))

        scores: dict[str, dict[str, Any]] = {
            "plan_execute": {"score": round(generalist_score, 3), "detail": generalist_detail},
            "supervisor": {"score": round(supervisor_score, 3), "detail": supervisor_detail},
            "parallel_fan_out": {"score": round(parallel_score, 3), "detail": parallel_detail},
        }
        if gaps:
            scores["recherche_outil"] = {
                "score": round(min(0.90, 0.50 + 0.10 * len(gaps)), 3),
                "detail": (
                    "lacune de capacité : " + ", ".join(gaps)
                    + " ; aucun moteur de recherche n'est construit, le Capability Engine existant "
                    "laisse traiter la lacune selon son code"
                ),
            }

        explicit_pattern, explicit_reason = _explicit_pattern(request, explicit)
        if explicit_pattern:
            pattern = explicit_pattern
        else:
            pattern = max(
                ("plan_execute", "supervisor", "parallel_fan_out"),
                key=lambda name: (float(scores[name]["score"]), name == "plan_execute"),
            )
        team = _build_team(pattern, families, signals, selected, assignments)
        why_parts: list[str] = []
        if explicit_reason:
            why_parts.append(explicit_reason)
        why_parts.append(f"difficulté {difficulty_level} ({float(difficulty['score']):.2f})")
        if difficulty.get("factors"):
            why_parts.append(str(difficulty["factors"][0]))
        why_parts.append(str(scores[pattern]["detail"]))
        if team:
            why_parts.append(
                "équipe : " + ", ".join(
                    f"{entry['name']} ({entry['role']})" for entry in team[:6]
                )
            )
        if gaps:
            why_parts.append(
                "lacune de capacité : " + ", ".join(gaps)
                + " ; aucun moteur de recherche n'est construit, le Capability Engine existant "
                "traite la lacune selon son code"
            )
        why = ". ".join(part.rstrip(".") for part in why_parts if part) + "."
        return {
            "pattern": pattern,
            "team": team,
            "difficulty": difficulty,
            "gaps": gaps,
            "scores": scores,
            "why": why,
            "fallback": False,
        }
    except Exception as exc:  # noqa: BLE001 — le choix d'équipe ne doit jamais bloquer
        return _fallback(
            request, explicit, f"exception {type(exc).__name__}",
            registry=registry, home=home, store=store,
        )
