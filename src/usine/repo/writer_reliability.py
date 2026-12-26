"""Reliability helpers of the repository writer (16 Dec 2026).

Journal of 15-16 Dec: 459 refusals, 37 tickets written for 145 abandons, and no cause recorded on an abandon.
The writer (writer.rediger) uses these four pieces; they hold no state and call no model, so they are tested alone.

1. refusal_cause / dominant_cause  - name the cause of a refusal, so an abandon says why;
2. prompt_budget_chars / fit_prompt - bound the phase-2 prompt BEFORE the call (46 'prompt longer than context');
3. next_max_tokens / CUT_ADVICE     - a cut or looping answer is asked again SHORTER, never the same way;
4. repeated_cause                   - the same guard refusal twice: the next attempt gets the exact reason and an example.
"""

from __future__ import annotations

from collections import Counter

# (substring of the refusal text, cause). First match wins; order matters (specific before general).
_CAUSES: tuple[tuple[str, str], ...] = (
    ("Unterminated string", "json_coupe"),
    ("Invalid \\u", "json_invalide"),
    ("Expecting", "json_invalide"),
    ("token repeat", "repetition"),
    ("prompt is longer than the context", "contexte_plein"),
    ("llama-server process has terminated", "serveur_modele_arrete"),
    ("le test lui-même ne compile pas", "test_ne_compile_pas"),
    ("ne fait que LIRE", "test_lit_le_texte"),
    ("ne vérifie que l'EXISTENCE", "test_trop_creux"),
    ("ne vérifie aucune VALEUR", "test_trop_creux"),
    ("écrit des fichiers DANS le dépôt", "test_ecrit_dans_le_depot"),
    ("PASSE déjà", "test_passe_deja"),
    ("est déjà le test d'un ticket en cours", "test_existe_deja"),
    ("existe déjà", "test_existe_deja"),
    ("qui n'est pas dans les fichiers", "spec_hors_fichiers"),
    ("ne l'exporte pas", "import_non_exporte"),
    ("n'existe pas dans cet environnement", "module_absent"),
    ("module ABSENT du projet", "module_absent"),
    ("1 à 4 fichiers", "trop_de_fichiers"),
    ("fichier interdit", "fichier_interdit"),
    ("hors de l'incrément", "hors_plan"),
    ("auditeur :", "auditeur"),
)

# Causes that are about the SIZE or the shape of the model's answer, not about the quality of the test it wrote.
TRUNCATION_CAUSES = frozenset({"json_coupe", "repetition", "json_invalide"})


def refusal_cause(text: str) -> str:
    """The cause of one refusal message ('autre' when it matches nothing known)."""
    for needle, cause in _CAUSES:
        if needle in (text or ""):
            return cause
    return "autre"


def dominant_cause(causes: list[str]) -> str:
    """The most frequent cause (the first seen wins a tie); '' when there is none."""
    if not causes:
        return ""
    count = Counter(causes)
    best = max(count.values())
    return next(c for c in causes if count[c] == best)


def repeated_cause(causes: list[str]) -> str:
    """The cause when the LAST two refusals have the same guard cause (not a truncation one), else ''.
    A cut answer is handled by a shorter question, not by an example test."""
    if len(causes) < 2 or causes[-1] != causes[-2]:
        return ""
    return "" if causes[-1] in TRUNCATION_CAUSES or causes[-1] == "autre" else causes[-1]


# ------------------------------------------------------------------ prompt budget

CHARS_PER_TOKEN = 3  # conservative for French and code (the journal shows ~30 k tokens in for ~90 k characters)
SAFETY_TOKENS = 1500  # chat template, schema, system text added around the prompt by the server


def prompt_budget_chars(num_ctx: int, max_tokens: int) -> int:
    """Characters a prompt may hold: the context window minus the room kept for the answer and a safety margin."""
    return max(4000, (num_ctx - max_tokens - SAFETY_TOKENS) * CHARS_PER_TOKEN)


_CUT_MARK = "\n[... coupé pour tenir dans le contexte du modèle ...]"
KEEP_FILES_READ = 3000  # characters of the files read kept before the repo listing is cut instead


def _shrink(text: str, to: int) -> str:
    if to <= len(_CUT_MARK) or len(text) <= to:
        return text if len(text) <= to else text[: max(0, to)]
    return text[: to - len(_CUT_MARK)] + _CUT_MARK


def fit_prompt(parts: dict[str, str], budget_chars: int) -> dict[str, str]:
    """Shrink the parts of a prompt so the total fits `budget_chars`. The part named 'fixed' (instructions, the item,
    the plan) is NEVER cut. The files read are cut first, but never below KEEP_FILES_READ characters (the model
    needs something to work from); then the listing of the repo takes the rest of the cut."""
    out = dict(parts)
    for name, floor in (("files_read", KEEP_FILES_READ), ("repo_files", 0)):
        over = sum(len(v) for v in out.values()) - budget_chars
        if over <= 0:
            break
        if name not in out:
            continue
        keep = max(floor, len(out[name]) - over)
        if keep < len(out[name]):
            out[name] = _shrink(out[name], keep)
    over = sum(len(v) for v in out.values()) - budget_chars
    if over > 0 and "files_read" in out:  # the repo listing alone was not enough: the files read give the rest
        out["files_read"] = _shrink(out["files_read"], max(0, len(out["files_read"]) - over))
    return out


# ------------------------------------------------------------------ cut or looping answers

MIN_MAX_TOKENS = 2000
SHRINK_FACTOR = 0.6

CUT_ADVICE = (
    "ta réponse précédente a été COUPÉE avant la fin. Réponds en JSON valide et COURTE : une spec de quelques phrases, "
    "un test d'une trentaine de lignes, aucun commentaire inutile."
)
LOOP_ADVICE = (
    "ta réponse précédente est partie en boucle (répétition du même texte). Ne te répète pas : écris chaque idée une seule fois, "
    "reste COURT et termine le JSON proprement."
)


def next_max_tokens(current: int, cause: str) -> int:
    """The answer budget of the next call: lowered after a cut or looping answer (a bigger budget only lets the model
    loop longer), unchanged for any other cause."""
    if cause in TRUNCATION_CAUSES:
        return max(MIN_MAX_TOKENS, int(current * SHRINK_FACTOR))
    return current


def advice_for(cause: str) -> str:
    return {"json_coupe": CUT_ADVICE, "json_invalide": CUT_ADVICE, "repetition": LOOP_ADVICE}.get(cause, "")
