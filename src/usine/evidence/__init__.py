"""Model evidence: how well each model does each role, from local measurements and from published claims.

Two kinds of success are kept apart and never mixed:
- call succeeded : the model answered (what the call journal records);
- work succeeded : the result was accepted (a plan passed review, a ticket was delivered, a bench test passed).

Sources are kept apart too: local_bench, local_production, claim. A claim carries its harness and whether it is
vendor-reported or independent. Comparing a claim with a local result is the point of this module.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

Source = Literal["local_bench", "local_production", "claim"]
MIN_SAMPLE = 20  # below this a local result is shown as a low sample, never as a ranking
Z95 = 1.959963984540054


def wilson_interval(successes: int, trials: int, z: float = Z95) -> tuple[float, float]:
    """95 % Wilson score interval for a success rate. (0, 1) when there are no trials."""
    if trials <= 0:
        return 0.0, 1.0
    if not 0 <= successes <= trials:
        raise ValueError("successes must be between 0 and trials")
    p = successes / trials
    denom = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / denom
    half = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True)
class Result:
    model: str
    role: str
    source: Source
    successes: int
    trials: int
    harness: str = ""  # tool used to measure (for a claim: the evaluation harness)
    reported_by: str = ""  # claims only: "vendor" or "independent"
    note: str = ""
    median_s: float | None = None  # median duration of one trial, in seconds (local bench only; None = not measured)
    tokens_s: float | None = None  # median generation speed, tokens per second (local bench only)

    @property
    def rate(self) -> float:
        return self.successes / self.trials if self.trials else 0.0

    @property
    def interval(self) -> tuple[float, float]:
        return wilson_interval(self.successes, self.trials)

    @property
    def low_sample(self) -> bool:
        return self.source != "claim" and self.trials < MIN_SAMPLE


@dataclass
class Comparison:
    """What the components screen shows for one role."""

    role: str
    selected: str
    selected_local: Result | None
    best_local: Result | None
    best_claim: Result | None
    best_claim_local: Result | None  # what the best-claimed model scored here, None = never measured here
    incongruities: list[str] = field(default_factory=list)


def _weighted(a: float | None, na: int, b: float | None, nb: int) -> float | None:
    """Mean of two measures weighted by their number of trials; a missing one is ignored (None when both are missing)."""
    if a is None:
        return b
    if b is None:
        return a
    return (a * na + b * nb) / (na + nb) if na + nb else None


def _local(results: list[Result], role: str) -> dict[str, Result]:
    """One local result per model: bench and production are merged by summing trials."""
    merged: dict[str, Result] = {}
    for r in results:
        if r.role != role or r.source == "claim":
            continue
        prev = merged.get(r.model)
        merged[r.model] = (
            r
            if prev is None
            else Result(
                r.model, role, "local_bench", prev.successes + r.successes, prev.trials + r.trials, note="bench + production",
                median_s=_weighted(prev.median_s, prev.trials, r.median_s, r.trials),
                tokens_s=_weighted(prev.tokens_s, prev.trials, r.tokens_s, r.trials),
            )
        )
    return merged


def _distinguishable(a: Result, b: Result) -> bool:
    """True when a is clearly better than b: the intervals do not overlap."""
    return a.interval[0] > b.interval[1]


def _probably_better(a: Result, b: Result) -> bool:
    """True when a is probably better than b: the intervals overlap slightly, but the lower bound of a is above the rate of b
    and the rate of a is above the upper bound of b minus the overlap tolerance (5 points)."""
    return a.interval[0] > b.rate and a.rate > b.interval[1] - 0.05


def compare(results: list[Result], role: str, selected: str) -> Comparison:
    local = _local(results, role)
    claims = [r for r in results if r.role == role and r.source == "claim" and r.trials]
    best_local = max(local.values(), key=lambda r: (r.interval[0], r.trials), default=None)
    best_claim = max(claims, key=lambda r: r.rate, default=None)
    sel = local.get(selected)
    cmp = Comparison(role, selected, sel, best_local, best_claim, local.get(best_claim.model) if best_claim else None)
    if sel is None:
        cmp.incongruities.append(f"selected model {selected!r} has no local measurement for role {role!r}")
    elif best_local and best_local.model != selected and (_distinguishable(best_local, sel) or _probably_better(best_local, sel)):
        clear = "clearly" if _distinguishable(best_local, sel) else "probably"
        cmp.incongruities.append(
            f"{best_local.model!r} {clear} beats the selected {selected!r} locally "
            f"({best_local.rate:.0%} of {best_local.trials} against {sel.rate:.0%} of {sel.trials})"
        )
    if best_claim and best_claim.model != selected:
        if cmp.best_claim_local is None:
            cmp.incongruities.append(f"{best_claim.model!r} is claimed best ({best_claim.rate:.0%}, {best_claim.reported_by or 'unknown source'}) but was never measured here: re-bench")
        elif sel and _distinguishable(cmp.best_claim_local, sel):
            cmp.incongruities.append(f"{best_claim.model!r} is claimed best and also beats the selected model locally")
    if best_local and best_local.low_sample and best_local.model != selected:
        cmp.incongruities.append(f"best local result for {best_local.model!r} rests on only {best_local.trials} trials: re-bench before switching")
    return cmp


def top_two(results: list[Result], role: str) -> dict[str, list[Result]]:
    """The two best per column, 'local' and 'claims', for the per-model and per-component pages."""
    local = sorted(_local(results, role).values(), key=lambda r: (r.interval[0], r.trials), reverse=True)
    claims = sorted((r for r in results if r.role == role and r.source == "claim" and r.trials), key=lambda r: r.rate, reverse=True)
    return {"local": local[:2], "claims": claims[:2]}
