"""Création, contexte et administration déterministes des agents de l'Usine.

Un agent est une fiche de métier versionnée dans ``agent_profiles``. Ce module ne
fait aucun appel à un modèle : il lit le registre réel des composants, crée une
fiche par métier effectivement présent (jamais un métier sans capacité réelle),
fournit le contexte propre à une fiche et propose/applique des décisions
d'administration tracées dans des révisions.
"""

from __future__ import annotations

import copy
import difflib
import functools
import json
import re
import threading
import tomllib
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Seuils explicites et configurables (surchargeables par paramètre ou par
# <home>/agent_roster.json / <home>/agents/regles.json).
DEFAULT_THRESHOLDS: dict[str, Any] = {
    "specialize_min_successes": 2,
    "specialize_min_distinct_tickets": 1,
    "retire_inactivity_days": 30,
    "retire_min_failures": 3,
    "retire_failure_rate": 0.6,
    "reactivate_min_successes": 2,
}
RETIRE_INACTIVITY_DAYS = DEFAULT_THRESHOLDS["retire_inactivity_days"]
RETIRE_MIN_FAILURES = DEFAULT_THRESHOLDS["retire_min_failures"]
RETIRE_FAILURE_RATE = DEFAULT_THRESHOLDS["retire_failure_rate"]
SPECIALIZE_MIN_SUCCESSES = DEFAULT_THRESHOLDS["specialize_min_successes"]

_THRESHOLD_ALIASES = {
    "min_failures": "retire_min_failures",
    "failure_rate": "retire_failure_rate",
    "inactivity_days": "retire_inactivity_days",
    "min_successes": "specialize_min_successes",
    "min_specialize_successes": "specialize_min_successes",
    "min_distinct_tickets": "specialize_min_distinct_tickets",
}

_METIER_ORDER = (
    "planification",
    "inspection-visuelle-juge",
    "redaction",
    "image",
    "video",
    "audio",
    "modelisation-3d",
    "logiciel",
)

_METIER_META: dict[str, dict[str, str]] = {
    "planification": {
        "title": "Planificateur",
        "mandate": "Comprendre une demande, la découper et construire un graphe de tâches exécutable avec les capacités réelles.",
    },
    "inspection-visuelle-juge": {
        "title": "Inspecteur visuel et juge",
        "mandate": "Comparer le résultat aux exigences, donner un avis argumenté et décider des défauts à corriger.",
    },
    "redaction": {
        "title": "Rédacteur structuré",
        "mandate": "Produire des contenus structurés valides en suivant les instructions et le schéma demandés.",
    },
    "image": {
        "title": "Producteur d'images",
        "mandate": "Produire des images locales décrites par la demande, puis les rendre disponibles aux étapes suivantes.",
    },
    "video": {
        "title": "Réalisateur vidéo",
        "mandate": "Produire des vidéos courtes à partir d'une description ou d'un storyboard, puis assembler le résultat.",
    },
    "audio": {
        "title": "Producteur audio",
        "mandate": "Produire des sons et des musiques locales vérifiés (durée, silence, saturation).",
    },
    "modelisation-3d": {
        "title": "Modeleur 3D",
        "mandate": "Produire ou préparer un modèle 3D à partir d'une image ou d'une description en utilisant les workflows installés.",
    },
    "logiciel": {
        "title": "Développeur logiciel",
        "mandate": "Écrire, modifier, réparer ou simplifier un projet logiciel tout en préservant ses vérifications.",
    },
}


@functools.lru_cache(maxsize=8192)
def _ascii_lower_str(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value.lower()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _ascii_lower(value: Any) -> str:
    return _ascii_lower_str(str(value or ""))


@functools.lru_cache(maxsize=8192)
def _norm_str(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _ascii_lower_str(value)).strip("_")


def _norm(value: Any) -> str:
    return _norm_str(str(value or ""))


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        values = []
    return [str(item).strip() for item in values if str(item).strip()]


def _field(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _load_components_from_disk(home: str | Path | None) -> dict[str, Any]:
    """Repli déterministe quand aucun registre n'est fourni (planificateur en test)."""
    out: dict[str, Any] = {}
    folders = [Path(__file__).resolve().parent / "components"]
    if home:
        folders.append(Path(home) / "components")
    for folder in folders:
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir()):
            if f.suffix not in (".toml", ".json"):
                continue
            try:
                raw = (
                    tomllib.loads(f.read_text(encoding="utf-8-sig"))
                    if f.suffix == ".toml"
                    else json.loads(f.read_text(encoding="utf-8-sig"))
                )
            except (OSError, ValueError, tomllib.TOMLDecodeError):
                continue
            if isinstance(raw, dict) and raw.get("id"):
                out[str(raw["id"])] = raw
    return out


def _registry_components(registry: Any, home: str | Path | None) -> dict[str, Any]:
    if registry is None:
        return _load_components_from_disk(home)
    components = getattr(registry, "components", None)
    if isinstance(components, dict):
        return dict(components)
    manifests = getattr(registry, "manifests", None)
    if callable(manifests):
        try:
            return {str(_field(m, "id", "")): m for m in manifests() if _field(m, "id", "")}
        except Exception:
            pass
    return {}


def _is_enabled(registry: Any, cid: str, manifest: Any) -> bool:
    enabled = bool(_field(manifest, "enabled", True))
    checker = getattr(registry, "is_enabled", None)
    if callable(checker):
        try:
            enabled = bool(checker(cid))
        except Exception:
            pass
    return enabled


def _metier_for(capability: str, text: str) -> str:
    name = str(capability or "").lower()
    if name.startswith("plan."):
        return "planification"
    if name.startswith("review."):
        return "inspection-visuelle-juge"
    if name.startswith("content."):
        return "redaction"
    if name.startswith(("software.", "code.", "dev.")):
        return "logiciel"
    if name.startswith("audio."):
        return "audio"
    if name == "media.video" or name.startswith("video."):
        return "video"
    if name == "media.image" or name.startswith("image."):
        return "image"
    if name == "media.workflow" or name.startswith("3d."):
        return "modelisation-3d"
    words = _ascii_lower(text)
    if any(w in words for w in ("3d", "blender", "maillage", "modelis", "modeling")):
        return "modelisation-3d"
    if any(w in words for w in ("juge", "judge", "review", "inspect", "avis", "verdict", "comparaison visuelle")):
        return "inspection-visuelle-juge"
    if any(w in words for w in ("audio", "music", "musique", "sound", "son", "sfx")):
        return "audio"
    if "video" in words:
        return "video"
    if "image" in words:
        return "image"
    if any(w in words for w in ("plan", "decompos", "split")):
        return "planification"
    if any(w in words for w in ("structured content", "contenu structure", "redact", "writer", "write structured")):
        return "redaction"
    if any(w in words for w in ("software", "logiciel", "code", "program", "tests", "repair")):
        return "logiciel"
    prefix = name.split(".")[0] if "." in name else (name or "general")
    return "metier-" + re.sub(r"[^a-z0-9]+", "-", prefix).strip("-")


def _metier_meta(profession_id: str) -> dict[str, str]:
    if profession_id in _METIER_META:
        return _METIER_META[profession_id]
    short = profession_id.removeprefix("metier-").replace("-", " ")
    return {"title": "Métier " + short, "mandate": "Exercer les capacités réelles déclarées par le registre : " + short + "."}


def _metier_groups(registry: Any, home: str | Path | None = None) -> list[dict[str, Any]]:
    """Groupe les composants kind="agent" par métier, à partir de leurs capacités et descriptions."""
    components = _registry_components(registry, home)
    groups: dict[str, dict[str, Any]] = {}
    for cid in sorted(components):
        manifest = components[cid]
        kind = _field(manifest, "kind", "")
        if str(getattr(kind, "value", kind) or "").lower() != "agent":
            continue
        enabled = _is_enabled(registry, str(cid), manifest)
        manifest_desc = str(_field(manifest, "description", "") or "")
        for cap in _field(manifest, "capabilities", []) or []:
            name = str(_field(cap, "name", "") or "").strip()
            if not name:
                continue
            cap_desc = str(_field(cap, "description", "") or "")
            profession_id = _metier_for(name, cap_desc + " " + manifest_desc)
            group = groups.setdefault(profession_id, {
                **{key: value for key, value in _metier_meta(profession_id).items()},
                "profession_id": profession_id,
                "required": [],
                "gaps": [],
                "components": [],
            })
            if cid not in group["components"]:
                group["components"].append(cid)
            if enabled:
                if name in group["gaps"]:
                    group["gaps"].remove(name)
                if name not in group["required"]:
                    group["required"].append(name)
            elif name not in group["required"] and name not in group["gaps"]:
                group["gaps"].append(name)
    order = {name: index for index, name in enumerate(_METIER_ORDER)}
    out = []
    for profession_id in sorted(groups, key=lambda name: (order.get(name, len(order)), name)):
        group = groups[profession_id]
        if not group["required"]:
            continue  # jamais de métier sans capacité réelle disponible
        group["required"] = sorted(dict.fromkeys(group["required"]))
        group["gaps"] = sorted(set(group["gaps"]) - set(group["required"]))
        out.append(group)
    return out


_EXPERT_LEADING_WORDS = frozenset({
    "expert", "experte", "experts", "expertes", "specialiste", "specialistes", "specialist",
    "en", "de", "du", "des", "d", "l", "la", "le", "les", "un", "une", "au", "aux",
    "a", "et", "pour", "dans", "sur", "avec", "qui", "que",
})

_EXPERT_STOP_WORDS = frozenset({
    "expert", "experte", "experts", "expertes", "specialiste", "specialistes",
    "specialist", "specialists", "artiste", "artistes", "artist", "artists",
    "responsable", "responsables", "chef", "cheffe", "lead", "senior", "junior",
    "principal", "principale",
    "en", "de", "du", "des", "d", "l", "la", "le", "les", "un", "une", "au", "aux",
    "a", "et", "pour", "dans", "sur", "avec", "qui", "que", "par",
    "of", "and", "the", "for", "in", "on", "with", "to", "by", "at", "or", "an",
})


def _expert_words(label: Any) -> list[str]:
    text = unicodedata.normalize("NFKD", str(label or "").lower()).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"\(e\)s?|\(s\)", " ", text)
    return [word for word in re.split(r"[^a-z0-9]+", text) if word]


def _simple_expert_domain_key(label: Any) -> str:
    words = _expert_words(label)
    start = 0
    while start < len(words) and words[start] in _EXPERT_LEADING_WORDS:
        start += 1
    return "-".join(words[start:])


def _singular_expert_word(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "as", "os")):
        return word[:-1]
    if len(word) > 4 and word.endswith("x") and not word.endswith(("aux", "eux")):
        return word[:-1]
    return word


def _stem_expert_word(word: str) -> str:
    if len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    if len(word) > 5 and word.endswith("eur"):
        word = word[:-3]
    return word


def _base_expert_token(word: str) -> str:
    if not word or word in _EXPERT_STOP_WORDS:
        return ""
    token = _stem_expert_word(_singular_expert_word(word))
    if not token or token in _EXPERT_STOP_WORDS:
        return ""
    return token


def _expert_synonym_lookup(groups: Any) -> dict[str, str]:
    lookup: dict[str, str] = {}
    if not isinstance(groups, (list, tuple)):
        return lookup
    for group in groups:
        if isinstance(group, str):
            group = [group]
        if not isinstance(group, (list, tuple)):
            continue
        tokens: list[str] = []
        for item in group:
            for word in _expert_words(item):
                token = _base_expert_token(word)
                if token and token not in tokens:
                    tokens.append(token)
        if len(tokens) < 2:
            continue
        canonical = tokens[0]
        for token in tokens:
            lookup.setdefault(token, canonical)
    return lookup


def _expert_tokens(label: Any, lookup: dict[str, str] | None = None) -> list[str]:
    tokens: list[str] = []
    for word in _expert_words(label):
        token = _base_expert_token(word)
        if not token:
            continue
        if lookup:
            token = lookup.get(token, token)
        tokens.append(token)
    return sorted(set(tokens))


def _expert_label_similarity(left: list[str] | set[str], right: list[str] | set[str]) -> float:
    a, b = set(left), set(right)
    if not a and not b:
        return 0.0
    if a == b:
        return 1.0
    union = a | b
    jaccard = len(a & b) / len(union) if union else 0.0
    text_a, text_b = " ".join(sorted(a)), " ".join(sorted(b))
    char_similarity = difflib.SequenceMatcher(None, text_a, text_b).ratio()
    return 0.65 * jaccard + 0.35 * char_similarity


def _expert_rules_section(rules: Any = None, home: str | Path | None = None) -> dict[str, Any]:
    from . import equipe

    if rules is None:
        if home is not None:
            loaded, _source = equipe.load_rules(home)
            return copy.deepcopy(loaded.get("experts") or equipe.DEFAULT_RULES["experts"])
        return copy.deepcopy(equipe.DEFAULT_RULES["experts"])
    if isinstance(rules, dict) and any(key in rules for key in ("experts", "xp", "levels")):
        return copy.deepcopy(equipe._normalise_rules(rules)["experts"])
    return copy.deepcopy(
        equipe._normalise_rules({"experts": rules if isinstance(rules, dict) else {}})["experts"]
    )


def group_expert_labels(labels_with_counts: Any, rules: Any = None) -> list[dict[str, Any]]:
    """Regroupe des libellés d'experts par synonymes, pluriels, jetons et n-grammes.

    Retourne une liste de groupes ``{canonical_label, key, members[(label, count)]}``.
    Le canonique est le libellé le plus fréquent, à égalité le plus long puis
    alphabétique. Le seuil et les synonymes viennent de ``rules`` (section
    ``experts`` de ``equipe/regles.json`` ou règles complètes), avec repli prudent.
    """
    expert_rules = _expert_rules_section(rules)
    threshold = float(expert_rules.get("seuil", 0.80))
    lookup = _expert_synonym_lookup(expert_rules.get("synonymes") or [])
    counts: dict[str, int] = {}
    if isinstance(labels_with_counts, dict):
        source_items = list(labels_with_counts.items())
    else:
        source_items = []
        for item in labels_with_counts or []:
            if isinstance(item, str):
                source_items.append((item, 1))
            elif isinstance(item, dict):
                source_items.append((item.get("label") or item.get("name") or "", item.get("count", 1)))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                source_items.append((item[0], item[1]))
    for raw_label, raw_count in source_items:
        label = " ".join(str(raw_label or "").split())
        if not label:
            continue
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            count = 0
        counts[label] = counts.get(label, 0) + count
    entries = []
    for label, count in counts.items():
        tokens = _expert_tokens(label, lookup)
        if not tokens:
            continue
        entries.append((label, count, tokens))
    parent = list(range(len(entries)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for left in range(len(entries)):
        for right in range(left + 1, len(entries)):
            score = _expert_label_similarity(entries[left][2], entries[right][2])
            if score >= threshold:
                union(left, right)
    components: dict[int, list[tuple[str, int]]] = {}
    for index, (label, count, _tokens) in enumerate(entries):
        components.setdefault(find(index), []).append((label, count))
    groups: list[dict[str, Any]] = []
    for members in components.values():
        members.sort(key=lambda item: (-item[1], -len(item[0]), item[0].casefold(), item[0]))
        canonical_label = members[0][0]
        groups.append({
            "canonical_label": canonical_label,
            "key": _simple_expert_domain_key(canonical_label),
            "members": members,
        })
    groups.sort(key=lambda group: (-sum(int(member[1]) for member in group["members"]), group["key"]))
    return groups


def _merged_into_id(profile: dict[str, Any]) -> str:
    if not isinstance(profile, dict):
        return ""
    change = profile.get("change") if isinstance(profile.get("change"), dict) else {}
    if str(change.get("kind") or "") != "merged_into":
        return ""
    target = str(change.get("merged_into") or "").strip()
    if target:
        return target
    summary = str(change.get("summary") or "")
    match = re.search(r"fusionn[ée]e? dans\s+([a-z0-9][a-z0-9_-]+)", summary, re.IGNORECASE)
    return match.group(1) if match else ""


def _is_merged_profile(profile: dict[str, Any]) -> bool:
    return bool(_merged_into_id(profile))


def _canonical_profile_id(agent_id: str, profiles_by_id: dict[str, dict[str, Any]]) -> str:
    current = str(agent_id or "")
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        profile = profiles_by_id.get(current)
        if not isinstance(profile, dict):
            return current
        target = _merged_into_id(profile)
        if not target:
            return current
        current = target
    return current


def _profile_created_key(profile: dict[str, Any]) -> tuple[datetime, str]:
    created = _parse_dt(profile.get("created_at")) or datetime.min.replace(tzinfo=UTC)
    return created, str(profile.get("agent_id") or "")


def _profile_expert_labels(profile: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    profession = profile.get("profession") if isinstance(profile.get("profession"), dict) else {}
    domain = _expert_domain_of(profile)
    for value in (
        profession.get("title"),
        domain,
        domain.replace("-", " "),
        *_strings(profile.get("aliases")),
    ):
        text = " ".join(str(value or "").split())
        if text and text not in labels:
            labels.append(text)
    return labels


def _expert_key_matches(
    label: Any, profile: dict[str, Any], lookup: dict[str, str], threshold: float,
) -> bool:
    label_tokens = _expert_tokens(label, lookup)
    if not label_tokens:
        return False
    simple = _simple_expert_domain_key(label)
    for candidate in _profile_expert_labels(profile):
        if simple and _simple_expert_domain_key(candidate) == simple:
            return True
        candidate_tokens = _expert_tokens(candidate, lookup)
        if not candidate_tokens:
            continue
        if candidate_tokens == label_tokens:
            return True
        if _expert_label_similarity(label_tokens, candidate_tokens) >= threshold:
            return True
    return False


_RESOLVE_MEMO = threading.local()


def _resolve_expert_key(
    label: Any, *, home: str | Path | None = None,
    profiles: list[dict[str, Any]] | None = None, rules: Any = None,
) -> str:
    simple = _simple_expert_domain_key(label)
    if not simple:
        return ""
    if home is None and profiles is None and rules is None:
        return simple
    # Pendant une attribution en masse (_tasks_by_agent) fiches et règles sont fixes : un même libellé
    # donne toujours la même clé, on ne refait pas le rapprochement (difflib) pour chacune des milliers de tâches.
    memo = getattr(_RESOLVE_MEMO, "value", None)
    memo_key = (str(label), str(home)) if memo is not None else None
    if memo is not None and memo_key in memo:
        return memo[memo_key]
    value = _resolve_expert_key_uncached(label, simple, home=home, profiles=profiles, rules=rules)
    if memo is not None:
        memo[memo_key] = value
    return value


def _resolve_expert_key_uncached(
    label: Any, simple: str, *, home: str | Path | None, profiles: Any, rules: Any,
) -> str:
    expert_rules = _expert_rules_section(rules=rules, home=home)
    threshold = float(expert_rules.get("seuil", 0.80))
    lookup = _expert_synonym_lookup(expert_rules.get("synonymes") or [])
    if profiles is None:
        from . import agent_profiles

        try:
            profiles = agent_profiles.list_profiles(home) if home else []
        except (OSError, ValueError):
            profiles = []
    rows = [
        profile for profile in profiles
        if isinstance(profile, dict) and _is_domain_expert(profile) and not _is_merged_profile(profile)
    ]
    matches = [
        profile for profile in rows
        if _expert_key_matches(label, profile, lookup, threshold)
    ]
    if not matches:
        return simple
    matches.sort(key=_profile_created_key)
    return str(_expert_domain_of(matches[0]) or simple)


def expert_domain_key(label: Any, home: str | Path | None = None) -> str:
    """Clé de domaine stable d'un libellé d'expert (vide si aucun domaine réel).

    Sans ``home`` : « Expert en conception de personnages » et « Conception de
    personnages » donnent la même clé simple. Avec ``home``, la clé devient celle
    de la fiche canonique quand un alias historisé ou le rapprochement (synonymes,
    jetons, n-grammes, seuil configuré) désigne une fiche existante.
    """
    simple = _simple_expert_domain_key(label)
    if not simple:
        return ""
    if home is None:
        return simple
    return _resolve_expert_key(label, home=home)


def _clean_expert_label(label: Any) -> str:
    text = " ".join(str(label or "").split()).strip()
    if not text:
        return ""
    return text[:1].upper() + text[1:]


def _expert_mandate(title: str, focus: Any = "") -> str:
    detail = " ".join(str(focus or "").split()).strip()
    if detail:
        return f"Donner un avis d'expert sur ce domaine : {detail}."
    return (
        f"Donner un avis d'expert sur le domaine « {title} » : vérifier le résultat au regard de ce domaine "
        "et argumenter chaque remarque."
    )


def _expert_domain_of(profile: dict[str, Any]) -> str:
    if not isinstance(profile, dict):
        return ""
    explicit = str(profile.get("expert_domain") or "").strip()
    if explicit:
        return explicit
    profession = profile.get("profession") if isinstance(profile.get("profession"), dict) else {}
    profession_id = str(profession.get("id") or "")
    if profession_id.startswith("expert-"):
        return profession_id[len("expert-"):]
    return ""


def _is_domain_expert(profile: dict[str, Any]) -> bool:
    return bool(_expert_domain_of(profile))


def find_expert_profile(
    home: str | Path | None, label_or_key: Any, profiles: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Fiche d'expert de domaine déjà créée (lecture seule, aucun doublon, aucun retrait ignoré)."""
    if not home:
        return None
    from . import agent_profiles

    rows = profiles if profiles is not None else agent_profiles.list_profiles(home)
    key = _resolve_expert_key(label_or_key, home=home, profiles=rows)
    if not key:
        return None
    matches = [
        profile for profile in rows
        if isinstance(profile, dict) and not _is_merged_profile(profile)
        and _expert_domain_of(profile) == key
    ]
    if not matches:
        simple = _simple_expert_domain_key(label_or_key)
        matches = [
            profile for profile in rows
            if isinstance(profile, dict) and not _is_merged_profile(profile)
            and _expert_domain_of(profile) == simple
        ]
    if not matches:
        return None
    matches.sort(key=lambda profile: str(profile.get("agent_id") or ""))
    return matches[0]


def ensure_expert(home: str | Path | None, label: Any, focus: Any = "") -> dict[str, Any] | None:
    """Fiche d'expert d'un domaine, créée une seule fois et historisée comme les autres."""
    if not home:
        return None
    key = expert_domain_key(label, home)
    if not key:
        return None
    existing = find_expert_profile(home, label)
    if existing is not None:
        return existing  # y compris une fiche retirée : jamais recréée silencieusement
    from . import agent_profiles, formation

    title = _clean_expert_label(label)
    base = ("agent_expert_" + key)[:58].strip("_")
    try:
        agent_id = formation._free_agent_id(home, base)
        return agent_profiles.create_initial(
            home, agent_id,
            profession_id="expert-" + key,
            title=title,
            mandate=_expert_mandate(title, focus),
            specialties=[key],
            required_capabilities=["review.expert"],
            gaps=["aucune maîtrise déclarée"],
            expert_domain=key,
        )
    except (ValueError, OSError):
        return None


def _expert_profile_label(profile: dict[str, Any]) -> str:
    profession = profile.get("profession") if isinstance(profile.get("profession"), dict) else {}
    label = " ".join(str(profession.get("title") or "").split())
    if label:
        return label
    return _expert_domain_of(profile).replace("-", " ").strip()


def _kept_evidence_summary(profile: dict[str, Any]) -> tuple[list[str], list[str]]:
    mission_ids = sorted({
        str(item.get("ticket_id") or "").strip()
        for item in profile.get("missions") or []
        if isinstance(item, dict) and str(item.get("ticket_id") or "").strip()
    })
    method_ids = sorted({
        str(item.get("method_id") or item.get("claim_id") or "").strip()
        for item in profile.get("methods") or []
        if isinstance(item, dict) and str(item.get("method_id") or item.get("claim_id") or "").strip()
    })
    return mission_ids, method_ids


_FRENCH_EXPERT_LABEL = re.compile(r"^\s*expert(?:e)?\s+(?:en|de|du|des|d')\s*\S", re.IGNORECASE)


def best_expert_title(labels: list[str]) -> str:
    """Libellé français « Expert en … » le plus descriptif d'un groupe, sinon chaîne vide.

    Règle générale : préférer le libellé français « Expert en/de … » (le plus long, donc
    le plus descriptif, puis l'ordre alphabétique) ; sans libellé français, on ne change rien.
    """
    french = [" ".join(str(label or "").split()) for label in labels if _FRENCH_EXPERT_LABEL.match(str(label or ""))]
    if not french:
        return ""
    return sorted(french, key=lambda label: (-len(label), label.casefold()))[0]


def retitle_expert_canonicals(home: str | Path | None, *, apply: bool = False) -> list[dict[str, Any]]:
    """Donne à chaque expert fusionné (qui a des alias) le libellé français le plus parlant.

    Nouvelle révision ``title_changed`` ; l'ancien titre reste dans les alias.
    """
    if not home:
        return []
    from . import agent_profiles

    out: list[dict[str, Any]] = []
    for profile in agent_profiles.list_profiles(home):
        if not (_is_domain_expert(profile) and str(profile.get("status") or "") != "retire"):
            continue
        aliases = _strings(profile.get("aliases"))
        if not aliases:
            continue
        title = _expert_profile_label(profile)
        best = best_expert_title([title, *aliases])
        if not best or best == title:
            continue
        row = {"agent_id": str(profile.get("agent_id") or ""), "before": title, "after": best, "applied": False}
        if apply:
            updated = agent_profiles.set_title(
                home, row["agent_id"], best, by="factory_rule:agent_roster",
                reason="libellé français le plus parlant du groupe d'experts fusionnés",
            )
            row["revision"] = updated.get("revision")
            row["applied"] = True
        out.append(row)
    return out


def merge_expert_profiles(
    home: str | Path | None, *, apply: bool = False, rules: Any = None,
) -> list[dict[str, Any]]:
    """Fusionne les fiches d'experts actives qui se recouvrent (dry-run par défaut).

    La fiche la plus ancienne (created_at, puis agent_id) reste canonique et reçoit
    les libellés des doublons comme alias dans une nouvelle révision ``alias_added``.
    Chaque doublon passe au statut ``retire`` par une nouvelle révision
    ``merged_into`` qui garde tout son historique, ses missions et ses méthodes.
    """
    if not home:
        return []
    from . import agent_profiles

    profiles = agent_profiles.list_profiles(home)
    active = [
        profile for profile in profiles
        if isinstance(profile, dict) and _is_domain_expert(profile)
        and str(profile.get("status") or "") != "retire"
    ]
    if len(active) < 2:
        return []
    label_counts: dict[str, int] = {}
    profiles_by_label: dict[str, list[dict[str, Any]]] = {}
    for profile in active:
        label = _expert_profile_label(profile)
        if not label:
            continue
        label_counts[label] = label_counts.get(label, 0) + 1
        profiles_by_label.setdefault(label, []).append(profile)
    groups = group_expert_labels(label_counts, _expert_rules_section(rules=rules, home=home))
    results: list[dict[str, Any]] = []
    for group in groups:
        member_labels = {str(label) for label, _count in group["members"]}
        grouped: dict[str, dict[str, Any]] = {}
        for label in member_labels:
            for profile in profiles_by_label.get(label, []):
                agent_id = str(profile.get("agent_id") or "")
                if agent_id:
                    grouped[agent_id] = profile
        if len(grouped) < 2:
            continue
        ordered = sorted(grouped.values(), key=_profile_created_key)
        canonical = ordered[0]
        canonical_id = str(canonical.get("agent_id") or "")
        duplicates = ordered[1:]
        known_labels = {
            _expert_profile_label(canonical).casefold(),
            _expert_domain_of(canonical).casefold(),
            _expert_domain_of(canonical).replace("-", " ").casefold(),
            *[label.casefold() for label in _strings(canonical.get("aliases"))],
        }
        aliases_to_add: list[str] = []
        duplicate_details: list[dict[str, Any]] = []
        for duplicate in duplicates:
            duplicate_id = str(duplicate.get("agent_id") or "")
            labels = [_expert_profile_label(duplicate), *_strings(duplicate.get("aliases"))]
            for label in labels:
                label = " ".join(str(label or "").split())
                if not label or label.casefold() in known_labels:
                    continue
                known_labels.add(label.casefold())
                aliases_to_add.append(label)
            mission_ids, method_ids = _kept_evidence_summary(duplicate)
            summary = f"fusionnée dans {canonical_id}"
            kept_parts: list[str] = []
            if mission_ids:
                kept_parts.append("missions conservées : " + ", ".join(mission_ids))
            if method_ids:
                kept_parts.append("méthodes conservées : " + ", ".join(method_ids))
            if kept_parts:
                summary += " (" + " ; ".join(kept_parts) + ")"
            duplicate_details.append({
                "agent_id": duplicate_id,
                "label": _expert_profile_label(duplicate),
                "missions": mission_ids,
                "methods": method_ids,
                "summary": summary,
                "revision_before": duplicate.get("revision"),
            })
        result: dict[str, Any] = {
            "canonical_id": canonical_id,
            "canonical_label": _expert_profile_label(canonical),
            "key": group["key"],
            "aliases": list(aliases_to_add),
            "duplicates": duplicate_details,
            "before": len(ordered),
            "after": 1,
            "applied": False,
        }
        if apply:
            if aliases_to_add:
                agent_profiles.add_aliases(
                    home, canonical_id, aliases_to_add,
                    by="factory_rule:agent_roster",
                    reason=f"fusion des fiches experts synonymes dans {canonical_id}",
                )
            for detail in duplicate_details:
                duplicate_id = str(detail["agent_id"])
                if not duplicate_id:
                    continue
                current = agent_profiles.load_profile(home, duplicate_id)
                new = copy.deepcopy(current)
                change = {
                    "kind": "merged_into",
                    "summary": str(detail["summary"]),
                    "merged_into": canonical_id,
                    "missions": list(detail["missions"]),
                    "methods": list(detail["methods"]),
                    "proposed_by": "factory_rule:agent_roster",
                    "decided_by": "owner",
                }
                updated = agent_profiles._next_revision(
                    home, duplicate_id, new, change, status="retire",
                )
                detail["revision"] = updated.get("revision")
            canonical_after = agent_profiles.load_profile(home, canonical_id)
            result["canonical_revision"] = canonical_after.get("revision")
            result["applied"] = True
        results.append(result)
    results.sort(key=lambda item: (-int(item["before"]), str(item["key"])))
    return results


def _task_capability(task: Any) -> str:
    if isinstance(task, dict):
        return str(task.get("capability") or "")
    return str(getattr(task, "capability", "") or "")


def _task_params(task: Any) -> dict[str, Any]:
    if isinstance(task, dict):
        params = task.get("params")
    else:
        params = getattr(task, "params", None)
    return params if isinstance(params, dict) else {}


def task_expert_request(task: Any, home: str | Path | None = None) -> tuple[str, str]:
    """Libellé et clé de domaine demandés par une tâche d'avis (vide si aucun expert nommé)."""
    capability = _task_capability(task)
    if capability not in ("review.expert", "review.visual_compare"):
        return "", ""
    expert = _task_params(task).get("expert")
    if not isinstance(expert, dict):
        return "", ""
    label = _clean_expert_label(expert.get("name"))
    if not label:
        return "", ""
    key = expert_domain_key(label, home)
    if not key:
        return "", ""
    return label, key


def agent_for_task(home: str | Path | None, task: Any, *, create: bool = True) -> dict[str, Any] | None:
    """Agent d'une tâche : l'expert de son domaine nommé dans params.expert, sinon par capacité.

    Une tâche review.expert (ou review.visual_compare avec params.expert) qui nomme un
    expert ne retombe jamais sur le juge généraliste : sans fiche existante et hors
    création, elle reste sans agent (lecture seule).
    """
    if not home:
        return None
    params = _task_params(task)
    explicit = params.get("agent_id") or (task.get("agent_id") if isinstance(task, dict) else getattr(task, "agent_id", ""))
    if isinstance(explicit, (list, tuple)):
        explicit = explicit[0] if explicit else ""
    explicit_id = str(explicit or "").strip()
    if explicit_id:
        try:
            from . import agent_profiles

            profile = agent_profiles.load_profile(home, explicit_id)
        except (KeyError, ValueError, json.JSONDecodeError, OSError):
            return None
        seen: set[str] = set()
        while isinstance(profile, dict) and explicit_id not in seen:
            seen.add(explicit_id)
            target = _merged_into_id(profile)
            if not target:
                return profile
            try:
                profile = agent_profiles.load_profile(home, target)
                explicit_id = target
            except (KeyError, ValueError, json.JSONDecodeError, OSError):
                return profile
        return profile
    label, _key = task_expert_request(task, home=home)
    if label:
        if create:
            expert = params.get("expert")
            focus = expert.get("focus") if isinstance(expert, dict) else ""
            return ensure_expert(home, label, str(focus or ""))
        return find_expert_profile(home, label)
    return agent_for_capability(home, _task_capability(task))


def task_agent_identity(home: str | Path | None, task: Any, *, create: bool = False) -> dict[str, str]:
    """Champs agent_id/agent_name/agent_role prêts pour une tâche, depuis le backend uniquement."""
    if not home:
        return {}
    profile = agent_for_task(home, task, create=create)
    if not isinstance(profile, dict):
        return {}
    from . import agent_profiles

    identity = agent_profiles.agent_identity(profile, home=home)
    return {
        "agent_id": str(profile.get("agent_id") or ""),
        "agent_name": identity["name"],
        "agent_role": identity["role"],
    }


def ensure_roster(home: str | Path | None, registry: Any) -> list[dict[str, Any]]:
    """Crée une fiche par métier réellement présent dans le registre.

    Idempotent : une fiche existante qui couvre le même ``profession_id`` est
    réutilisée telle quelle (l'Orchestrateur existant n'est jamais modifié).
    Retourne uniquement les fiches créées.
    """
    if not home:
        return []
    from . import agent_profiles, formation

    profiles = agent_profiles.list_profiles(home)
    by_profession: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        profession = profile.get("profession") or {}
        key = _norm(profession.get("id") or profession.get("title") or profile.get("agent_id"))
        if key:
            by_profession.setdefault(key, profile)
    created: list[dict[str, Any]] = []
    for group in _metier_groups(registry, home):
        key = _norm(group["profession_id"])
        if key in by_profession:
            continue
        base = ("agent_" + group["profession_id"].replace("-", "_").replace(" ", "_"))[:60].strip("_")
        try:
            agent_id = formation._free_agent_id(home, base)
            profile = agent_profiles.create_initial(
                home, agent_id, profession_id=group["profession_id"],
                title=group["title"], mandate=group["mandate"],
                specialties=[group["profession_id"]],
                required_capabilities=group["required"],
                gaps=group["gaps"],
            )
        except (ValueError, OSError):
            continue
        by_profession[key] = profile
        created.append({
            "agent_id": agent_id,
            "profession_id": (profile.get("profession") or {}).get("id") or group["profession_id"],
            "title": (profile.get("profession") or {}).get("title") or group["title"],
            "capabilities": list(group["required"]),
            "gaps": list(group["gaps"]),
            "components": list(group["components"]),
            "created": True,
        })
    return created


def staffing_proposal(home: str | Path | None, registry: Any, task_capabilities: list[str] | tuple[str, ...]) -> dict[str, Any] | None:
    """Propose des rôles du registre pour les capacités réelles d'un plan.

    Sert au planificateur : chaque capacité est attribuée au rôle qui la porte,
    puis ``staffing.assign_agents`` fait l'attribution des tâches.
    """
    if not home:
        return None
    from . import agent_profiles

    groups = _metier_groups(registry, home)
    profiles = agent_profiles.list_profiles(home)
    by_profession: dict[str, dict[str, Any]] = {}
    for profile in profiles:
        profession = profile.get("profession") or {}
        key = _norm(profession.get("id") or profession.get("title") or profile.get("agent_id"))
        if key:
            by_profession.setdefault(key, profile)
    capabilities = list(dict.fromkeys(str(c) for c in task_capabilities if str(c or "").strip()))
    roles: dict[str, dict[str, Any]] = {}
    for capability in capabilities:
        for group in groups:
            profile = by_profession.get(_norm(group["profession_id"]))
            if not profile or str(profile.get("status") or "") == "retire":
                continue
            declared = _strings(profile.get("required_capabilities"))
            if capability not in declared:
                continue
            agent_id = str(profile.get("agent_id") or "")
            role = roles.get(agent_id)
            if role is None:
                profession = profile.get("profession") or {}
                role = {
                    "profession_id": str(profession.get("id") or group["profession_id"]),
                    "title": str(profession.get("title") or group["title"]),
                    "agent_id": agent_id,
                    "capabilities": [],
                    "why": "capacité réelle du registre portée par ce rôle",
                }
                roles[agent_id] = role
            if capability not in role["capabilities"]:
                role["capabilities"].append(capability)
            break
    if not roles:
        return None
    ordered = list(roles.values())
    return {
        "primary_profession": ordered[0],
        "complementary_professions": ordered[1:],
        "required_capabilities": capabilities,
        "missing_capabilities": [],
        "rationale": "attribution déterministe des capacités du plan aux rôles issus du registre",
    }


def role_context(home: str | Path | None, agent_id: str, limit: int = 1800) -> str:
    """Contexte propre à UN rôle, construit uniquement depuis sa fiche versionnée."""
    if not home or not agent_id:
        return ""
    from . import agent_profiles

    try:
        profile = agent_profiles.load_profile(home, str(agent_id))
    except (KeyError, ValueError, json.JSONDecodeError, OSError):
        return ""
    profession = profile.get("profession") or {}
    lines = [
        "ROLE CONTEXT (fiche de ce rôle uniquement; n'utilise aucun contexte d'un autre rôle):",
        f"- agent {profile.get('agent_id')} | révision {profile.get('revision')} | statut {profile.get('status')}",
        f"- métier : {profession.get('title', '')} — {profession.get('mandate', '')}",
    ]
    capabilities = _strings(profile.get("required_capabilities"))
    if capabilities:
        lines.append("- capacités déclarées (déclaration, jamais maîtrise) : " + ", ".join(capabilities))
    methods = [m for m in profile.get("methods") or [] if isinstance(m, dict) and not m.get("withdrawn")]
    trusted = [m for m in methods if str(m.get("status") or "") in ("validated", "reusable")]
    if trusted:
        lines.append("Méthodes validées de ce rôle (à utiliser sous leurs conditions) :")
        for method in trusted[:12]:
            lines.append(
                f"- {method.get('method_id') or method.get('claim_id')} [{method.get('status')}] — "
                f"{method.get('title', '')}: {str(method.get('summary') or '')[:400]}"
            )
            conditions = _strings(method.get("conditions"))
            if conditions:
                lines.append("  Conditions: " + "; ".join(conditions[:4]))
    else:
        lines.append("Aucune méthode validée ou réutilisable pour ce rôle.")
    lessons = [
        m for m in methods
        if str(m.get("method_id") or "").startswith(("lesson-", "observed-"))
        and str(m.get("status") or "") != "rejected"
    ]
    if lessons:
        lines.append("Leçons issues des échecs et réussites observés de ce rôle (cautions, pas une maîtrise) :")
        for method in lessons[:12]:
            lines.append(
                f"- [{method.get('status', 'hypothesis')}] {method.get('title', '')}: "
                f"{str(method.get('summary') or '')[:400]}"
            )
    missions = [m for m in profile.get("missions") or [] if isinstance(m, dict)]
    if missions:
        lines.append("Missions observées de ce rôle (preuves) :")
        for mission in missions[-6:]:
            lines.append(
                f"- ticket {mission.get('ticket_id', '')} : "
                + ("réussie" if mission.get("success") else "échec ou incomplète")
            )
    gaps = _strings(profile.get("gaps"))
    if gaps:
        lines.append("- manques connus : " + ", ".join(gaps[:20]))
    text = "\n".join(lines)
    return text[: int(limit)] if limit else text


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


def _thresholds(home: str | Path, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    values = dict(DEFAULT_THRESHOLDS)
    for path in (Path(home) / "agent_roster.json", Path(home) / "agents" / "regles.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        nested = data.get("review") or data.get("thresholds") or data
        if isinstance(nested, dict):
            for raw_key, value in nested.items():
                key = _THRESHOLD_ALIASES.get(str(raw_key), str(raw_key))
                if key in values:
                    values[key] = value
    for key, value in (overrides or {}).items():
        name = _THRESHOLD_ALIASES.get(str(key), str(key))
        if name in values:
            values[name] = value
    return values


def _assigned_agent_ids(task: Any) -> list[str]:
    params = _task_params(task)
    value = params.get("agent_id") or (task.get("agent_id") if isinstance(task, dict) else getattr(task, "agent_id", ""))
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item or "").strip()]
    return [str(value)] if str(value or "").strip() else []


_ORCHESTRATOR_IDS = frozenset({"orchestration", "orchestrateur", "agent_orchestrateur", "orchestrator"})


def _is_orchestrator_profile(profile: dict[str, Any]) -> bool:
    profession = profile.get("profession") or {}
    names = {
        _norm(profession.get("id")),
        _norm(profession.get("title")),
        _norm(profile.get("agent_id")),
    }
    return bool(names & _ORCHESTRATOR_IDS)


def agent_for_capability(home: str | Path | None, capability: str) -> dict[str, Any] | None:
    """Fiche de métier active (non retirée) qui porte cette capacité, sinon ``None``.

    Un rôle de métier est préféré à l'orchestrateur généraliste lorsque les deux
    déclarent la même capacité. La lecture ne modifie aucune donnée.
    """
    if not home:
        return None
    name = str(capability or "").strip()
    if not name:
        return None
    from . import agent_profiles

    try:
        profiles = agent_profiles.list_profiles(home)
    except (OSError, ValueError):
        return None
    active = [
        profile for profile in profiles
        if str(profile.get("status") or "") != "retire"
        and name in _required_capabilities(profile)
    ]
    if name == "review.expert":
        # un expert de domaine n'est attribué que par le NOM d'expert de la tâche ;
        # la capacité seule garde le juge comme repli historique.
        active = [profile for profile in active if not _is_domain_expert(profile)]
    metier = [profile for profile in active if not _is_orchestrator_profile(profile)]
    candidates = metier or active
    if not candidates:
        # aucune fiche ne porte la capacité : le généraliste actif la prend (jamais de tâche sans agent)
        fallback = [
            profile for profile in profiles
            if str(profile.get("status") or "") != "retire" and _is_orchestrator_profile(profile)
        ]
        fallback.sort(key=lambda profile: str(profile.get("agent_id") or ""))
        return fallback[0] if fallback else None
    candidates.sort(key=lambda profile: str(profile.get("agent_id") or ""))
    return candidates[0]


def _required_capabilities(profile: dict[str, Any]) -> set[str]:
    return set(_strings(profile.get("required_capabilities")))


def _task_attributed_to(
    task: Any,
    profile: dict[str, Any],
    profiles_by_id: dict[str, dict[str, Any]],
    metier_ids: set[str],
    *,
    home: str | Path | None = None,
    rules: Any = None,
) -> bool:
    """Attribue une tâche réelle à un rôle sans inventer de preuve.

    (a) l'agent est désigné explicitement, sauf l'orchestrateur généraliste quand
    un autre rôle porte déjà la capacité ; (b) la capacité figure dans les
    ``required_capabilities`` d'une fiche de métier et aucun autre agent de
    métier n'est désigné explicitement. L'orchestrateur n'est donc évalué que
    sur les capacités qu'aucune fiche de métier ne porte.
    """
    agent_id = str(profile.get("agent_id") or "")
    if _is_merged_profile(profile):
        return False
    explicit = [
        _canonical_profile_id(raw_id, profiles_by_id)
        for raw_id in _assigned_agent_ids(task)
    ]
    capability = _task_capability(task)
    is_orchestrator = _is_orchestrator_profile(profile)
    label, _simple_key = task_expert_request(task)
    expert_key = ""
    if label:
        expert_key = _resolve_expert_key(
            label, home=home, profiles=list(profiles_by_id.values()), rules=rules,
        )
    if agent_id in explicit:
        if not is_orchestrator:
            return True
        carried_by_metier = any(
            other_id != agent_id and capability and capability in _required_capabilities(other)
            for other_id, other in profiles_by_id.items()
            if other_id in metier_ids
        )
        return not carried_by_metier
    if expert_key:
        # tâche d'avis nommée pour un domaine : seul l'expert de ce domaine l'hérite
        # (par son nom dans params.expert), jamais le juge généraliste par capacité.
        if any(other_id in metier_ids and other_id != agent_id for other_id in explicit):
            return False
        return (
            not is_orchestrator
            and _is_domain_expert(profile)
            and _expert_domain_of(profile) == expert_key
        )
    if is_orchestrator:
        # généraliste de repli : toute capacité qu'aucune fiche de métier ne porte (ex. outils de projet)
        if not capability or any(other_id in metier_ids for other_id in explicit):
            return False
        return not any(
            capability in _required_capabilities(other)
            for other_id, other in profiles_by_id.items()
            if other_id in metier_ids and str(other.get("status") or "") != "retire"
        )
    if not capability or capability not in _required_capabilities(profile):
        return False
    if any(other_id in metier_ids and other_id != agent_id for other_id in explicit):
        return False
    return True


def _tasks_by_agent(
    store: Any, profiles: list[dict[str, Any]],
    *, home: str | Path | None = None, rules: Any = None,
) -> dict[str, list[Any]]:
    profiles_by_id = {
        str(profile.get("agent_id") or ""): profile
        for profile in profiles
        if str(profile.get("agent_id") or "")
    }
    expert_rules = _expert_rules_section(rules=rules, home=home)
    metier_ids = {agent_id for agent_id, profile in profiles_by_id.items() if not _is_orchestrator_profile(profile)}
    out: dict[str, list[Any]] = {agent_id: [] for agent_id in profiles_by_id}
    if store is None or not hasattr(store, "find"):
        return out
    _RESOLVE_MEMO.value = {}
    try:
        return _tasks_by_agent_memoized(store, profiles_by_id, expert_rules, metier_ids, out, home)
    finally:
        _RESOLVE_MEMO.value = None


def _tasks_by_agent_memoized(
    store: Any, profiles_by_id: dict[str, dict[str, Any]], expert_rules: Any,
    metier_ids: set[str], out: dict[str, list[Any]], home: str | Path | None,
) -> dict[str, list[Any]]:
    try:
        from .contracts import Task

        tasks = store.find(Task)
    except Exception:
        return out
    # Index des candidats possibles : _task_attributed_to ne peut répondre « oui » que pour un agent désigné
    # explicitement, un généraliste, l'expert du domaine nommé ou un rôle qui déclare la capacité.
    by_capability: dict[str, list[str]] = {}
    by_expert_key: dict[str, list[str]] = {}
    orchestrators: list[str] = []
    for agent_id, profile in profiles_by_id.items():
        if _is_merged_profile(profile):
            continue
        if _is_orchestrator_profile(profile):
            orchestrators.append(agent_id)
        for capability in _required_capabilities(profile):
            by_capability.setdefault(capability, []).append(agent_id)
        if _is_domain_expert(profile):
            key = _expert_domain_of(profile)
            if key:
                by_expert_key.setdefault(key, []).append(agent_id)
    for task in tasks:
        candidates = set(orchestrators)
        candidates.update(
            resolved for resolved in (
                _canonical_profile_id(raw_id, profiles_by_id)
                for raw_id in _assigned_agent_ids(task)
            ) if resolved in profiles_by_id
        )
        candidates.update(by_capability.get(_task_capability(task), ()))
        label, _simple_key = task_expert_request(task)
        expert_key = (
            _resolve_expert_key(
                label, home=home, profiles=profiles_by_id.values(), rules=expert_rules,
            )
            if label else ""
        )
        if expert_key:
            candidates.update(by_expert_key.get(expert_key, ()))
        for agent_id in candidates:
            if _task_attributed_to(
                task, profiles_by_id[agent_id], profiles_by_id, metier_ids,
                home=home, rules=expert_rules,
            ):
                out[agent_id].append(task)
    return out


def _latest_missions(profile: dict[str, Any]) -> list[dict[str, Any]]:
    by_ticket: dict[str, dict[str, Any]] = {}
    for raw in profile.get("missions") or []:
        if not isinstance(raw, dict) or not raw.get("ticket_id"):
            continue
        ticket_id = str(raw["ticket_id"])
        if ticket_id not in by_ticket or str(raw.get("recorded_at") or "") >= str(by_ticket[ticket_id].get("recorded_at") or ""):
            by_ticket[ticket_id] = raw
    return list(by_ticket.values())


def _decision(profile: dict[str, Any], action: str, summary: str, reason: str, *, ticket_ids: set[str], task_ids: set[str], **extra: Any) -> dict[str, Any]:
    tickets = sorted(str(item) for item in ticket_ids if str(item or "").strip())
    tasks = sorted(str(item) for item in task_ids if str(item or "").strip())
    return {
        "agent_id": profile.get("agent_id"),
        "profession_id": (profile.get("profession") or {}).get("id", ""),
        "action": action,
        "kind": action,
        "decision": action,
        "summary": summary,
        "reason": reason,
        "evidence": {"ticket_ids": tickets, "task_ids": tasks},
        "evidence_ticket_ids": tickets,
        "evidence_task_ids": tasks,
        "applied": False,
        "revision_before": profile.get("revision"),
        "revision": profile.get("revision"),
        "status_before": profile.get("status"),
        "status_after": profile.get("status"),
        **extra,
    }


def review_roster(
    home: str | Path,
    store: Any,
    now: Any = None,
    *,
    apply: bool = False,
    dry_run: bool | None = None,
    thresholds: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Examine les résultats réels et propose/applique des décisions par rôle.

    ``dry_run=True`` par défaut : aucune écriture. ``apply=True`` (ou
    ``dry_run=False``) applique chaque décision dans une nouvelle révision
    versionnée de la fiche. Un rôle sans preuve n'est jamais modifié.
    """
    from . import agent_profiles

    if dry_run is not None:
        apply = not bool(dry_run)
    if not home:
        return []
    current_now = _parse_dt(now) or datetime.now(UTC)
    limits = _thresholds(home, thresholds)
    decisions: list[dict[str, Any]] = []
    profiles = sorted(agent_profiles.list_profiles(home), key=lambda p: str(p.get("agent_id") or ""))
    tasks_by_agent = _tasks_by_agent(store, profiles, home=home)
    for profile in profiles:
        agent_id = str(profile.get("agent_id") or "")
        if not agent_id:
            continue
        missions = _latest_missions(profile)
        tasks = tasks_by_agent.get(agent_id, [])
        mission_tickets = {str(m.get("ticket_id") or "") for m in missions if m.get("ticket_id")}
        fail_tickets: set[str] = set()
        fail_task_ids: set[str] = set()
        failure_count = 0
        success_count = 0
        for mission in missions:
            if mission.get("success"):
                success_count += 1
            else:
                failure_count += 1
                if mission.get("ticket_id"):
                    fail_tickets.add(str(mission["ticket_id"]))
        success_by_capability: dict[str, dict[str, set[str]]] = {}
        recent_success_tickets: set[str] = set()
        recent_success_tasks: set[str] = set()
        retired_stamp = _parse_dt(profile.get("updated_at"))
        for task in tasks:
            ticket_id = str(getattr(task, "ticket_id", "") or "")
            task_id = str(getattr(task, "id", "") or "")
            status = str(getattr(task.status, "value", task.status) or "")
            capability = str(getattr(task, "capability", "") or "")
            updated = _parse_dt(getattr(task, "updated_at", None)) or _parse_dt(getattr(task, "created_at", None))
            if status == "succeeded":
                if capability:
                    entry = success_by_capability.setdefault(capability, {"tickets": set(), "tasks": set()})
                    entry["tasks"].add(task_id)
                    if ticket_id:
                        entry["tickets"].add(ticket_id)
                if ticket_id not in mission_tickets:
                    success_count += 1
                if str(profile.get("status") or "") == "retire" and retired_stamp and updated and updated >= retired_stamp:
                    recent_success_tasks.add(task_id)
                    if ticket_id:
                        recent_success_tickets.add(ticket_id)
            elif status in ("failed", "blocked"):
                if ticket_id not in mission_tickets:
                    failure_count += 1
                fail_task_ids.add(task_id)
                if ticket_id:
                    fail_tickets.add(ticket_id)
        for mission in missions:
            if not mission.get("success"):
                continue
            recorded = _parse_dt(mission.get("recorded_at"))
            if str(profile.get("status") or "") == "retire" and retired_stamp and recorded and recorded >= retired_stamp:
                ticket_id = str(mission.get("ticket_id") or "")
                if ticket_id:
                    recent_success_tickets.add(ticket_id)

        status = str(profile.get("status") or "")
        decision: dict[str, Any] | None = None
        if status == "retire":
            recent_count = max(len(recent_success_tickets), len(recent_success_tasks))
            if recent_count >= int(limits["reactivate_min_successes"]):
                decision = _decision(
                    profile, "reactivate",
                    f"Réactivation de {agent_id} : {recent_count} réussite(s) observée(s) après la mise en retrait.",
                    f"Réussites récentes observées : preuves tickets {sorted(recent_success_tickets)}, tâches {sorted(recent_success_tasks)}.",
                    ticket_ids=recent_success_tickets, task_ids=recent_success_tasks,
                    thresholds={"reactivate_min_successes": limits["reactivate_min_successes"]},
                )
        else:
            total_outcomes = success_count + failure_count
            failure_rate = failure_count / total_outcomes if total_outcomes else 0.0
            has_failure_proof = bool(fail_tickets or fail_task_ids)
            # le généraliste historique n'est jamais retiré automatiquement : ses succès sont
            # réattribués aux rôles de métier alors que ses échecs de mission restent au niveau du ticket
            if (
                not _is_orchestrator_profile(profile)
                and failure_count >= int(limits["retire_min_failures"])
                and failure_rate >= float(limits["retire_failure_rate"])
                and has_failure_proof
            ):
                decision = _decision(
                    profile, "retire",
                    f"Mise en retrait de {agent_id} : {failure_count} échec(s) sur {total_outcomes} résultat(s) observé(s).",
                    f"Échecs répétés ({failure_count}/{total_outcomes}, taux {failure_rate:.2f} >= {limits['retire_failure_rate']}) ; "
                    f"preuves tickets {sorted(fail_tickets)}, tâches {sorted(fail_task_ids)}.",
                    ticket_ids=fail_tickets, task_ids=fail_task_ids,
                    thresholds={
                        "retire_min_failures": limits["retire_min_failures"],
                        "retire_failure_rate": limits["retire_failure_rate"],
                    },
                )
            elif not missions and not tasks:
                created = _parse_dt(profile.get("created_at")) or _parse_dt(profile.get("updated_at"))
                age_days = max(0, int((current_now - created).total_seconds() // 86400)) if created else 0
                if created and age_days >= int(limits["retire_inactivity_days"]):
                    decision = _decision(
                        profile, "retire",
                        f"Mise en retrait de {agent_id} : aucune mission enregistrée depuis {age_days} jours.",
                        f"Aucune mission ni tâche observée depuis la création ({profile.get('created_at')}) ; "
                        f"seuil {limits['retire_inactivity_days']} jours.",
                        ticket_ids=set(), task_ids=set(),
                        thresholds={"retire_inactivity_days": limits["retire_inactivity_days"]},
                        age_days=age_days,
                    )
                    decision["evidence"]["created_at"] = profile.get("created_at")
                    decision["evidence"]["missions_count"] = 0
            if decision is None:
                existing_specialties = _strings(profile.get("specialties"))
                added: list[str] = []
                spec_tickets: set[str] = set()
                spec_tasks: set[str] = set()
                for capability in sorted(success_by_capability):
                    entry = success_by_capability[capability]
                    if capability in existing_specialties:
                        continue
                    if len(entry["tasks"]) < int(limits["specialize_min_successes"]):
                        continue
                    if len(entry["tickets"]) < int(limits["specialize_min_distinct_tickets"]):
                        continue
                    added.append(capability)
                    spec_tickets |= entry["tickets"]
                    spec_tasks |= entry["tasks"]
                if added:
                    decision = _decision(
                        profile, "specialize",
                        f"Spécialisation de {agent_id} : {', '.join(added)} (réussites répétées).",
                        f"Réussites répétées sur {', '.join(added)} ; preuves tickets {sorted(spec_tickets)}, tâches {sorted(spec_tasks)}.",
                        ticket_ids=spec_tickets, task_ids=spec_tasks,
                        specialties_added=added,
                        thresholds={
                            "specialize_min_successes": limits["specialize_min_successes"],
                            "specialize_min_distinct_tickets": limits["specialize_min_distinct_tickets"],
                        },
                    )
        if decision is None:
            continue
        if apply:
            try:
                if decision["action"] == "specialize":
                    new_specialties = _strings(profile.get("specialties"))
                    for value in decision.get("specialties_added") or []:
                        if value not in new_specialties:
                            new_specialties.append(value)
                    updated = agent_profiles.specialize(
                        home, agent_id, specialties=new_specialties,
                        by="factory_rule:agent_roster", reason=decision["reason"],
                    )
                    decision["applied"] = True
                    decision["revision"] = updated.get("revision")
                    decision["revision_before"] = profile.get("revision")
                    decision["status_after"] = updated.get("status")
                elif decision["action"] == "retire":
                    new = copy.deepcopy(profile)
                    change = {
                        "kind": "retired",
                        "summary": decision["summary"],
                        "proposed_by": "factory_rule:agent_roster",
                        "decided_by": "factory_rule:agent_roster",
                        "reason": decision["reason"],
                        "evidence": decision["evidence"],
                        "thresholds": decision.get("thresholds") or {},
                        "status_before": profile.get("status"),
                        "status_after": "retire",
                    }
                    updated = agent_profiles._next_revision(home, agent_id, new, change, status="retire")
                    decision["applied"] = True
                    decision["revision"] = updated.get("revision")
                    decision["revision_before"] = profile.get("revision")
                    decision["status_after"] = updated.get("status")
                elif decision["action"] == "reactivate":
                    new = copy.deepcopy(profile)
                    restored_status = agent_profiles._rollup_status(new.get("methods") or [])
                    change = {
                        "kind": "reactivated",
                        "summary": decision["summary"],
                        "proposed_by": "factory_rule:agent_roster",
                        "decided_by": "factory_rule:agent_roster",
                        "reason": decision["reason"],
                        "evidence": decision["evidence"],
                        "thresholds": decision.get("thresholds") or {},
                        "status_before": profile.get("status"),
                        "status_after": restored_status,
                    }
                    updated = agent_profiles._next_revision(home, agent_id, new, change, status=restored_status)
                    decision["applied"] = True
                    decision["revision"] = updated.get("revision")
                    decision["revision_before"] = profile.get("revision")
                    decision["status_after"] = updated.get("status")
            except (KeyError, ValueError, OSError):
                continue
        decisions.append(decision)
    return decisions
