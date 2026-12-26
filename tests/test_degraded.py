"""External review point B: a secondary feature that fails is logged, counted, visible and retried, never silently ignored."""
from __future__ import annotations

import logging

from usine import degraded


def setup_function(_):
    degraded.reset()


def test_failure_is_recorded_logged_with_traceback_and_cleared_on_recovery(caplog):
    with caplog.at_level(logging.WARNING, logger="usine.degraded"):
        try:
            raise RuntimeError("binding broke")
        except RuntimeError as e:
            degraded.failed("capability_engine.bind", e)
            degraded.failed("capability_engine.bind", e)
    rows = degraded.snapshot()
    assert [r["feature"] for r in rows] == ["capability_engine.bind"] and rows[0]["count"] == 2
    assert "binding broke" in rows[0]["error"]
    assert len([r for r in caplog.records if r.name == "usine.degraded"]) == 1  # first time only, not every time
    assert caplog.records[0].exc_info is not None
    degraded.recovered("capability_engine.bind")
    assert degraded.snapshot() == []


def test_a_registered_retry_runs_when_due_and_clears_the_state_when_it_works():
    calls = []
    degraded.failed("x", RuntimeError("no"))
    degraded.register_retry("x", lambda: calls.append(1))
    assert degraded.retry_due() == []  # just failed: not due yet
    assert degraded.retry_due(now=10**12) == ["x"] and calls == [1]
    assert degraded.snapshot() == []


def test_a_retry_that_still_fails_keeps_the_feature_degraded():
    degraded.failed("y", RuntimeError("no"))

    def boom():
        raise OSError("still down")

    degraded.register_retry("y", boom)
    degraded.retry_due(now=10**12)
    rows = degraded.snapshot()
    assert rows and rows[0]["count"] == 2 and "still down" in rows[0]["error"]


def test_the_reporter_never_raises():
    degraded.failed("z", None, "")  # no exception, no detail
    assert degraded.snapshot()[0]["feature"] == "z"
