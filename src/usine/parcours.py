"""Parcours de démarrage : lire l'Usine réelle, puis proposer une première réalisation.

Ce module n'installe rien, ne télécharge rien et n'attribue aucune capacité par récompense.
Il rassemble ce que l'Usine sait déjà d'elle-même (matériel, registre, vérifications de
disponibilité, tickets et artefacts) pour répondre à trois questions :

* que possède réellement cette installation ;
* quelle première piste est utilisable sur cette machine ;
* quel est le prochain pas, sans refaire un travail déjà accompli.

Les préférences de parcours (piste choisie, mise en pause) sont les seules écritures, dans
``store.meta['parcours.choice.v1']``. Le résultat de la dernière analyse est conservé dans
``store.meta['parcours.inventory.v1']`` avec une signature du registre : il devient
« à revérifier » dès que les composants changent, il n'est jamais présenté comme actuel.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import capability_taxonomy as tax
from . import hardware
from .contracts import Artifact, Task, Ticket, TicketStatus

SCHEMA = "usine.parcours@1"
KEY_INVENTORY = "parcours.inventory.v1"
KEY_CHOICE = "parcours.choice.v1"
KEY_QUESTS = "parcours.quests.v1"
KEY_SUGGESTIONS = "parcours.suggestions.v1"

STATE_LABELS = {
    "disponible": "Prête",
    "a_connecter": "À connecter",
    "a_decouvrir": "À découvrir",
    "incompatible": "Hors de portée de cette machine",
    "non_verifie": "À vérifier",
}

# Chaque route est une capacité de la taxonomie existante. Le fournisseur concret vient du
# registre (y compris ses alias ``satisfied_by``), jamais d'une liste écrite ici.
DOMAINS: tuple[dict[str, Any], ...] = (
    {
        "id": "documents", "title": "Un document ou un fichier utile",
        "summary": "Transformer un texte en page HTML, créer un QR code ou extraire le texte d’un PDF.",
        "icon": "edit", "routes": ["text.markdown_to_html", "image.qrcode", "document.pdf_text"],
    },
    {
        "id": "software", "title": "Un programme ou un site",
        "summary": "Confier à l’Usine un petit programme, un script ou une page, avec sa vérification.",
        "icon": "code", "routes": ["software.code"],
    },
    {
        "id": "images", "title": "Une image",
        "summary": "Produire une première image depuis une description, puis découvrir la retouche.",
        "icon": "image", "routes": ["image.generate", "image.edit"],
    },
    {
        "id": "audio", "title": "Un son ou une voix",
        "summary": "Fabriquer un bruitage, une courte musique ou une phrase parlée.",
        "icon": "audio", "routes": ["audio.sfx", "audio.speech", "audio.music"],
    },
    {
        "id": "3d", "title": "Un objet en 3D",
        "summary": "Créer un objet simple, l’exporter et découvrir les possibilités de fabrication.",
        "icon": "cube", "routes": ["3d.generate", "3d.cad_part", "3d.export_glb"],
    },
    {
        "id": "video", "title": "Une vidéo",
        "summary": "Produire un court plan depuis une description ou une image de départ.",
        "icon": "video", "routes": ["video.generate"],
    },
)

STARTERS: dict[str, dict[str, Any]] = {
    "text.markdown_to_html": {
        "prompt": "Convertis ce Markdown en une page HTML autonome et livre le fichier :\n\n# Mon premier résultat\n\n- L’Usine transforme une idée en fichier utile.\n- Chaque étape laisse une preuve vérifiable.\n- La suite se construit à partir de ce résultat.",
        "line": "", "needs_file": False, "accept": "",
    },
    "image.qrcode": {
        "prompt": "Génère un QR code lisible qui encode l’adresse https://example.org et livre une image PNG.",
        "line": "", "needs_file": False, "accept": "",
    },
    "document.pdf_text": {
        "prompt": "Extrais fidèlement le texte du PDF joint et livre un fichier texte lisible.",
        "line": "", "needs_file": True, "accept": ".pdf",
    },
    "software.code": {
        "prompt": "Écris un petit programme Python qui affiche la table de multiplication d’un nombre choisi, ajoute un test et explique brièvement comment le lancer.",
        "line": "code", "needs_file": False, "accept": "",
    },
    "image.generate": {
        "prompt": "Crée une image simple : un atelier éclairé par une lampe chaude, style illustration sobre, sans texte.",
        "line": "image", "needs_file": False, "accept": "",
    },
    "image.edit": {
        "prompt": "Retouche l’image jointe : éclaire l’atelier et garde le sujet intact. Explique les changements effectués.",
        "line": "image-edit", "needs_file": True, "accept": "image/*",
    },
    "audio.sfx": {
        "prompt": "Crée un court effet sonore : une porte d’atelier qui s’ouvre lentement, sans musique ni voix.",
        "line": "", "needs_file": False, "accept": "",
    },
    "audio.speech": {
        "prompt": "Prononce cette phrase avec une voix posée : « Votre Usine locale commence à produire. »",
        "line": "", "needs_file": False, "accept": "",
    },
    "audio.music": {
        "prompt": "Compose une courte musique instrumentale calme, environ quinze secondes, sans voix.",
        "line": "", "needs_file": False, "accept": "",
    },
    "3d.generate": {
        "prompt": "Crée un petit objet 3D : une lampe d’atelier simple et lisible, puis exporte le modèle pour vérification.",
        "line": "model-3d", "needs_file": False, "accept": "",
    },
    "3d.cad_part": {
        "prompt": "Conçois une entretoise paramétrique simple : 40 mm de long, 20 mm de large, 5 mm d’épaisseur, avec deux trous de 4 mm. Exporte le modèle et vérifie les dimensions.",
        "line": "model-3d", "needs_file": False, "accept": "",
    },
    "3d.export_glb": {
        "prompt": "Exporte le modèle 3D joint au format GLB et vérifie que le fichier s’ouvre correctement.",
        "line": "model-3d", "needs_file": True, "accept": ".glb,.gltf,.obj,.stl",
    },
    "video.generate": {
        "prompt": "Crée une très courte vidéo : la lumière chaude d’un atelier au réveil, mouvement lent, sans texte.",
        "line": "video", "needs_file": False, "accept": "",
    },
}

_RANK = {"disponible": 0, "a_connecter": 1, "incompatible": 2, "a_decouvrir": 3, "non_verifie": 4}


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _hw_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    return dict(value.as_dict() if hasattr(value, "as_dict") else value)


def _signature(registry: Any) -> str:
    rows = []
    for cid, manifest in sorted((getattr(registry, "components", {}) or {}).items()):
        caps = ",".join(sorted(str(c.name) for c in (getattr(manifest, "capabilities", []) or [])))
        try:
            enabled = bool(registry.is_enabled(cid))
        except Exception:
            enabled = bool(getattr(manifest, "enabled", True))
        rows.append(f"{cid}@{getattr(manifest, 'version', '0')}:{int(enabled)}:{caps}")
    return hashlib.sha256("|".join(rows).encode("utf-8")).hexdigest()[:24]


def _provider_ids(registry: Any, capability: str) -> list[str]:
    spec = tax.get(capability) or {}
    names = {capability, *[str(x) for x in spec.get("satisfied_by") or []]}
    out = []
    for cid, manifest in sorted((getattr(registry, "components", {}) or {}).items()):
        if any(c.name in names for c in (getattr(manifest, "capabilities", []) or [])):
            out.append(cid)
    return out


def _scan_targets(registry: Any) -> list[str]:
    targets: set[str] = set()
    capabilities = ["plan.request"]
    for domain in DOMAINS:
        capabilities.extend(domain["routes"])
    for capability in capabilities:
        targets.update(_provider_ids(registry, capability))
    return sorted(targets)


def _hardware_fit(manifest: Any, hw: dict[str, Any]) -> tuple[bool, str]:
    requirements = getattr(manifest, "requirements", None)
    need = int(getattr(requirements, "gpu_vram_mb", 0) or 0)
    total = int(hw.get("gpu_vram_total_mb") or 0)
    if need and need > total:
        if total:
            return False, f"demande {need} Mo de mémoire graphique ; cette machine en dispose de {total} Mo."
        return False, f"demande {need} Mo de mémoire graphique ; aucune carte compatible n’a été détectée."
    return True, ""


def _hardware_text(hw: dict[str, Any]) -> str:
    bits = []
    if hw.get("cpu_count"):
        bits.append(f"{hw['cpu_count']} cœurs")
    if hw.get("ram_mb"):
        bits.append(f"{round(hw['ram_mb'] / 1024, 1)} Go de RAM")
    if hw.get("gpu_name"):
        vram = f" ({round(hw.get('gpu_vram_total_mb', 0) / 1024, 1)} Go)" if hw.get("gpu_vram_total_mb") else ""
        bits.append(f"{hw['gpu_name']}{vram}")
    elif hw:
        bits.append("pas de carte graphique NVIDIA détectée")
    if hw.get("disk_free_mb"):
        bits.append(f"{round(hw['disk_free_mb'] / 1024)} Go libres sur le disque")
    return " · ".join(bits) or "Matériel non renseigné."


def _route(
    registry: Any, capability: str, hw: dict[str, Any], inventory: dict[str, Any] | None,
) -> dict[str, Any]:
    providers = _provider_ids(registry, capability)
    spec = tax.get(capability) or {}
    row = {
        "capability": capability, "title": str(spec.get("title") or capability),
        "state": "non_verifie", "provider": "", "providers": providers, "reason": "Vérification en attente.",
        "reliable": [], "incompatible": [], "checked": bool(inventory),
    }
    if inventory is None:
        return row
    rows = inventory.get("components") or {}
    checked: list[str] = []
    reliable: list[str] = []
    incompatible: list[tuple[str, str]] = []
    disabled: list[str] = []
    details: list[str] = []
    for cid in providers:
        manifest = getattr(registry, "components", {}).get(cid)
        if manifest is None:
            continue
        try:
            enabled = bool(registry.is_enabled(cid))
        except Exception:
            enabled = bool(getattr(manifest, "enabled", True))
        if not enabled:
            disabled.append(cid)
            details.append("fournisseur désactivé")
            continue
        fits, why = _hardware_fit(manifest, hw)
        if not fits:
            incompatible.append((cid, why))
            continue
        info = rows.get(cid)
        if not isinstance(info, dict) or not info.get("checked"):
            details.append("non vérifié")
            continue
        checked.append(cid)
        if info.get("ok"):
            reliable.append(cid)
        else:
            detail = str(info.get("detail") or "vérification négative").strip()
            details.append(detail[:260])
    row["reliable"] = reliable
    row["incompatible"] = [cid for cid, _ in incompatible]
    row["checked"] = bool(checked or incompatible or disabled)
    if reliable:
        row["state"] = "disponible"
        row["provider"] = reliable[0]
        info = rows.get(reliable[0]) or {}
        row["reason"] = str(info.get("detail") or "un fournisseur répond aux vérifications de l’Usine.")
    elif incompatible and not checked and not details:
        row["state"] = "incompatible"
        row["reason"] = incompatible[0][1]
    elif providers:
        row["state"] = "a_connecter"
        row["reason"] = details[0] if details else "aucun fournisseur utilisable pour l’instant."
    else:
        row["state"] = "a_decouvrir"
        row["reason"] = "aucun outil enregistré pour cette capacité."
    return row


def _domain_view(domain: dict[str, Any], registry: Any, hw: dict[str, Any], inventory: dict[str, Any] | None) -> dict[str, Any]:
    routes = [_route(registry, capability, hw, inventory) for capability in domain["routes"]]
    if inventory is None:
        chosen = routes[0]
        state = "non_verifie"
        reason = "Lancez l’analyse pour vérifier cette piste sur votre machine."
    else:
        chosen = sorted(routes, key=lambda r: (_RANK.get(r["state"], 9), domain["routes"].index(r["capability"])))[0]
        state = chosen["state"]
        reason = chosen["reason"]
    starter = None
    if state == "disponible":
        base = STARTERS.get(chosen["capability"])
        if base:
            starter = {**base, "capability": chosen["capability"], "needs_file": bool(base.get("needs_file"))}
    return {
        "id": domain["id"], "title": domain["title"], "summary": domain["summary"], "icon": domain["icon"],
        "state": state, "state_label": STATE_LABELS[state], "reason": reason, "explanation": reason,
        "capability": chosen["capability"], "capability_title": chosen["title"], "provider": chosen["provider"],
        "providers": chosen["providers"], "starter": starter, "routes": routes,
    }


def _capability_domain_map() -> dict[str, list[str]]:
    """Associer les noms réellement portés par les tâches aux six pistes du parcours."""
    mapping: dict[str, list[str]] = {}
    for domain in DOMAINS:
        for capability in domain["routes"]:
            spec = tax.get(capability) or {}
            for name in {capability, *[str(x) for x in spec.get("satisfied_by") or []]}:
                holders = mapping.setdefault(name, [])
                if domain["id"] not in holders:
                    holders.append(domain["id"])
    return mapping


_CAPABILITY_DOMAINS = _capability_domain_map()


def _domains_of(capabilities: list[str]) -> list[str]:
    out: list[str] = []
    for capability in capabilities:
        for domain_id in _CAPABILITY_DOMAINS.get(str(capability), []):
            if domain_id not in out:
                out.append(domain_id)
    return sorted(out)


def _result_facts(store: Any) -> list[dict[str, Any]]:
    """Tous les résultats réels : un ticket terminé, son artefact et les domaines des tâches réussies.

    C'est la seule preuve utilisée par les chapitres et les missions secondaires. Un ticket actif,
    un artefact d'entrée ou une simple étape de parcours n'entre jamais dans cette liste.
    """
    try:
        tickets = {ticket.id: ticket for ticket in store.find(Ticket)}
        tasks = store.find(Task)
        artifacts = store.find(Artifact)
    except Exception:
        return []
    caps_by_ticket: dict[str, set[str]] = {}
    for task in tasks:
        if str(getattr(task, "status", "")) != "succeeded":
            continue
        caps_by_ticket.setdefault(task.ticket_id, set()).add(str(task.capability))
    latest: dict[str, Artifact] = {}
    for artifact in artifacts:
        ticket = tickets.get(artifact.ticket_id or "")
        if ticket is None or ticket.status != TicketStatus.DONE:
            continue
        if str(artifact.name or "").startswith("inputs/"):
            continue
        previous = latest.get(ticket.id)
        mine = getattr(artifact, "created_at", None) or datetime.min.replace(tzinfo=UTC)
        theirs = getattr(previous, "created_at", None) or datetime.min.replace(tzinfo=UTC) if previous else datetime.min.replace(tzinfo=UTC)
        if previous is None or mine >= theirs:
            latest[ticket.id] = artifact
    facts: list[dict[str, Any]] = []
    for ticket_id, artifact in latest.items():
        ticket = tickets[ticket_id]
        caps = sorted(caps_by_ticket.get(ticket_id, set()))
        facts.append({
            "ticket_id": ticket_id, "title": ticket.title, "artifact_name": artifact.name,
            "artifact_kind": artifact.kind, "artifact_id": artifact.id,
            "created_at": _iso(artifact.created_at), "href": f"#/tickets/{ticket_id}",
            "capabilities": caps, "domains": _domains_of(caps),
        })
    facts.sort(key=lambda item: (item["created_at"] or "", item["ticket_id"]), reverse=True)
    return facts


def _step(step_id: str, title: str, state: str, detail: str = "", **extra: Any) -> dict[str, Any]:
    return {"id": step_id, "title": title, "state": state, "detail": detail, **extra}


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


def _link_primary(label: str, href: str) -> dict[str, Any]:
    return {"label": label, "kind": "link", "href": href}


def _prefill_primary(label: str, domain: dict[str, Any] | None) -> dict[str, Any] | None:
    starter = domain.get("starter") if domain else None
    if domain and domain.get("state") == "disponible" and starter and starter.get("prompt"):
        return {
            "label": label, "kind": "prefill",
            "domain_id": str(domain["id"]), "prompt": str(starter["prompt"]),
        }
    return None


def _domain_blocked(domain: dict[str, Any] | None) -> dict[str, Any] | None:
    if not domain or domain.get("state") == "disponible":
        return None
    title = str(domain.get("title") or domain.get("id") or "cette piste")
    reason = str(domain.get("reason") or "aucun fournisseur utilisable pour l’instant.")
    if domain.get("state") == "non_verifie":
        return {
            "reason": f"« {title} » n’a pas encore été vérifiée : {reason}",
            "unblock": "Lancer l’analyse de l’environnement dans le parcours.",
            "href": "#/parcours",
        }
    return {
        "reason": f"« {title} » n’est pas prête : {reason}",
        "unblock": "Vérifier ou connecter un fournisseur pour cette piste dans Compétences.",
        "href": "#/components",
    }


def _chapters(
    hw: dict[str, Any], registry: Any, inventory: dict[str, Any] | None, choice: dict[str, Any],
    chosen: dict[str, Any] | None, brain: dict[str, Any], result: dict[str, Any] | None,
    results: list[dict[str, Any]] | None = None,
    domains: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    scanned = inventory is not None
    n_components = len(getattr(registry, "components", {}) or {})
    ready_domains = choice.get("_ready_domains", 0)
    all_domains = list(domains or ([] if chosen is None else [chosen]))

    def pick_ready(preferred: str | None = None, exclude: set[str] | None = None) -> dict[str, Any] | None:
        skip = exclude or set()
        if preferred:
            first = next((item for item in all_domains if item["id"] == preferred), None)
            if first and first["id"] not in skip and first.get("state") == "disponible" and first.get("starter"):
                return first
        for item in all_domains:
            if item["id"] in skip:
                continue
            if item.get("state") == "disponible" and item.get("starter"):
                return item
        return None

    def scan_block() -> dict[str, Any]:
        return {
            "reason": str(brain.get("reason") or "L’environnement n’a pas encore été analysé."),
            "unblock": "Lancer l’analyse de l’environnement.",
            "href": "#/parcours",
        }

    def brain_block() -> dict[str, Any]:
        return {
            "reason": str(brain.get("reason") or "Aucun fournisseur de planification vérifié."),
            "unblock": "Ouvrir les modèles et choisir un fournisseur de planification local.",
            "href": str(brain.get("href") or "#/models"),
        }

    def missing_domain_block(skip: set[str] | None = None) -> dict[str, Any] | None:
        ignored = skip or set()
        issue = next(
            (item for item in all_domains if item["id"] not in ignored and _domain_blocked(item)),
            None,
        )
        if issue is not None:
            return _domain_blocked(issue)
        return {
            "reason": "Aucune piste prête n’est disponible dans l’inventaire actuel.",
            "unblock": "Analyser l’environnement ou connecter un fournisseur.",
            "href": "#/parcours",
        }
    step_scan = _step(
        "scan", "Vérifier les capacités clés",
        "fait" if scanned else "a_faire",
        f"{ready_domains} piste(s) prête(s) sur les vérifications du registre." if scanned
        else "Aucun téléchargement : l’Usine interroge seulement les fournisseurs déjà déclarés.",
    )
    step_choice = _step(
        "choice", "Choisir une première piste",
        "fait" if chosen else "a_faire",
        f"Piste choisie : {chosen['title']}." if chosen else "Choisissez ce qui vous donnerait envie de commencer, ou mettez le parcours de côté.",
    )
    step_hw = _step("hardware", "Repérer le matériel", "fait", _hardware_text(hw), href="#/ressources")
    step_registry = _step(
        "registry", "Recenser les outils déclarés",
        "fait" if n_components else "a_faire",
        f"{n_components} composant(s) enregistré(s) dans cette Usine.",
    )
    ch1_done = scanned and chosen is not None
    chapter1 = {
        "id": "decouvrir", "number": 1, "title": "Bienvenue dans votre Usine",
        "objective": "Savoir ce que cette installation possède réellement, sans rien installer ni refaire.",
        "status": "termine" if ch1_done else "en_cours",
        "reward": "Votre Usine devient lisible : vous savez ce qui est prêt, ce qui manque et ce qui est hors de portée.",
        "steps": [step_hw, step_registry, step_scan, step_choice],
    }
    step_brain = _step(
        "planner", "Disposer d’un planificateur local",
        "fait" if brain.get("ready") else ("a_venir" if not scanned else "a_faire"),
        brain.get("reason") or "Aucun fournisseur de planification vérifié.",
        href="" if brain.get("ready") else brain.get("href", "#/models"),
    )
    step_model = _step(
        "model", "Comprendre le modèle qui fait le lien",
        "fait" if brain.get("ready") else "a_venir",
        "Le planificateur choisit les étapes ; il ne produit pas l’image ou le fichier à votre place. Les deux rôles restent distincts."
        if brain.get("ready") else "Un modèle de langage local aide à transformer votre demande en étapes. Il n’est pas nécessaire pour toutes les briques, mais il rend les missions libres exécutables.",
    )
    chapter2 = {
        "id": "cerveau", "number": 2, "title": "Donner un cerveau à votre Usine",
        "objective": "Disposer d’un fournisseur de planification réellement disponible.",
        "status": "termine" if brain.get("ready") else ("en_cours" if scanned else "a_venir"),
        "reward": "Un modèle local peut transformer une demande en plan ; aucune capacité de production n’est déclarée maîtrisée pour autant.",
        "steps": [step_brain, step_model],
    }
    if result is not None:
        domain_step = _step("domain_ready", "La piste choisie a produit", "fait", f"Premier résultat : {result['title']}.", href=result["href"])
        launch_step = _step("launch", "Lancer une mission de départ", "fait", "Un résultat vérifié existe déjà : inutile de refaire ce travail.", href=result["href"])
        result_step = _step("first_result", "Premier résultat vérifié", "fait", "Un ticket terminé et un artefact réel le prouvent.", href=result["href"])
    else:
        domain_state = "fait" if chosen and chosen["state"] == "disponible" and brain.get("ready") else (
            "bloque" if chosen and scanned else "a_venir"
        )
        detail = (
            f"« {chosen['title']} » est prête : {chosen['reason']}" if chosen and chosen["state"] == "disponible"
            else (f"« {chosen['title']} » n’est pas encore prête : {chosen['reason']}" if chosen
                  else "Choisissez d’abord une piste dans le chapitre 1.")
        )
        domain_step = _step("domain_ready", "La piste choisie est prête", domain_state, detail,
                            href=("#/components" if chosen and chosen["state"] in ("a_connecter", "a_decouvrir") else ""))
        can_start = bool(domain_state == "fait" and chosen and chosen.get("starter"))
        launch_step = _step(
            "launch", "Préparer la mission de départ", "a_faire" if can_start else "a_venir",
            "Le point de départ est prêt à être relu dans le compositeur ; rien n’est envoyé sans votre clic." if can_start
            else "La piste et le cerveau doivent être prêts avant de lancer une mission.",
        )
        result_step = _step(
            "first_result", "Premier résultat vérifié", "a_faire" if can_start else "a_venir",
            "Le résultat sera reconnu quand un ticket terminé aura produit un artefact réel : aucune case à cocher ne suffira.",
        )
    chapter3 = {
        "id": "premiere-realisation", "number": 3, "title": "Votre première réalisation",
        "objective": "Transformer une capacité vérifiée en résultat concret, puis laisser ce résultat ouvrir la suite.",
        "status": "termine" if result is not None else ("en_cours" if scanned else "a_venir"),
        "reward": "Un résultat réel, relié à son ticket et à son artefact ; la suite du parcours part de cette preuve.",
        "steps": [domain_step, launch_step, result_step],
    }
    facts = list(results or ([] if result is None else [result]))
    counts: dict[str, int] = {}
    for fact in facts:
        for domain_id in fact.get("domains") or []:
            counts[domain_id] = counts.get(domain_id, 0) + 1
    domains_with_results = [domain_id for domain_id, count in counts.items() if count]
    max_domain_results = max(counts.values(), default=0)
    multi = next((fact for fact in facts if len(fact.get("domains") or []) >= 2), None)
    repeated = next((domain for domain in DOMAINS if counts.get(domain["id"], 0) >= 2), None)
    chapter4 = {
        "id": "approfondir", "number": 4, "title": "Approfondir une piste",
        "objective": "Produire un deuxième résultat dans la même famille et apprendre de la différence.",
        "status": "termine" if max_domain_results >= 2 else ("en_cours" if result is not None else "a_venir"),
        "optional": False,
        "reward": "Une piste ne se limite plus à une première réussite : vous savez qu’elle peut être répétée.",
        "steps": [
            _step(
                "second_result", "Deux résultats vérifiés dans une même piste",
                "fait" if max_domain_results >= 2 else ("a_faire" if result is not None else "a_venir"),
                f"« {repeated['title']} » compte déjà {counts.get(repeated['id'], 0)} résultat(s)." if repeated
                else "Produisez un deuxième résultat dans la piste de votre choix, idéalement avec une variation.",
                href=result["href"] if result is not None else "",
            ),
        ],
    }
    chapter5 = {
        "id": "explorer", "number": 5, "title": "Explorer une autre dimension",
        "objective": "Découvrir une deuxième famille de production, sans abandonner votre piste principale.",
        "status": "termine" if len(domains_with_results) >= 2 else ("en_cours" if result is not None else "a_venir"),
        "optional": True,
        "reward": "Une deuxième voie s’ouvre ; vous savez désormais obtenir des résultats de natures différentes.",
        "steps": [
            _step(
                "second_domain", "Un résultat dans une deuxième piste",
                "fait" if len(domains_with_results) >= 2 else ("a_faire" if result is not None else "a_venir"),
                "Pistes déjà explorées : " + ", ".join(domain["title"] for domain in DOMAINS if domain["id"] in domains_with_results) + "."
                if domains_with_results else "Choisissez une autre piste qui vous intéresse et réalisez une première production.",
            ),
        ],
    }
    chapter6 = {
        "id": "orchestrer", "number": 6, "title": "Faire travailler plusieurs capacités",
        "objective": "Réussir une mission qui mobilise au moins deux familles de production.",
        "status": "termine" if multi is not None else ("en_cours" if result is not None else "a_venir"),
        "optional": True,
        "reward": "Votre Usine ne fait plus seulement des tâches isolées : elle commence à orchestrer une chaîne.",
        "steps": [
            _step(
                "multi_domain", "Une mission, plusieurs domaines",
                "fait" if multi is not None else ("a_faire" if result is not None else "a_venir"),
                f"« {multi['title']} » a mobilisé : {', '.join(multi.get('domains') or [])}." if multi
                else "Demandez une mission qui combine par exemple une image et du code, ou du son et une vidéo.",
                href=multi["href"] if multi else "",
            ),
        ],
    }

    chapter1["howto"] = _howto(
        [
            "Vérifier l’environnement de cette machine, sans rien installer.",
            "Lire l’état réel des six pistes.",
            "Choisir une première piste dans la liste de cette étape.",
        ],
        {"label": "Choisir une piste" if not chosen else "Changer de piste", "kind": "choose"},
        "Une piste est réellement choisie dans le parcours ; le chapitre se termine à ce choix, sans simulation.",
        None if chosen else (0 if not scanned else 2),
        None,
    )
    if brain.get("ready"):
        chapter2["howto"] = _howto(
            [
                "Vérifier les fournisseurs déjà déclarés.",
                "Lire le fournisseur de planification local retenu.",
            ],
            _link_primary("Voir les modèles", "#/models"),
            "Un fournisseur de planification local répond à la vérification ; aucune capacité de production n’est déclarée maîtrisée pour autant.",
            None,
            None,
        )
    else:
        chapter2["howto"] = _howto(
            [
                "Lancer l’analyse de l’environnement.",
                "Ouvrir la page Modèles et choisir un fournisseur local.",
                "Relancer l’analyse pour vérifier le planificateur.",
            ],
            _link_primary("Ouvrir les modèles", str(brain.get("href") or "#/models")),
            "Un fournisseur de planification local répond à la vérification ; aucune capacité de production n’est déclarée maîtrisée pour autant.",
            0 if not scanned else 1,
            scan_block() if not scanned else brain_block(),
        )
    if result is not None:
        chapter3["howto"] = _howto(
            [
                "Choisir une piste prête dans le chapitre 1.",
                "Préparer la demande de départ dans le compositeur de l’Accueil.",
                "Relire la demande pré-remplie puis la lancer.",
                "Attendre un ticket terminé avec un artefact réel.",
            ],
            {"label": "Ouvrir le résultat", "kind": "open", "href": str(result["href"])},
            "Un ticket terminé avec au moins un artefact réel produit par la piste choisie ; aucune case à cocher ne suffit.",
            None,
            None,
        )
    else:
        if not scanned:
            blocked3 = scan_block()
        elif chosen is None:
            blocked3 = {
                "reason": "Aucune piste n’est encore choisie dans le parcours.",
                "unblock": "Choisir une première piste dans le chapitre 1.",
                "href": "#/parcours",
            }
        elif chosen.get("state") != "disponible":
            blocked3 = _domain_blocked(chosen)
        elif not brain.get("ready"):
            blocked3 = brain_block()
        else:
            blocked3 = None
        if chosen is None:
            primary3 = {"label": "Choisir une première piste", "kind": "choose"}
        elif chosen.get("state") != "disponible":
            primary3 = _link_primary("Voir les compétences", "#/components")
        elif not brain.get("ready"):
            primary3 = _link_primary("Ouvrir les modèles", str(brain.get("href") or "#/models"))
        else:
            primary3 = _prefill_primary("Préparer la demande", chosen) or _link_primary("Voir les compétences", "#/components")
        chapter3["howto"] = _howto(
            [
                "Choisir une piste prête dans le chapitre 1.",
                "Préparer la demande de départ dans le compositeur de l’Accueil.",
                "Relire la demande pré-remplie puis la lancer.",
                "Attendre un ticket terminé avec un artefact réel.",
            ],
            primary3,
            "Un ticket terminé avec au moins un artefact réel produit par la piste choisie ; aucune case à cocher ne suffit.",
            0 if chosen is None else 1,
            blocked3,
        )
    if max_domain_results >= 2:
        chapter4["howto"] = _howto(
            [
                "Avoir déjà un premier résultat vérifié (chapitre 3).",
                "Préparer une nouvelle demande dans une même piste, avec une variation.",
                "Relire la demande pré-remplie puis la lancer.",
                "Compter deux tickets terminés avec un artefact réel dans cette piste.",
            ],
            _link_primary("Voir les résultats", "#/resultats"),
            "Deux tickets terminés avec un artefact réel dans une même piste.",
            None,
            None,
        )
    else:
        target4 = pick_ready(chosen["id"] if chosen else None)
        if not scanned:
            blocked4 = scan_block()
        elif not brain.get("ready"):
            blocked4 = brain_block()
        elif target4 is None:
            blocked4 = _domain_blocked(chosen) if chosen and chosen.get("state") != "disponible" else missing_domain_block()
        else:
            blocked4 = None
        if target4 is not None:
            primary4 = _prefill_primary("Préparer une deuxième demande", target4) or _link_primary("Voir les compétences", "#/components")
        elif chosen and chosen.get("state") != "disponible":
            primary4 = _link_primary("Voir les compétences", "#/components")
        elif not scanned:
            primary4 = _link_primary("Analyser mon environnement", "#/parcours")
        elif not brain.get("ready"):
            primary4 = _link_primary("Ouvrir les modèles", str(brain.get("href") or "#/models"))
        else:
            primary4 = _link_primary("Voir les compétences", "#/components")
        chapter4["howto"] = _howto(
            [
                "Avoir déjà un premier résultat vérifié (chapitre 3).",
                "Préparer une nouvelle demande dans une même piste, avec une variation.",
                "Relire la demande pré-remplie puis la lancer.",
                "Compter deux tickets terminés avec un artefact réel dans cette piste.",
            ],
            primary4,
            "Deux tickets terminés avec un artefact réel dans une même piste.",
            0 if result is None else 1,
            blocked4,
        )
    tried_domains = set(domains_with_results)
    if len(domains_with_results) >= 2:
        chapter5["howto"] = _howto(
            [
                "Repérer une piste prête qui n’a encore produit aucun résultat.",
                "Préparer une demande dans cette autre piste depuis le compositeur de l’Accueil.",
                "Relire la demande pré-remplie puis la lancer.",
                "Obtenir un ticket terminé avec un artefact réel dans cette deuxième piste.",
            ],
            _link_primary("Voir les résultats", "#/resultats"),
            "Un ticket terminé avec un artefact réel dans une piste différente de celles déjà utilisées.",
            None,
            None,
        )
    else:
        target5 = pick_ready(exclude=tried_domains)
        if not scanned:
            blocked5 = scan_block()
        elif not brain.get("ready"):
            blocked5 = brain_block()
        elif target5 is None:
            blocked5 = missing_domain_block(tried_domains)
        else:
            blocked5 = None
        if target5 is not None:
            primary5 = _prefill_primary("Préparer une demande dans une autre piste", target5) or _link_primary("Voir les compétences", "#/components")
        elif scanned and not brain.get("ready"):
            primary5 = _link_primary("Ouvrir les modèles", str(brain.get("href") or "#/models"))
        else:
            primary5 = _link_primary("Voir les compétences", "#/components")
        chapter5["howto"] = _howto(
            [
                "Repérer une piste prête qui n’a encore produit aucun résultat.",
                "Préparer une demande dans cette autre piste depuis le compositeur de l’Accueil.",
                "Relire la demande pré-remplie puis la lancer.",
                "Obtenir un ticket terminé avec un artefact réel dans cette deuxième piste.",
            ],
            primary5,
            "Un ticket terminé avec un artefact réel dans une piste différente de celles déjà utilisées.",
            1 if result is not None else 0,
            blocked5,
        )
    if multi is not None:
        chapter6["howto"] = _howto(
            [
                "Choisir deux familles de production prêtes sur cette machine.",
                "Préparer une demande qui mobilise les deux dans le compositeur de l’Accueil.",
                "Relire la demande pré-remplie puis la lancer.",
                "Obtenir un ticket terminé dont les tâches réussies couvrent au moins deux familles.",
            ],
            {"label": "Ouvrir la mission", "kind": "open", "href": str(multi["href"])},
            "Un ticket terminé avec un artefact réel dont les tâches réussies mobilisent au moins deux familles de production.",
            None,
            None,
        )
    else:
        target6 = pick_ready(chosen["id"] if chosen else None)
        ready_count = sum(1 for item in all_domains if item.get("state") == "disponible")
        if not scanned:
            blocked6 = scan_block()
        elif not brain.get("ready"):
            blocked6 = brain_block()
        elif ready_count < 2:
            blocked6 = missing_domain_block()
        else:
            blocked6 = None
        if target6 is not None:
            primary6 = _prefill_primary("Préparer une demande combinée", target6) or _link_primary("Voir les compétences", "#/components")
        elif scanned and not brain.get("ready"):
            primary6 = _link_primary("Ouvrir les modèles", str(brain.get("href") or "#/models"))
        else:
            primary6 = _link_primary("Voir les compétences", "#/components")
        chapter6["howto"] = _howto(
            [
                "Choisir deux familles de production prêtes sur cette machine.",
                "Préparer une demande qui mobilise les deux dans le compositeur de l’Accueil.",
                "Relire la demande pré-remplie puis la lancer.",
                "Obtenir un ticket terminé dont les tâches réussies couvrent au moins deux familles.",
            ],
            primary6,
            "Un ticket terminé avec un artefact réel dont les tâches réussies mobilisent au moins deux familles de production.",
            1 if ready_count >= 2 else 0,
            blocked6,
        )
    return [chapter1, chapter2, chapter3, chapter4, chapter5, chapter6]


def _stage_state(domains: list[dict[str, Any]], brain: dict[str, Any]) -> dict[str, Any]:
    """Stade de l'Usine : uniquement des capacités et outils réellement opérationnels.

    Les résultats personnels, les chapitres et les clics de l'utilisateur ne participent pas à
    cette progression. Les états « disponible » viennent de l'inventaire signé, le planificateur
    de sa vérification séparée. Une vérification périmée ne compte donc pas comme opérationnelle.
    """
    ready = [item for item in domains if item["state"] == "disponible"]
    n = len(ready)
    brain_ready = bool(brain.get("ready"))
    stages = [
        {"number": 1, "id": "eveil", "label": "Atelier en éveil", "met": True, "value": 0, "target": 1,
         "motto": "Aucune capacité n’est encore déclarée opérationnelle sur cette machine."},
        {"number": 2, "id": "outille", "label": "Atelier outillé", "met": n >= 1, "value": min(n, 1), "target": 1,
         "motto": "Une première famille d’outils répond réellement aux vérifications."},
        {"number": 3, "id": "deux_voies", "label": "Atelier à deux voies", "met": n >= 2, "value": min(n, 2), "target": 2,
         "motto": "Deux familles opérationnelles : l’Atelier ne dépend plus d’une seule méthode."},
        {"number": 4, "id": "polyvalent", "label": "Atelier polyvalent", "met": n >= 3, "value": min(n, 3), "target": 3,
         "motto": "Trois familles opérationnelles sont prêtes à être mobilisées."},
        {"number": 5, "id": "robuste", "label": "Atelier robuste", "met": n >= 4, "value": min(n, 4), "target": 4,
         "motto": "Quatre familles opérationnelles : l’Atelier sait varier ses moyens."},
        {"number": 6, "id": "complet", "label": "Atelier complet", "met": n >= 5, "value": min(n, 5), "target": 5,
         "motto": "Cinq des six familles sont réellement opérationnelles."},
        {"number": 7, "id": "maitre", "label": "Atelier maître",
         "met": n >= 6 and brain_ready, "value": min(n, 6) + int(brain_ready), "target": 7,
         "motto": "Les six familles et le planificateur sont réellement opérationnels."},
    ]
    current = max((stage for stage in stages if stage["met"]), key=lambda stage: stage["number"])
    upcoming = next((stage for stage in stages if stage["number"] > current["number"]), None)
    next_view = None
    progress = 100
    if upcoming is not None:
        progress = int(round(100 * min(1.0, upcoming["value"] / max(1, upcoming["target"]))))
        next_view = {
            "number": upcoming["number"], "label": upcoming["label"], "motto": upcoming["motto"],
            "value": upcoming["value"], "target": upcoming["target"], "progress_percent": progress,
        }
    return {
        "number": current["number"], "id": current["id"], "label": current["label"], "motto": current["motto"],
        "total": len(stages),
        "progress_percent": progress, "next": next_view,
        "ready_domains": n, "total_domains": len(domains), "brain_ready": brain_ready,
        "basis": [{"number": stage["number"], "label": stage["label"], "met": stage["met"]} for stage in stages],
        "note": "Le stade de l’Usine ne dépend que des capacités et outils réellement opérationnels (inventaire signé et vérification du planificateur). Les chapitres, les missions et les clics de l’utilisateur n’y participent pas.",
        "chosen": None,
    }


def _achievements(
    scanned: bool, brain: dict[str, Any], chosen: dict[str, Any] | None,
    results: list[dict[str, Any]], counts: dict[str, int],
) -> list[dict[str, Any]]:
    multi = any(len(fact.get("domains") or []) >= 2 for fact in results)
    rows = [
        ("piste", "Piste choisie", "Vous avez choisi une première direction, sans perdre la liberté d’en changer.", "target",
         bool(chosen)),
        ("scan", "Cartographe d’atelier", "Vous avez vérifié ce que cette machine peut réellement faire.", "flask", scanned),
        ("cerveau", "Cerveau branché", "Un fournisseur de planification local est disponible.", "models", bool(brain.get("ready"))),
        ("etincelle", "Première étincelle", "Un ticket terminé et un artefact réel attestent votre premier résultat.", "spark", bool(results)),
        ("deux", "Deuxième souffle", "Deux résultats vérifiés dans une même piste.", "image", max(counts.values(), default=0) >= 2),
        ("polyvalent", "Touche-à-tout", "Des résultats dans au moins deux familles de production.", "gallery", len(counts) >= 2),
        ("orchestre", "Chef d’orchestre", "Une mission vérifiée a mobilisé plusieurs domaines.", "target", multi),
    ]
    return [
        {"id": ident, "title": title, "description": description, "icon": icon, "unlocked": bool(unlocked)}
        for ident, title, description, icon, unlocked in rows
    ]


def _brain(registry: Any, hw: dict[str, Any], inventory: dict[str, Any] | None) -> dict[str, Any]:
    route = _route(registry, "plan.request", hw, inventory)
    ready = route["state"] == "disponible"
    label = "planificateur local"
    reason = route["reason"]
    if route["state"] == "non_verifie":
        reason = "Lancez l’analyse pour savoir si un planificateur est déjà disponible."
    elif route["state"] == "a_decouvrir":
        reason = "Aucun fournisseur de planification n’est enregistré ; la page Modèles permet de choisir un modèle local."
    elif route["state"] == "incompatible":
        reason = route["reason"]
    return {
        "ready": ready, "state": route["state"], "label": label, "reason": reason,
        "provider": route["provider"], "capability": "plan.request",
        "href": "" if ready else "#/models",
        "note": "Planifier n’est pas produire : un modèle de langage local prépare les étapes, les fournisseurs de production restent vérifiés séparément.",
    }


def evaluate(
    registry: Any, hw: dict[str, Any], inventory: dict[str, Any] | None,
    choice: dict[str, Any] | None = None, result: dict[str, Any] | None = None,
    results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Construire l'état lisible à partir de faits déjà collectés (fonction pure)."""
    choice = dict(choice or {})
    facts = list(results) if results is not None else ([result] if result is not None else [])
    if result is None and facts:
        result = facts[0]
    order = {domain["id"]: index for index, domain in enumerate(DOMAINS)}
    domains = [_domain_view(domain, registry, hw, inventory) for domain in DOMAINS]
    domains.sort(key=lambda item: (_RANK.get(item["state"], 9), order[item["id"]]))
    chosen = next((item for item in domains if item["id"] == choice.get("domain_id")), None)
    for item in domains:
        item["chosen"] = bool(chosen and item["id"] == chosen["id"])
    brain = _brain(registry, hw, inventory)
    ready_count = sum(1 for item in domains if item["state"] == "disponible")
    counts: dict[str, int] = {}
    for fact in facts:
        for domain_id in fact.get("domains") or []:
            counts[domain_id] = counts.get(domain_id, 0) + 1
    choice_for_chapters = {**choice, "_ready_domains": ready_count}
    chapters = _chapters(hw, registry, inventory, choice_for_chapters, chosen, brain, result, facts, domains)
    scan_required = inventory is None
    if scan_required:
        next_action = {"kind": "scan", "label": "Analyser mon environnement"}
    elif result is not None:
        next_action = {"kind": "done", "label": "Première réalisation acquise", "href": result["href"]}
    elif not brain["ready"]:
        next_action = {"kind": "setup_brain", "label": "Préparer un modèle local", "href": "#/models", "reason": brain["reason"]}
    elif chosen is None:
        next_action = {"kind": "choose", "label": "Choisir une première piste"}
    elif chosen["state"] != "disponible":
        next_action = {
            "kind": "setup_capability", "label": f"Rendre « {chosen['title']} » prête",
            "href": "#/components", "reason": chosen["reason"], "domain_id": chosen["id"],
        }
    else:
        next_action = {
            "kind": "start", "label": "Préparer ma première mission", "domain_id": chosen["id"],
            "reason": chosen["reason"],
        }
    usine_stage = _stage_state(domains, brain)
    chapters_done = sum(1 for chapter in chapters if chapter["status"] == "termine")
    achievements = _achievements(not scan_required, brain, chosen, facts, counts)
    return {
        "schema": SCHEMA,
        "hardware": hw, "hardware_text": _hardware_text(hw),
        "domains": domains, "brain": brain, "chapters": chapters,
        "results": facts, "result_count": len(facts),
        "domain_results": counts, "domains_with_results": sorted(counts),
        "achievements": achievements,
        "stage": usine_stage,
        "progress": {
            "user": {
                "chapters_done": chapters_done,
                "chapters_total": len(chapters),
                "percent": int(round(100 * chapters_done / max(1, len(chapters)))),
                "next_chapter": next((chapter["title"] for chapter in chapters if chapter["status"] != "termine"), None),
                "achievements_unlocked": sum(1 for item in achievements if item["unlocked"]),
            },
            "usine": {
                "stage_number": usine_stage["number"], "stage_label": usine_stage["label"],
                "ready_domains": ready_count, "total_domains": len(domains),
                "brain_ready": bool(brain.get("ready")),
                "operational_tools": sum(1 for row in ((inventory or {}).get("components") or {}).values() if row.get("ok")),
                "basis": "inventaire signé des fournisseurs et vérification du planificateur",
            },
            "agents": {"source": "/api/equipe", "basis": "missions, preuves et validations des agents"},
        },
        "story": {
            "chapters_total": len(chapters),
            "chapters_done": chapters_done,
            "chapters_optional": [chapter["id"] for chapter in chapters if chapter.get("optional")],
        },
        "chosen_domain": chosen, "next_action": next_action,
        "scan_required": scan_required, "inventory_checked_at": (inventory or {}).get("checked_at") if inventory else None,
        "first_result": result, "deferred_at": choice.get("deferred_at") or None,
        "state_labels": STATE_LABELS,
        "evidence": {
            "measured": ["matériel détecté par le système", "disponibilité vérifiée du fournisseur", "ticket terminé et artefact réel"],
            "estimated": [],
            "recommended": ["ordre des pistes", "prochaine action", "point de départ proposé"],
            "validated": ["une capacité n’est jamais déclarée acquise par une simple étape de parcours"],
        },
        "limits": [
            "Cette analyse ne télécharge, n’installe et ne lance aucune production.",
            "Une piste prête signifie qu’un fournisseur répond aux vérifications de l’Usine pour cette capacité ; cela ne garantit pas encore la qualité du résultat.",
            "Le premier résultat est reconnu par un ticket terminé et un artefact existant ; si vous en avez déjà un, il n’est pas redemandé.",
        ],
    }


def _domain_title(domain_id: str) -> str:
    return next((str(domain["title"]) for domain in DOMAINS if domain["id"] == domain_id), domain_id)


def _user_quests(
    store: Any, facts: list[dict[str, Any]], domains: list[dict[str, Any]] | None = None,
    brain: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    raw = store.meta_get(KEY_QUESTS, []) or []
    if not isinstance(raw, list):
        return []
    by_domain = {str(domain["id"]): domain for domain in (domains or [])}
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        target = max(1, min(5, int(item.get("target_results") or 1)))
        domain_id = str(item.get("domain_id") or "*")
        baseline = set(str(x) for x in item.get("baseline_ticket_ids") or [])
        new = []
        for fact in facts:
            if fact["ticket_id"] in baseline:
                continue
            if domain_id == "*" or domain_id in (fact.get("domains") or []):
                new.append(fact)
        done = len(new) >= target
        abandoned = item.get("status") == "abandonnee"
        status = "abandonnee" if abandoned else ("terminee" if done else "en_cours")
        domain_view = by_domain.get(domain_id) if domain_id != "*" else None
        domain_phrase = "toutes les pistes" if domain_id == "*" else f"la piste « {_domain_title(domain_id)} »"
        blocked = None
        if status == "en_cours":
            if domain_view is not None and domain_view.get("state") != "disponible":
                blocked = _domain_blocked(domain_view)
            elif brain is not None and not brain.get("ready"):
                blocked = {
                    "reason": str(brain.get("reason") or "Aucun fournisseur de planification vérifié."),
                    "unblock": "Ouvrir les modèles et choisir un fournisseur de planification local.",
                    "href": str(brain.get("href") or "#/models"),
                }
        if status == "terminee":
            primary = _link_primary("Voir les résultats", "#/resultats")
        elif blocked is not None and str(blocked.get("href", "")).startswith("#/models"):
            primary = _link_primary("Ouvrir les modèles", str(blocked.get("href") or "#/models"))
        elif blocked is not None and domain_view is not None:
            primary = _link_primary("Voir les compétences", str(blocked.get("href") or "#/components"))
        elif domain_view is not None:
            primary = _prefill_primary("Préparer la demande", domain_view) or _link_primary("Voir les compétences", "#/components")
        else:
            fallback = next(
                (domain for domain in (domains or []) if domain.get("state") == "disponible" and domain.get("starter")),
                None,
            )
            primary = _prefill_primary("Préparer la demande", fallback) if fallback else None
            if primary is None:
                primary = _link_primary("Voir les compétences", "#/components")
        howto = _howto(
            [
                f"Préparer une demande pour {domain_phrase} dans le compositeur de l’Accueil.",
                "Relire la demande pré-remplie, la lancer et attendre un ticket terminé avec un artefact réel.",
                f"Réunir {target} nouveau(x) résultat(s) vérifié(s) dans cette piste après l’ouverture de la mission.",
            ],
            primary,
            (
                f"Seuls de nouveaux tickets terminés avec un artefact réel dans {domain_phrase} comptent, "
                f"après l’ouverture de la mission ({target} résultat(s) vérifié(s) requis)."
            ),
            None if status in ("terminee", "abandonnee") else (1 if len(new) > 0 else 0),
            blocked,
        )
        out.append({
            "id": str(item["id"]), "title": str(item.get("title") or "Objectif personnel"),
            "domain_id": domain_id,
            "domain_title": "Toutes les pistes" if domain_id == "*" else _domain_title(domain_id),
            "target_results": target, "created_at": item.get("created_at"),
            "source": str(item.get("source") or "utilisateur"),
            "status": status,
            "status_label": {"en_cours": "En cours", "terminee": "Terminée", "abandonnee": "Abandonnée"}[status],
            "progress": {
                "done": len(new), "target": target,
                "percent": 100 if done else min(97, int(round(100 * len(new) / target))),
            },
            "evidence": [
                {"ticket_id": fact["ticket_id"], "title": fact["title"], "href": fact["href"]}
                for fact in new[:6]
            ],
            "howto": howto,
        })
    out.sort(key=lambda quest: quest["created_at"] or "", reverse=True)
    out.sort(key=lambda quest: 0 if quest["status"] == "en_cours" else 1)
    return out


def _quest_suggestions(
    store: Any, domains: list[dict[str, Any]], facts: list[dict[str, Any]],
    brain: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    decisions = store.meta_get(KEY_SUGGESTIONS, {}) or {}
    if not isinstance(decisions, dict):
        decisions = {}
    existing = store.meta_get(KEY_QUESTS, []) or []
    used_domains = {
        str(item.get("domain_id")) for item in existing
        if isinstance(item, dict) and item.get("status") != "abandonnee"
    }
    tried = {domain_id for fact in facts for domain_id in (fact.get("domains") or [])}
    suggestions: list[dict[str, Any]] = []
    for domain in domains:
        domain_id = str(domain["id"])
        if domain.get("state") != "disponible":
            continue
        if domain_id in tried or domain_id in used_domains:
            continue
        suggestion_id = "sug_" + domain_id
        if decisions.get(suggestion_id) == "refusee":
            continue
        blocked = None
        if brain is not None and not brain.get("ready"):
            blocked = {
                "reason": str(brain.get("reason") or "Aucun fournisseur de planification vérifié."),
                "unblock": "Ouvrir les modèles et choisir un fournisseur de planification local.",
                "href": str(brain.get("href") or "#/models"),
            }
        primary = _prefill_primary("Préparer la demande", domain)
        if blocked is not None:
            primary = _link_primary("Ouvrir les modèles", str(blocked.get("href") or "#/models"))
        elif primary is None:
            primary = _link_primary("Voir les compétences", "#/components")
        suggestions.append({
            "id": suggestion_id, "domain_id": domain_id,
            "title": f"Découvrir « {domain['title']} »",
            "description": "Votre Usine possède déjà un fournisseur vérifié pour cette piste. Confiez-lui une première mission pour ouvrir une nouvelle voie, sans quitter votre progression en cours.",
            "why": f"Piste prête : {domain['reason']}",
            "target_results": 1, "reward": "Une nouvelle famille de résultats rejoint votre histoire.",
            "howto": _howto(
                [
                    f"Accepter la suggestion pour ouvrir la mission secondaire sur « {domain['title']} ».",
                    "Préparer la demande dans le compositeur de l’Accueil.",
                    "Lancer la demande et obtenir un ticket terminé avec un artefact réel dans cette piste.",
                ],
                primary,
                f"Un nouveau ticket terminé avec un artefact réel dans la piste « {domain['title']} », postérieur à l’acceptation de la suggestion.",
                0,
                blocked,
            ),
        })
    return suggestions[:3]


def _write_quests(store: Any, items: list[dict[str, Any]]) -> None:
    store.meta_set(KEY_QUESTS, items)


def quest_create(
    home: str | Path, store: Any, registry: Any, *, title: str, domain_id: str,
    target_results: int = 1, source: str = "utilisateur", hardware_profile: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Créer une mission secondaire personnelle, validée par de nouvelles preuves réelles."""
    clean_title = str(title or "").strip()[:160]
    if not clean_title:
        raise ValueError("une mission a besoin d’un titre")
    selected = str(domain_id or "*")
    if selected != "*" and selected not in {domain["id"] for domain in DOMAINS}:
        raise ValueError("piste inconnue")
    target = max(1, min(5, int(target_results or 1)))
    stamp = _iso(_now(now))
    facts = _result_facts(store)
    items = list(store.meta_get(KEY_QUESTS, []) or [])
    if not isinstance(items, list):
        items = []
    if any(isinstance(item, dict) and item.get("status") != "abandonnee"
           and item.get("title") == clean_title and item.get("domain_id") == selected
           and int(item.get("target_results") or 1) == target for item in items):
        return get_state(home, store, registry, hardware_profile=hardware_profile, now=now)
    unique = f"{clean_title}|{selected}|{stamp}|{len(items)}"
    item = {
        "id": "qst_" + hashlib.sha1(unique.encode("utf-8")).hexdigest()[:10],
        "title": clean_title, "domain_id": selected, "target_results": target,
        "created_at": stamp, "status": "active", "source": str(source or "utilisateur"),
        "baseline_ticket_ids": sorted(str(fact["ticket_id"]) for fact in facts),
    }
    items.append(item)
    _write_quests(store, items)
    return get_state(home, store, registry, hardware_profile=hardware_profile, now=now)


def quest_action(
    home: str | Path, store: Any, registry: Any, quest_id: str, action: str, *,
    hardware_profile: Any = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Abandonner ou reprendre une mission secondaire (les preuves ne sont jamais effacées)."""
    aliases = {"abandon": "abandonner", "reopen": "reprendre", "reprendre": "reprendre", "abandonner": "abandonner"}
    clean = aliases.get(str(action or "").strip().lower())
    if clean is None:
        raise ValueError("action de mission inconnue")
    items = list(store.meta_get(KEY_QUESTS, []) or [])
    item = next((entry for entry in items if isinstance(entry, dict) and entry.get("id") == quest_id), None)
    if item is None:
        raise KeyError(quest_id)
    item["status"] = "abandonnee" if clean == "abandonner" else "active"
    _write_quests(store, items)
    return get_state(home, store, registry, hardware_profile=hardware_profile, now=now)


def quest_suggestion_action(
    home: str | Path, store: Any, registry: Any, suggestion_id: str, action: str, *,
    hardware_profile: Any = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Accepter une suggestion (elle devient une mission réelle) ou la refuser durablement."""
    if not suggestion_id.startswith("sug_"):
        raise ValueError("suggestion inconnue")
    current = get_state(home, store, registry, hardware_profile=hardware_profile, now=now)
    suggestion = next((item for item in current.get("suggestions") or [] if item["id"] == suggestion_id), None)
    if suggestion is None:
        raise ValueError("cette suggestion n’est plus disponible")
    if action == "accepter":
        state = quest_create(
            home, store, registry, title=suggestion["title"], domain_id=suggestion["domain_id"],
            target_results=int(suggestion.get("target_results") or 1), source="suggestion",
            hardware_profile=hardware_profile, now=now,
        )
        decisions = store.meta_get(KEY_SUGGESTIONS, {}) or {}
        if not isinstance(decisions, dict):
            decisions = {}
        decisions[suggestion_id] = "acceptee"
        store.meta_set(KEY_SUGGESTIONS, decisions)
        return state
    if action == "refuser":
        decisions = store.meta_get(KEY_SUGGESTIONS, {}) or {}
        if not isinstance(decisions, dict):
            decisions = {}
        decisions[suggestion_id] = "refusee"
        store.meta_set(KEY_SUGGESTIONS, decisions)
        return get_state(home, store, registry, hardware_profile=hardware_profile, now=now)
    raise ValueError("action de suggestion inconnue")


def get_state(
    home: str | Path, store: Any, registry: Any, *, hardware_profile: Any = None, now: datetime | None = None,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Lire l'état courant. Aucune vérification de fournisseur n'est lancée ici."""
    stamp = _now(now)
    hw = _hw_dict(hardware_profile) if hardware_profile is not None else hardware.profile(home).as_dict()
    stored = store.meta_get(KEY_INVENTORY, {}) or {}
    inventory = stored if isinstance(stored, dict) and stored.get("signature") == _signature(registry) else None
    choice = store.meta_get(KEY_CHOICE, {}) or {}
    if not isinstance(choice, dict):
        choice = {}
    facts = _result_facts(store)
    if result is not None and not any(fact["ticket_id"] == result.get("ticket_id") for fact in facts):
        facts = [result, *facts]
    first = result if result is not None else (facts[0] if facts else None)
    out = evaluate(registry, hw, inventory, choice, first, facts)
    out["quests"] = _user_quests(store, facts, out["domains"], out["brain"])
    out["suggestions"] = _quest_suggestions(store, out["domains"], facts, out["brain"])
    out["quest_summary"] = {
        "active": sum(1 for quest in out["quests"] if quest["status"] == "en_cours"),
        "done": sum(1 for quest in out["quests"] if quest["status"] == "terminee"),
        "suggested": len(out["suggestions"]),
    }
    out["inventory_stale"] = bool(stored) and inventory is None
    out["inventory_previous_at"] = stored.get("checked_at") if isinstance(stored, dict) else None
    out["generated_at"] = _iso(stamp)
    return out


def scan(
    home: str | Path, store: Any, registry: Any, *, hardware_profile: Any = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Interroger les fournisseurs des capacités clés et mémoriser le résultat avec sa signature."""
    stamp = _now(now)
    hw = _hw_dict(hardware_profile) if hardware_profile is not None else hardware.profile(home).as_dict()
    rows: dict[str, dict[str, Any]] = {}
    for cid in _scan_targets(registry):
        manifest = getattr(registry, "components", {}).get(cid)
        if manifest is None:
            continue
        try:
            enabled = bool(registry.is_enabled(cid))
        except Exception:
            enabled = bool(getattr(manifest, "enabled", True))
        capabilities = [str(c.name) for c in getattr(manifest, "capabilities", []) or []]
        row = {
            "id": cid, "checked": True, "ok": False, "detail": "désactivé",
            "capabilities": capabilities, "enabled": enabled,
            "gpu_vram_mb": int(getattr(getattr(manifest, "requirements", None), "gpu_vram_mb", 0) or 0),
        }
        if enabled:
            try:
                availability = registry.availability(cid, force=True)
                row["ok"], row["detail"] = bool(availability.ok), str(availability.detail)
            except Exception as exc:  # une vérification qui casse est une information, pas un crash du parcours
                row["ok"], row["detail"] = False, f"vérification impossible : {type(exc).__name__}: {exc}"
        rows[cid] = row
    inventory = {
        "schema": SCHEMA, "checked_at": _iso(stamp), "signature": _signature(registry),
        "hardware": hw, "components": rows,
    }
    store.meta_set(KEY_INVENTORY, inventory)
    return get_state(home, store, registry, hardware_profile=hw, now=stamp)


def choose(
    home: str | Path, store: Any, registry: Any, *, domain_id: str = "", action: str = "",
    hardware_profile: Any = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Choisir une piste, mettre le parcours en pause ou le reprendre."""
    stamp = _iso(_now(now))
    current = store.meta_get(KEY_CHOICE, {}) or {}
    if not isinstance(current, dict):
        current = {}
    if action == "reporter":
        current["deferred_at"] = stamp
    elif action == "reprendre":
        current["deferred_at"] = None
    elif action in ("", "choisir"):
        valid = next((domain["id"] for domain in DOMAINS if domain["id"] == domain_id), None)
        if valid is None:
            raise ValueError("piste inconnue")
        current.update({"domain_id": valid, "chosen_at": stamp, "deferred_at": None})
    else:
        raise ValueError("action de parcours inconnue")
    store.meta_set(KEY_CHOICE, current)
    return get_state(home, store, registry, hardware_profile=hardware_profile, now=now)

def search_domain_skills(home: str | Path, domain: dict[str, Any], *, limit: int = 3) -> dict[str, Any]:
    """Search how to add the missing capabilities of a piste (read-only: no package is installed).

    The taxonomy already carries a search recipe and a functional self-test for the Documents capabilities.
    ``techresearch.run`` searches real sources and reads licences; this function exposes a compact answer
    for the Atelier instead of sending the owner to a registry page with no next step.
    """
    from concurrent.futures import ThreadPoolExecutor

    from . import techresearch

    routes = [r for r in (domain.get("routes") or []) if r.get("state") != "disponible"]

    def one(route: dict[str, Any]) -> dict[str, Any]:
        cap = str(route.get("capability") or "")
        spec = tax.get(cap) or {}
        search = spec.get("search") or {}
        entry: dict[str, Any] = {
            "capability": cap, "title": str(route.get("title") or spec.get("title") or cap),
            "state": str(route.get("state") or "a_decouvrir"), "reason": str(route.get("reason") or ""),
            "need": str(search.get("need") or ""), "candidates": [], "can_add": False,
        }
        if not search.get("need"):
            entry["error"] = "Aucune recette de recherche n’est définie pour cette compétence."
            return entry
        if route.get("state") != "a_decouvrir":
            entry["error"] = "Un fournisseur est déjà déclaré pour cette compétence : ouvrez Compétences pour le connecter."
            return entry
        try:
            rep = techresearch.run(
                search["need"], home=home, capability=cap,
                kinds=tuple(search.get("kinds", ("github", "huggingface", "pypi"))),
                names=search.get("names"), language=search.get("language", ""), limit=5,
            )
        except Exception as exc:  # network/source failure is information, not a crash of the Parcours
            entry["error"] = f"Recherche impossible : {type(exc).__name__}: {exc}"[:500]
            return entry
        chosen = next((c for c in rep.candidates if c.id == rep.chosen), None)

        def candidate(c: Any) -> dict[str, Any]:
            return {
                "id": c.id, "name": c.name, "kind": c.kind, "url": c.url,
                "summary": (c.summary or "")[:300], "version": c.version,
                "license": c.license_raw or "inconnue", "license_category": (c.license or {}).get("category") or "",
                "license_verified": bool((c.license or {}).get("verified")), "score": round(float(c.score), 3),
                "viable": bool(c.viable), "install_method": c.install.get("method") or "",
                "install_spec": c.install.get("spec") or "", "rejected": list(c.rejected or [])[:2],
            }

        entry["candidates"] = [candidate(c) for c in rep.candidates if c.viable][:limit]
        entry["chosen"] = candidate(chosen) if chosen is not None else None
        entry["rationale"] = (rep.rationale or "")[:900]
        entry["report"] = rep.path
        entry["can_add"] = bool(
            spec.get("selftest") is not None and chosen is not None and chosen.viable
            and chosen.install.get("method") in ("pip", "program")
        )
        if chosen is None:
            entry["error"] = "Aucun candidat installable n’a été trouvé."
        return entry

    with ThreadPoolExecutor(max_workers=min(3, max(1, len(routes)))) as pool:
        results = list(pool.map(one, routes)) if routes else []
    return {
        "domain_id": str(domain.get("id") or ""), "domain_title": str(domain.get("title") or ""),
        "results": results,
        "searched_at": _iso(_now()),
    }

