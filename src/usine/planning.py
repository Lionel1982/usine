"""Hierarchical decomposition contract for the existing Planner.

The execution engine still receives its normal Task records. This module adds the missing
planning layer: verifiable criteria, subgoals, task justifications, expected outputs/evidence and
a deterministic quality gate evaluated before the plan is returned to the engine.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any

log = logging.getLogger("usine.planning")

PLAN_SCHEMA = "usine.planning.hierarchy@1"
REPORT_SCHEMA = "usine.planning.quality@1"
DECOMPOSITION_NAME = "planning/decomposition.json"
QUALITY_NAME = "planning/quality.json"

SUCCESS_FIELDS = ("success_criteria", "expected_outputs", "evidence")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()).strip()


def _slug(value: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "_", _norm(value)).strip("_")
    return out[:64] or "item"


def _cid_key(value: Any) -> str:
    """Comparison key of a criterion id: lower case, no accent, same alphabet as `_slug` (24/12: the model wrote
    `crit_pulsation_dérive` for the blueprint's `crit_pulsation_derive` and the plan was refused twice)."""
    return re.sub(r"[^a-z0-9_]+", "_", _norm(value)).strip("_")


def _known_ids_hint(criterion_ids: set[str]) -> str:
    """25/12: the refusal said which ids were unknown but not which exist, so the model replanned with the same guess
    (B10M05 and the equerre: `crit_04, crit_05` cited for a blueprint that has crit_01 and crit_02). Name the real ones."""
    known = sorted(c for c in criterion_ids if c)
    if not known:
        return " (le blueprint ne déclare aucun critère requis)"
    shown = ", ".join(known[:16]) + (f" … ({len(known)} au total)" if len(known) > 16 else "")
    return f" — identifiants du blueprint : {shown} ; ne cite que ceux-là, ou ajoute le critère manquant dans `blueprint.criteria`"


def _criterion_resolver(criterion_ids: set[str]):
    """resolve(id) -> the blueprint's canonical id, or None when it is really unknown. Exact match first; else the accent-free key.
    Two distinct blueprint ids with the same key are never merged: that key resolves to nothing (and is logged)."""
    exact = {c for c in criterion_ids if c}
    by_key: dict[str, set[str]] = {}
    for c in exact:
        by_key.setdefault(_cid_key(c), set()).add(c)
    for k, group in by_key.items():
        if len(group) > 1:
            log.warning("criterion ids %s collide once accents are removed (%s): no normalization for them", sorted(group), k)

    def resolve(value: str) -> str | None:
        if value in exact:
            return value
        group = by_key.get(_cid_key(value)) or set()
        return next(iter(group)) if len(group) == 1 else None

    return resolve


def _stable(prefix: str, value: str, used: set[str]) -> str:
    base = value if value.startswith(prefix + "_") else f"{prefix}_{value}"
    base = re.sub(r"[^a-z0-9_]+", "_", base).strip("_")[:72] or f"{prefix}_item"
    out, n = base, 2
    while out in used:
        out = f"{base}_{n}"
        n += 1
    used.add(out)
    return out


def _normalize_subgoals(raw: Any, criterion_ids: set[str], warnings: list[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
    errors: list[str] = []
    warnings = warnings if warnings is not None else []
    items = raw if isinstance(raw, list) else []
    if not items:
        return [], {}, ["La décomposition doit contenir `subgoals` : des sous-objectifs explicites, reliés aux critères du blueprint."]
    used, aliases_values = set(), {}
    resolve = _criterion_resolver(criterion_ids)
    out: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(f"subgoal #{i + 1} n'est pas un objet")
            continue
        raw_id = str(item.get("subgoal_id") or item.get("id") or item.get("key") or item.get("title") or f"subgoal_{i + 1}")
        sid = _stable("sg", _slug(raw_id), used)
        title = str(item.get("title") or raw_id).strip()
        aliases_values[raw_id] = sid
        aliases_values[raw_id.lower()] = sid
        aliases_values[str(item.get("title") or "").lower()] = sid
        ids = _strings(item.get("criterion_ids") or item.get("criterion_id"))
        canon = [(c, resolve(c)) for c in ids]
        unknown = [c for c, r in canon if r is None]
        if unknown:
            errors.append(f"sous-objectif {sid} référence des critères inconnus : {', '.join(unknown)}{_known_ids_hint(criterion_ids)}")
        ids = list(dict.fromkeys(r for _, r in canon if r is not None))  # canonical ids of the blueprint
        justification = str(item.get("justification") or "").strip()
        if not justification:
            justification = f"Sous-objectif « {title} » : {str(item.get('objective') or title).strip() or 'étape du plan'}."
            warnings.append(f"sous-objectif {sid} sans justification — complétée automatiquement : {justification}")
        out.append({
            "subgoal_id": sid, "title": title,
            "objective": str(item.get("objective") or title).strip(),
            "justification": justification,
            "criterion_ids": list(ids),
            "depends_on": _strings(item.get("depends_on") or item.get("dependencies")),
            "required": bool(item.get("required", True)),
            "success_criteria": _strings(item.get("success_criteria")),
            "expected_outputs": _strings(item.get("expected_outputs") or item.get("expected_value")),
            "evidence": _strings(item.get("evidence") or item.get("expected_evidence")),
            "status": "planned",
        })
    known = {s["subgoal_id"] for s in out}
    for subgoal in out:
        deps = []
        for d in subgoal["depends_on"]:
            mapped = aliases_values.get(d) or aliases_values.get(str(d).lower())
            if mapped not in known:
                errors.append(f"sous-objectif {subgoal['subgoal_id']} dépend d'un sous-objectif inconnu {d!r}")
            else:
                deps.append(mapped)
        if subgoal["subgoal_id"] in deps:
            errors.append(f"sous-objectif {subgoal['subgoal_id']} dépend de lui-même")
        subgoal["depends_on"] = [d for d in dict.fromkeys(deps) if d != subgoal["subgoal_id"]]
    by_id = {s["subgoal_id"]: s for s in out}
    visiting, done = set(), set()

    def has_cycle(sid: str) -> bool:
        if sid in visiting:
            return True
        if sid in done:
            return False
        visiting.add(sid)
        for dep in by_id.get(sid, {}).get("depends_on", []):
            if has_cycle(dep):
                return True
        visiting.remove(sid)
        done.add(sid)
        return False

    for sid in by_id:
        if has_cycle(sid):
            errors.append("dépendances cycliques entre sous-objectifs")
            break
    return out, aliases_values, errors


def _vague_title(title: str) -> bool:
    normalized = _norm(title).strip(" .!?;:")
    return bool(re.fullmatch(
        r"(améliorer|ameliorer|créer|creer|produire|fabriquer|faire|vérifier|verifier|contrôler|controler|gérer|gerer|travailler sur|s'occuper de) "
        r"(le |la |les |l'|des |du |de |un |une )?(jeu|jeux|projet|produit|assets?|ressources?|qualité|qualite|travail|choses?|tout|production|code|application|site|image|images|vidéo|video|modèle|modele|musique|document)[.!]?",
        normalized,
    ))


def _infer_subgoals_from_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rebuild a minimal subgoal list from task-level subgoal_id references.

    Local models sometimes emit the task contract and references (``subgoal_id='sub_design'``)
    but omit the top-level list. The grouping is already in the tasks; deriving the missing
    parent records avoids rejecting a valid, fully contracted plan for a shape omission. Every
    inferred subgoal is still checked by the normal gate (criteria, tasks, coverage).
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        sid = str(task.get("subgoal_id") or task.get("subgoal") or "").strip()
        if sid:
            groups.setdefault(sid, []).append(task)
    out: list[dict[str, Any]] = []
    for sid, items in groups.items():
        titles = list(dict.fromkeys(str(t.get("title") or "").strip() for t in items if str(t.get("title") or "").strip()))
        criteria = list(dict.fromkeys(c for t in items for c in _strings(t.get("criterion_ids") or t.get("criterion_id"))))
        success = list(dict.fromkeys(c for t in items for c in _strings(t.get("success_criteria"))))
        evidence = list(dict.fromkeys(c for t in items for c in _strings(t.get("evidence"))))
        expected = list(dict.fromkeys(c for t in items for c in _strings(t.get("expected_outputs"))))
        justifications = list(dict.fromkeys(str(t.get("justification") or "").strip() for t in items if str(t.get("justification") or "").strip()))
        out.append({
            "subgoal_id": sid, "title": sid.replace("_", " ").strip() or "Sous-objectif",
            "objective": " ; ".join(titles)[:800],
            "justification": " ; ".join(justifications)[:800] or "Sous-objectif dérivé des tâches liées.",
            "criterion_ids": criteria, "depends_on": [], "required": True,
            "success_criteria": success, "expected_outputs": expected, "evidence": evidence,
            "inferred_from_task_links": True,
        })
    return out


def apply_recipe_contract(answer: dict[str, Any], recipe: dict[str, Any], blueprint: dict[str, Any]) -> dict[str, Any]:
    """Bring a trusted recipe under the same hierarchy contract as a composed plan.

    Recipes keep their dependency graph and task params. The recipe becomes one composite
    subgoal; each step is annotated as contributing to every required Blueprint criterion.
    This is deliberately conservative and mechanical: it makes the plan auditable and keeps the
    normal gate, while the substantive per-criterion validation remains the role of reviews and
    the recipe's own checks. Recipes without a Blueprint keep their historical path.
    """
    criteria = [c for c in blueprint.get("criteria") or [] if c.get("required", True) and c.get("criterion_id")]
    if not criteria:
        for i, text in enumerate(recipe.get("acceptance") or []):
            clean = str(text or "").strip()
            if clean:
                criteria.append({"criterion_id": f"crit_recipe_{i + 1:02d}", "text": clean, "kind": "acceptance",
                                 "required": True, "verification": "contrôle de recette et preuves"})
        if criteria:
            blueprint["criteria"] = list(blueprint.get("criteria") or []) + criteria
    criterion_ids = [str(c.get("criterion_id")) for c in criteria if c.get("criterion_id")]
    recipe_id = str(recipe.get("id") or answer.get("recipe") or "recipe")
    sg_id = "sg_recipe_" + _slug(recipe_id)
    tasks = [dict(t) for t in recipe.get("tasks") or [] if isinstance(t, dict)]
    for task in tasks:
        title = str(task.get("title") or task.get("key") or "Étape de recette")
        task["subgoal_id"] = sg_id
        task["justification"] = str(task.get("justification") or f"Étape de la recette {recipe.get('title') or recipe_id} : {title}.")
        task["criterion_ids"] = list(criterion_ids)
        task["success_criteria"] = [str(task.get("success_criteria") or f"{title} se termine avec succès et ses sorties sont contrôlées.")]
        task["expected_outputs"] = [str(task.get("expected_outputs") or task.get("capability") or "sortie")]
        task["evidence"] = ["sortie de la tâche, artefacts et contrôles applicables"]
    if not tasks:
        return answer
    answer["tasks"] = tasks
    answer["subgoals"] = [{
        "subgoal_id": sg_id, "title": f"Appliquer la recette {recipe.get('title') or recipe_id}",
        "objective": str(recipe.get("when") or recipe.get("title") or recipe_id)[:600],
        "justification": "La recette est un contrat de production préétabli ; elle est retenue pour la demande et doit couvrir les critères du Blueprint.",
        "criterion_ids": list(criterion_ids), "depends_on": [], "required": True,
        "success_criteria": [str(x) for x in recipe.get("acceptance") or []],
        "expected_outputs": [str(t.get("capability") or "") for t in tasks if t.get("capability")],
        "evidence": ["contrôles de recette, sorties et artefacts"],
        "source": "recipe_contract",
    }]
    return answer


_CRITERION_STOPWORDS = frozenset({
    "les", "des", "une", "dans", "pour", "avec", "sans", "par", "sur", "est", "sont", "qui", "que",
    "the", "and", "for", "with", "from", "that", "this", "must", "are", "has", "have", "its", "into",
    "crit", "criterion", "critere", "task", "tache", "subgoal", "sous", "objectif", "resultat", "result",
})


def _criterion_tokens(*values: Any) -> set[str]:
    tokens: set[str] = set()
    for value in values:
        for item in _strings(value):
            tokens.update(re.findall(r"[a-z0-9]{3,}", _norm(item)))
    return {token for token in tokens if token not in _CRITERION_STOPWORDS}


def _derive_criteria(criteria: list[dict[str, Any]], *values: Any) -> list[str]:
    """Deterministic criterion ids for a task/subgoal that cites none: unique text match only, else []."""
    ids = [str(c.get("criterion_id")) for c in criteria if c.get("criterion_id")]
    if not ids:
        return []
    tokens = _criterion_tokens(*values)
    if tokens:
        scores: list[tuple[int, str]] = []
        for criterion in criteria:
            cid = str(criterion.get("criterion_id") or "")
            if not cid:
                continue
            overlap = len(tokens & _criterion_tokens(criterion.get("text"), cid))
            if overlap:
                scores.append((overlap, cid))
        if scores:
            best = max(score for score, _ in scores)
            winners = [cid for score, cid in scores if score == best]
            if len(winners) == 1:
                return winners
    return []


def quality_gate(answer: dict[str, Any], blueprint: dict[str, Any] | None, catalogue: dict[str, Any], request: str) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """Normalize the hierarchy in `answer` and return both errors and warnings.

    Only called for plans with a blueprint. A plan that cannot be executed is rejected before
    Engine.add_tasks; purely editorial missing fields are completed deterministically and reported
    as warnings. Legacy recipes and plans without a blueprint keep their historical contract.
    """
    if not blueprint:
        return None, [], []
    errors: list[str] = []
    warnings: list[str] = []
    criteria = [c for c in blueprint.get("criteria") or [] if c.get("required", True) and c.get("criterion_id")]
    crit_ids = {str(c.get("criterion_id")) for c in criteria if c.get("criterion_id")}
    resolve_crit = _criterion_resolver(crit_ids)
    raw_subgoals = answer.get("subgoals")
    if isinstance(raw_subgoals, dict):
        raw_subgoals = [{"subgoal_id": k, **v} if isinstance(v, dict) else {"subgoal_id": k, "title": str(v)} for k, v in raw_subgoals.items()]
    if not isinstance(raw_subgoals, list):
        raw_subgoals = []
    raw_tasks = answer.get("tasks") if isinstance(answer.get("tasks"), list) else []
    inferred = _infer_subgoals_from_tasks([t for t in raw_tasks if isinstance(t, dict)])
    declared = {str(i.get("subgoal_id") or i.get("id") or i.get("key") or i.get("title") or "").lower() for i in raw_subgoals if isinstance(i, dict)}
    missing = [g for g in inferred if g["subgoal_id"].lower() not in declared]
    if missing:
        raw_subgoals.extend(missing)
        warnings.append(f"sous-objectifs reconstitués depuis les subgoal_id des tâches ({len(missing)}), le modèle n'a pas fourni la liste `subgoals` complète")
    answer["subgoals"] = raw_subgoals
    subgoals, aliases, sub_errors = _normalize_subgoals(raw_subgoals, crit_ids, warnings)
    errors.extend(sub_errors)
    known_sg = {s["subgoal_id"] for s in subgoals}
    used_titles: dict[tuple[str, str], str] = {}
    referenced_sg: set[str] = set()
    missing_task_criteria: list[tuple[dict[str, Any], str, str, str]] = []
    for i, task in enumerate(raw_tasks):
        if not isinstance(task, dict):
            continue
        key = str(task.get("key") or task.get("title") or f"task_{i + 1}")
        title = str(task.get("title") or "").strip()
        cap = str(task.get("capability") or "")
        if not title:
            errors.append(f"tâche {key} sans titre")
        if cap not in catalogue:
            errors.append(f"tâche {key} : capacité inconnue ou indisponible {cap!r}")
        raw_sg = str(task.get("subgoal_id") or task.get("subgoal") or "")
        sid = aliases.get(raw_sg) or aliases.get(raw_sg.lower()) or raw_sg
        if sid not in known_sg:
            errors.append(f"tâche {key} ne cite pas un sous-objectif valide (subgoal_id={raw_sg!r})")
        else:
            referenced_sg.add(sid)
        task["subgoal_id"] = sid if sid in known_sg else ""
        ids = _strings(task.get("criterion_ids") or task.get("criterion_id"))
        canon = [(c, resolve_crit(c)) for c in ids]
        unknown = [c for c, r in canon if r is None]
        if unknown:
            errors.append(f"tâche {key} cite des critères inconnus : {', '.join(unknown)}{_known_ids_hint(crit_ids)}")
        valid_ids = list(dict.fromkeys(r for _, r in canon if r is not None))  # canonical ids, never the model's spelling
        if not ids:
            missing_task_criteria.append((task, key, title, cap))
        task["criterion_ids"] = valid_ids
        outputs = _strings(task.get("expected_outputs")) or [f"{title or key} ({cap or 'sortie'})"]
        for field in SUCCESS_FIELDS:
            values = _strings(task.get(field))
            if not values:
                if field == "success_criteria":
                    values = [f"La tâche « {title or key} » se termine avec succès et produit : {', '.join(outputs)}."]
                elif field == "expected_outputs":
                    values = outputs
                else:
                    values = [f"sortie de la tâche « {title or key} », artefacts produits et contrôle de {cap or 'la capacité'}"]
                warnings.append(f"tâche {key} sans `{field}` vérifiable — complété automatiquement : {values[0]}")
            task[field] = values
        justification = str(task.get("justification") or "").strip()
        if not justification:
            justification = f"Tâche « {title or key} » ({cap or 'capacité'}) : produit {', '.join(_strings(task.get('expected_outputs')))}."
            warnings.append(f"tâche {key} sans justification (pourquoi existe-t-elle ?) — complétée automatiquement : {justification}")
        task["justification"] = justification
        if _vague_title(title):
            errors.append(f"tâche {key} trop vague : {title!r} — préciser l'objet, l'action et le résultat attendu")
        sig = (cap, _norm(title))
        if sig in used_titles:
            errors.append(f"tâches redondantes : {used_titles[sig]} et {key} ont le même titre et la même capacité")
        used_titles[sig] = key
    tasks_by_sg: dict[str, list[dict[str, Any]]] = {}
    for task in raw_tasks:
        if isinstance(task, dict) and task.get("subgoal_id") in known_sg:
            tasks_by_sg.setdefault(task["subgoal_id"], []).append(task)
    unresolved_subgoals: list[dict[str, Any]] = []
    for subgoal in subgoals:
        if subgoal.get("criterion_ids"):
            continue
        linked = [c for task in tasks_by_sg.get(subgoal["subgoal_id"], []) for c in (task.get("criterion_ids") or [])]
        derived = list(dict.fromkeys(linked)) or _derive_criteria(
            criteria, subgoal.get("title"), subgoal.get("objective"), subgoal.get("justification")
        )
        if derived:
            subgoal["criterion_ids"] = derived
            warnings.append(
                f"sous-objectif {subgoal['subgoal_id']} ne cite aucun critère vérifiable du blueprint "
                f"— complété automatiquement : {', '.join(derived)}"
            )
        else:
            unresolved_subgoals.append(subgoal)
    sg_by_id = {s["subgoal_id"]: s for s in subgoals}
    for task, key, title, cap in missing_task_criteria:
        subgoal = sg_by_id.get(task.get("subgoal_id") or "")
        derived = list((subgoal or {}).get("criterion_ids") or [])
        if not derived:
            derived = _derive_criteria(criteria, title, cap, task.get("expected_outputs"), task.get("justification"))
        task["criterion_ids"] = derived
        if derived:
            warnings.append(f"tâche {key} ne cite aucun critère du blueprint — complété automatiquement : {', '.join(derived)}")
        else:
            errors.append(f"tâche {key} ne cite aucun critère du blueprint")
    for subgoal in unresolved_subgoals:
        linked = [c for task in tasks_by_sg.get(subgoal["subgoal_id"], []) for c in (task.get("criterion_ids") or [])]
        derived = list(dict.fromkeys(linked))
        if derived:
            subgoal["criterion_ids"] = derived
            warnings.append(
                f"sous-objectif {subgoal['subgoal_id']} ne cite aucun critère vérifiable du blueprint "
                f"— complété automatiquement : {', '.join(derived)}"
            )
        else:
            errors.append(f"sous-objectif {subgoal['subgoal_id']} ne cite aucun critère vérifiable du blueprint")
    covered: set[str] = set()
    for task in raw_tasks:
        if isinstance(task, dict):
            covered.update(task.get("criterion_ids") or [])
    for subgoal in subgoals:
        sid = subgoal["subgoal_id"]
        if subgoal.get("required", True) and not subgoal.get("success_criteria"):
            subgoal["success_criteria"] = [f"Les critères {', '.join(subgoal.get('criterion_ids') or []) or 'du sous-objectif'} sont satisfaits par les tâches de {sid}."]
            warnings.append(f"sous-objectif {sid} sans success_criteria détaillé — complété automatiquement")
        if not subgoal.get("expected_outputs"):
            subgoal["expected_outputs"] = [f"résultats du sous-objectif « {subgoal.get('title') or sid} »"]
        if subgoal.get("required", True) and not subgoal.get("evidence"):
            subgoal["evidence"] = [f"preuves des critères {', '.join(subgoal.get('criterion_ids') or []) or 'du sous-objectif'} : sorties et artefacts contrôlés"]
            warnings.append(f"sous-objectif {sid} sans preuve attendue détaillée — complétée automatiquement")
    for sid in known_sg - referenced_sg:
        errors.append(f"sous-objectif {sid} sans tâche exécutable")
    for cid in sorted(crit_ids - covered):
        errors.append(f"critère requis non couvert par une tâche : {cid}")
    hierarchy = {
        "schema": PLAN_SCHEMA, "request_excerpt": request[:500], "blueprint_id": blueprint.get("blueprint_id"),
        "criteria": blueprint.get("criteria") or [], "subgoals": subgoals,
        "coverage": {"required": sorted(crit_ids), "covered_by_tasks": sorted(covered), "uncovered": sorted(crit_ids - covered)},
    }
    return hierarchy, errors, warnings


def fill_missing_contracts(tasks: list[dict[str, Any]], hierarchy: dict[str, Any] | None) -> None:
    """Give generated closing/review tasks a subgoal and evidence defaults, without inventing new work."""
    if not hierarchy:
        return
    subs = hierarchy.get("subgoals") or []
    if not subs:
        return
    default = next((s for s in subs if "deliver" in s["subgoal_id"] or "livr" in _norm(s["title"]) or "ponct" in _norm(s["title"])), subs[-1])
    criteria = [c["criterion_id"] for c in hierarchy.get("criteria") or [] if c.get("required", True)]
    for task in tasks:
        sid = task.get("subgoal_id") or ""
        if sid not in {s["subgoal_id"] for s in subs}:
            task["subgoal_id"] = default["subgoal_id"]
        task.setdefault("justification", f"Étape de clôture liée à {task.get('title', 'la tâche')}.")
        task["justification"] = task.get("justification") or f"Étape de clôture liée à {task.get('title', 'la tâche')}."
        task.setdefault("criterion_ids", criteria)
        task.setdefault("success_criteria", [f"La tâche {task.get('title', '')} se termine avec succès."])
        task.setdefault("expected_outputs", [str(task.get("capability") or "sortie")])
        task.setdefault("evidence", ["statut de tâche, sorties et artéfacts contrôlés"])


def hierarchy_artifact(ticket_id: str, blueprint: dict[str, Any], hierarchy: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    root = {"goal_id": "goal_" + re.sub(r"[^a-zA-Z0-9_]", "_", ticket_id), "objective": blueprint.get("intent") or blueprint.get("description") or "", "title": blueprint.get("title") or ""}
    fields = ("id", "title", "capability", "subgoal_id", "justification", "criterion_ids", "success_criteria", "expected_outputs", "evidence", "depends_on")
    return {
        "schema": PLAN_SCHEMA, "ticket_id": ticket_id, "blueprint_id": blueprint.get("blueprint_id"),
        "root_goal": root,
        "criteria": hierarchy.get("criteria") or blueprint.get("criteria") or [],
        "subgoals": hierarchy.get("subgoals") or [],
        "tasks": [{k: task.get(k) for k in fields} | {"key": task.get("key") or task.get("id")} for task in tasks],
        "coverage": hierarchy.get("coverage") or {},
    }


def quality_report(ticket_id: str, blueprint: dict[str, Any], hierarchy: dict[str, Any], tasks: list[dict[str, Any]], warnings: list[str]) -> dict[str, Any]:
    return {
        "schema": REPORT_SCHEMA, "ticket_id": ticket_id, "blueprint_id": blueprint.get("blueprint_id"),
        "status": "pass", "errors": [], "warnings": warnings,
        "counts": {"criteria": len(hierarchy.get("criteria") or []), "subgoals": len(hierarchy.get("subgoals") or []), "tasks": len(tasks)},
        "coverage": hierarchy.get("coverage") or {},
        "rules": ["criteria_coverage", "subgoal_links", "task_contract", "no_duplicate_tasks", "no_cycle_in_subgoals", "capability_available"],
    }


def ledger_brief(summary: dict[str, Any] | None, limit: int = 3500) -> str:
    """Compact, read-only observation block for replanning; never rewrites the original goal."""
    if not summary or not isinstance(summary, dict):
        return ""
    ledger = summary.get("ledger") or {}
    progress = summary.get("progress") or {}
    lines = [
        "EXISTING GOAL / PROGRESS LEDGER (observed facts; original goal is immutable):",
        f"- original goal: {str(ledger.get('original_goal') or '')[:500]}",
        f"- counts: {json.dumps(progress.get('counts') or {}, ensure_ascii=False)}",
    ]
    for c in progress.get("criteria") or []:
        lines.append(
            f"- criterion {c.get('id')} | {c.get('status')} | {str(c.get('text') or '')[:240]} | "
            f"reason={str(c.get('reason') or '')[:160]} | blueprint_id={c.get('blueprint_criterion_id') or ''}"
        )
    for g in (progress.get("gaps") or [])[:12]:
        lines.append(f"- open gap: {str(g.get('key') or g.get('kind') or '')} | {str(g.get('text') or g.get('title') or '')[:260]}")
    open_subgoals = [s for s in ledger.get("subgoals") or [] if s.get("status") not in ("done", "delivered", "cancelled")]
    for s in open_subgoals[:12]:
        lines.append(f"- subgoal {s.get('id') or ''} | {s.get('status') or ''} | {str(s.get('title') or s.get('objective') or '')[:240]}")
    lines.append(
        "Use this state to repair only the smallest unsatisfied branch. Reuse validated artifacts and already satisfied criteria; "
        "do not re-plan their production without new evidence. Cite the blueprint criterion_ids above in new tasks. "
        "If a fact contradicts the plan, explain the contradiction in the new task justification or unknowns."
    )
    return "\n".join(lines)[:limit]
