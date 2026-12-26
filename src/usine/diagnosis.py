"""Diagnose a failure before trying again (23/12, Opus 5.6 analysis; the owner: "l'usine essaie autre chose sans diagnostic").

After a failed attempt the factory used to do one thing whatever happened: change the orchestration pattern (attempts.begin_retry).
That fits a plan that was wrong. It does not fit a card taken by the Studio, a model missing from Ollama, a project without root
folder, a budget spent or a delivery refused for an uninspected file: changing the pattern for those only wastes the attempt, and
an infrastructure outage then looks like a failure of the method.

`diagnose` reads the failure messages (what the engine already collects) and names the probable cause and the remedy that fits.
It is deliberately a short table of evidence-based rules, not a model call: it is instant, testable, and it says "unknown" when
it does not know (then the old behaviour applies). `choose_pattern` never replays a pattern already tried for this ticket.
"""

from __future__ import annotations

import re
from typing import Any

# (cause, remedy, change_pattern, patterns of the evidence in the failure text). First match wins: most specific first.
RULES: list[tuple[str, str, bool, str]] = [
    ("budget", "stop_retry", False, r"budget (temporel|gpu|de )|budget .{0,20}(epuis|exceeded|spent)|nombre maximal|maximum number of"),
    ("config", "fix_config", False,
     r"not configured with a root folder|is not configured|model .{0,60}not found|absent d.ollama|not pulled|no such component|unknown model"),
    ("packaging", "inspect_then_package", False, r"delivery blocked|lack an accepted quality control|uninspect|non inspect"),
    ("infra", "retry_same_later", False,
     r"gpu r.{0,3}serv|file comfyui|comfyui occup|did not answer within|timed out|timeout|connection (refused|reset|aborted)|"
     r"urlopen error|watchdog|out of time in comfyui|ollama http 5|carte occup"),
    ("model_output", "retry_other_model", False,
     r"valid json|invalid json|json invalide|could not parse|truncated|empty file returned|empty (png|image|file)|returned nothing|schema"),
    ("plan", "replan_other_pattern", True,
     r"plan was rejected|rejected by the decomposition|could not produce an executable plan|depends_on|unknown task|valid split|"
     r"missing items|decomposer could not|references? .{0,30}attachment|\{attachment|file not found: \{|prompt is required|keyerror: .project."),
]
UNKNOWN = ("unknown", "replan_other_pattern", True)

REMEDY_TEXT = {
    "stop_retry": "the budget is spent: do not retry, report it",
    "fix_config": "a setting or a model is missing: retrying or changing the method cannot help, repair the setting first",
    "inspect_then_package": "quality control is missing or was not accepted: inspect files never inspected; for already inspected files, fix the defects reported by the review, then retry packaging",
    "retry_same_later": "the machine was not available (card, Ollama, timeout): same plan again when it is free, not a new method",
    "retry_other_model": "the model answered badly: same plan, another model for the failed step",
    "replan_other_pattern": "the plan itself was refused or wrong: plan again with a different pattern and the reason",
}


def diagnose(failures: list[str] | str) -> dict[str, Any]:
    """{cause, remedy, change_pattern, evidence, advice} from the failure messages."""
    text = failures if isinstance(failures, str) else "\n".join(str(x) for x in failures)
    low = text.lower()
    for cause, remedy, change, rx in RULES:
        m = re.search(rx, low)
        if m:
            return {"cause": cause, "remedy": remedy, "change_pattern": change, "evidence": low[max(0, m.start() - 40): m.end() + 60].strip(),
                    "advice": REMEDY_TEXT[remedy]}
    cause, remedy, change = UNKNOWN
    return {"cause": cause, "remedy": remedy, "change_pattern": change, "evidence": low[:100].strip(), "advice": REMEDY_TEXT[remedy]}


def choose_pattern(previous: str, tried: list[str], all_patterns: list[str]) -> str:
    """A pattern that differs from the current one and has not already failed on this ticket (supervisor first, as before)."""
    fresh = [p for p in all_patterns if p != previous and p not in tried]
    if "supervisor" in fresh:
        return "supervisor"
    if fresh:
        return fresh[0]
    others = [p for p in all_patterns if p != previous]
    return others[0] if others else previous
