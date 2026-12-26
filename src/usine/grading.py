"""Notes en pourcentage et paliers S à D d'une production (26/12, the owner).

Chaque évaluateur (review.expert) donne un pourcentage ; le juge (review.verdict) donne la note globale du ticket.
Les paliers sont une simple lecture de ce pourcentage, pour la pastille des miniatures : ils ne bloquent rien et ne
relancent rien (information seulement).

    S 98-100   A 90-98   B 80-90   C 70-80   D sous 70

Pas de seconde grille : si un évaluateur n'a pas donné de pourcentage (modèle muet), on l'estime à partir de ses
remarques et la note est marquée « estimée ».
"""

from __future__ import annotations

from typing import Any

TIERS = (("S", 98), ("A", 90), ("B", 80), ("C", 70), ("D", 0))
BLOCK_PENALTY = 12  # points retirés à la note globale par blocage retenu par le juge


def tier(score: float | int | None) -> str:
    if score is None:
        return ""
    for name, floor in TIERS:
        if score >= floor:
            return name
    return "D"


def clamp(value: Any) -> int | None:
    try:
        v = round(float(value))
    except (TypeError, ValueError):
        return None
    return max(0, min(100, v))


def estimate_from_items(items: list[dict[str, Any]]) -> int:
    """Estimation quand l'évaluateur n'a pas chiffré : un blocage pèse lourd, une amélioration moins, une suggestion peu."""
    score = 100
    for i in items or []:
        score -= {"block": 20, "improve": 6, "suggest": 2}.get(i.get("kind"), 0)
    return max(0, score)


S_FLOOR = 98
NO_REMARK_CAP = 97  # aucune remarque n'est pas la perfection : A au mieux, sauf preuves d'observation (seen)
UNVERIFIED_CAP = 94  # figure jamais vue en gros plans : on ne dépasse pas B/A bas


def expert_score(answer_score: Any, items: list[dict[str, Any]], *, parts: list[Any] | None = None, seen: list[str] | None = None,
                 needs_closeups: bool = False, closeups: int = 0) -> tuple[int, bool]:
    """(pourcentage, estimé ?). Calibrage (26/12, FIG25 notée 100 % à tort) :
    - le pourcentage ne dépasse pas la plus basse des notes partielles (forme, peinture) ;
    - un blocage plafonne à 89 ;
    - 98 et plus demande au moins 3 observations concrètes (`seen`) ;
    - une figure qui n'a pas été vue en gros plans plafonne à 94.
    Sans chiffre du modèle, la note est estimée à partir des remarques et ne dépasse jamais 94."""
    s = clamp(answer_score)
    estimated = s is None
    if s is None:
        s = min(estimate_from_items(items), 94)
    sub = [c for c in (clamp(p) for p in parts or []) if c is not None]
    if sub:
        s = min(s, *sub)
    if any(i.get("kind") == "block" for i in items or []):
        s = min(s, 89)
    if s >= S_FLOOR and len([x for x in seen or [] if str(x).strip()]) < 3:
        s = NO_REMARK_CAP
    if needs_closeups and closeups < 1:
        s = min(s, UNVERIFIED_CAP)
    return s, estimated


def global_score(expert_scores: list[int], upheld: int, estimated: bool = False) -> dict[str, Any]:
    """Note globale du juge : moyenne des évaluateurs (pondérée vers le plus sévère), moins un malus par blocage retenu."""
    if not expert_scores:  # personne n'a chiffré : pas de note plutôt qu'un 100 par défaut
        return {"score": None, "tier": "", "estimated": True, "experts": 0}
    base = 0.5 * min(expert_scores) + 0.5 * (sum(expert_scores) / len(expert_scores))
    score = clamp(base - BLOCK_PENALTY * max(0, upheld))
    score = 0 if score is None else score
    if upheld:
        score = min(score, 89)
    return {"score": score, "tier": tier(score), "estimated": bool(estimated), "experts": len(expert_scores)}


def ticket_grade(store: Any, ticket_id: str) -> dict[str, Any] | None:
    """Dernière note globale connue d'un ticket (dernier verdict chiffré), ou None."""
    from .contracts import Task

    try:
        tasks = [t for t in store.find(Task, ticket_id=ticket_id) if t.capability == "review.verdict"]
    except Exception:
        return None
    for t in sorted(tasks, key=lambda x: x.created_at, reverse=True):
        out = t.outputs or {}
        if isinstance(out.get("score"), int):
            score = out["score"]
            if not out.get("calibrated") and score >= S_FLOOR:  # note d'avant le calibrage du 26/12 : un 100 sans preuve ne vaut pas S
                score = NO_REMARK_CAP
                return {"score": score, "tier": tier(score), "estimated": True}
            return {"score": score, "tier": out.get("tier") or tier(score), "estimated": bool(out.get("score_estimated"))}
    return None
