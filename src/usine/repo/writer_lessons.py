"""Lessons of the writer (16 Dec 2026): what worked after a refusal becomes the hint of the next refusal of the same cause.

Why it exists: on the real journal, 47 % of the writer's refusals had the SAME cause as the previous one (series of up to 12
identical refusals), the factory kept producing lessons (113 proposed) but the writer never read any: the existing mechanism
(pieges.md) feeds the code developer only, and its quarantine had not moved for a week.

Rules (the owner's: iterate until the step passes, note every try, change ONE thing at a time, learn incrementally):
  - a lesson is born ONLY from a real success that followed at least one refusal (never from a refusal);
  - it is stored per CAUSE (writer_reliability.refusal_cause), newest first, with how many times it was shown and followed by a success;
  - the next refusal of the same cause shows the two best lessons of that cause, besides the refusal sentence;
  - a lesson shown 3 times without any success afterwards is dropped by itself.

Pure functions on a plain dict (the file is read and written by the caller): nothing here touches the disk.
"""

from __future__ import annotations

from typing import Any

# Causes that depend on what the repository holds AT THAT MOMENT (a test file that already exists, a test still pending on
# another ticket's branch): a lesson from them helps no other item, so none is learned (seen in the first scenario, 16/12).
TRANSIENT_CAUSES = frozenset({"test_existe_deja", "serveur_modele_arrete", "contexte_plein"})

MAX_PER_CAUSE = 6  # lessons kept per cause (the newest win)
SHOWN_BEFORE_DROP = 3  # shown this many times with no success afterwards: dropped
MIN_LEN = 25
MAX_LEN = 600
SHOW = 2  # lessons shown to the writer after a refusal

EMPTY: dict[str, Any] = {"version": 1, "causes": {}}


def new_store() -> dict[str, Any]:
    return {"version": 1, "causes": {}}


def _clean(text: str) -> str:
    return " ".join(str(text or "").split())[:MAX_LEN]


def _similar(a: str, b: str) -> bool:
    wa = {w for w in a.lower().split() if len(w) >= 4}
    wb = {w for w in b.lower().split() if len(w) >= 4}
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) > 0.6


def learn(store: dict[str, Any], cause: str, lesson: str, item: str, at: str) -> bool:
    """Record a lesson born from a SUCCESS that followed a refusal of this cause. False when it is too short, empty, the
    cause is unknown ('autre' teaches nothing precise), or an equivalent lesson is already known (that one is just reinforced)."""
    text = _clean(lesson)
    if len(text) < MIN_LEN or not cause or cause == "autre" or cause in TRANSIENT_CAUSES:
        return False
    items = store.setdefault("causes", {}).setdefault(cause, [])
    for known in items:
        if _similar(known["text"], text):
            known["confirmed"] = known.get("confirmed", 0) + 1
            known["last_item"] = item
            known["at"] = at
            return False
    items.insert(0, {"text": text, "item": item, "at": at, "shown": 0, "shown_total": 0, "followed_by_success": 0, "confirmed": 0, "last_item": item})
    del items[MAX_PER_CAUSE:]
    return True


def lessons_for(store: dict[str, Any], cause: str, limit: int = SHOW) -> list[dict[str, Any]]:
    """The best lessons of a cause: the ones that were followed by a success most often first, then the newest."""
    items = [x for x in (store.get("causes") or {}).get(cause, []) if not _dead(x)]
    return sorted(items, key=lambda x: (-(x.get("followed_by_success", 0) + x.get("confirmed", 0)), x.get("shown", 0)))[:limit]


def _dead(lesson: dict[str, Any]) -> bool:
    return lesson.get("shown", 0) >= SHOWN_BEFORE_DROP and lesson.get("followed_by_success", 0) == 0 and lesson.get("confirmed", 0) == 0


def mark_shown(store: dict[str, Any], cause: str, shown: list[dict[str, Any]]) -> None:
    for s in shown:
        for x in (store.get("causes") or {}).get(cause, []):
            if x["text"] == s["text"]:
                x["shown"] = x.get("shown", 0) + 1
                x["shown_total"] = x.get("shown_total", 0) + 1  # never decreases: the efficiency counter needs it


def mark_success(store: dict[str, Any], shown_by_cause: dict[str, list[str]]) -> int:
    """After a success: every lesson that had been shown for this item counts as followed by a success. Returns how many."""
    n = 0
    for cause, texts in shown_by_cause.items():
        for x in (store.get("causes") or {}).get(cause, []):
            if x["text"] in texts:
                x["followed_by_success"] = x.get("followed_by_success", 0) + 1
                x["shown"] = max(0, x.get("shown", 0) - 1)  # a lesson that led to a success is not on its way out
                n += 1
    return n


def prune(store: dict[str, Any]) -> int:
    """Drop the lessons shown too often without any success. Returns how many were dropped."""
    n = 0
    for cause, items in list((store.get("causes") or {}).items()):
        keep = [x for x in items if not _dead(x)]
        n += len(items) - len(keep)
        store["causes"][cause] = keep
        if not keep:
            del store["causes"][cause]
    return n


def render(lessons: list[dict[str, Any]]) -> str:
    """The block added to the writer's feedback after a refusal. Empty when there is no lesson."""
    if not lessons:
        return ""
    lines = "\n".join(f"- {x['text']}" for x in lessons)
    return f"\n\n# LEÇONS DÉJÀ VALIDÉES SUR CE MÊME REFUS (elles ont mené à un ticket accepté sur un autre item, applique-les)\n{lines}"


def lesson_from_refusals(refusals: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The lessons a SUCCESS teaches, from the refusals that came before it in the same series.

    refusals: [(cause, exact_reason), ...] in order. A lesson states only what is KNOWN, never a guess about what the model
    changed: « this reason was refused, and the next try, which was accepted, no longer had it ». One lesson per cause, built
    on the LAST reason of that cause (the one the accepted try got rid of). 'autre' and refusals without a reason teach nothing.
    """
    last: dict[str, str] = {}
    for cause, reason in refusals:
        if cause and cause != "autre" and cause not in TRANSIENT_CAUSES and reason:
            last[cause] = " ".join(str(reason).split())
    out = []
    for cause, reason in last.items():
        short = reason[:300].rstrip(" :;,")
        out.append((cause, f"Refusé pour cette raison : « {short} ». L'essai suivant, accepté, n'avait plus ce défaut : vérifie-le avant de répondre."))
    return out


def summary(store: dict[str, Any]) -> dict[str, Any]:
    """For the Journal / the dashboard: how many lessons per cause and how well they work."""
    out: dict[str, Any] = {}
    for cause, items in (store.get("causes") or {}).items():
        out[cause] = {
            "lessons": len(items),
            "shown": sum(x.get("shown_total", x.get("shown", 0)) for x in items),
            "followed_by_success": sum(x.get("followed_by_success", 0) for x in items),
        }
    return out
