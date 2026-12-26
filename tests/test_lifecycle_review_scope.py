"""A control run before packaging examines every file of the delivery (params.wide), and carries that to its experts and verdict."""

from __future__ import annotations

from usine import review


def test_opinion_steps_carry_wide_to_experts_and_verdict():
    steps = review._opinion_steps("t", ["p"], [{"name": "A", "looks_at": "x"}, {"name": "B", "looks_at": "y"}], 1, wide=True)
    assert len(steps) == 3
    assert all(s["params"].get("wide") is True for s in steps)
    assert steps[-1]["capability"] == review.VERDICT


def test_opinion_steps_without_extra_unchanged():
    steps = review._opinion_steps("t", ["p"], [{"name": "A", "looks_at": "x"}], 1)
    assert all("wide" not in s["params"] for s in steps)
