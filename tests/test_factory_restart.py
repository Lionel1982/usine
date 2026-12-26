"""POST /api/factory/restart: asks the whole factory to stop and be started again by its launcher. Nothing is stopped without a
confirmation, and a dashboard started alone (no launcher to start it again) refuses."""

import pytest

from usine import web


def _api(restart):
    a = web.Api.__new__(web.Api)  # no real installation behind it: only the restart handling is exercised
    a.restart = restart
    return a


def test_without_confirmation_nothing_is_stopped_and_the_warning_is_returned():
    called = []
    r = _api(lambda: called.append(1)).factory_restart({})
    assert r["restarting"] is False and r["needs_confirmation"] is True and r["warning"]
    assert called == []


def test_a_dashboard_started_alone_refuses_to_restart():
    with pytest.raises(ValueError, match="usine.cmd"):
        _api(None).factory_restart({"confirm": True})


def test_with_confirmation_the_restart_is_requested_after_the_answer_was_sent(monkeypatch):
    timers = []

    class FakeTimer:
        def __init__(self, delay, fn, args=None):
            timers.append((delay, fn))

        def start(self):
            pass  # the timer is only recorded: the test fires it by hand

    monkeypatch.setattr("threading.Timer", FakeTimer)
    called = []
    r = _api(lambda: called.append(1)).factory_restart({"confirm": True, "force": True})
    assert r["restarting"] is True
    assert called == [] and timers and timers[0][0] > 0  # the answer goes out first, the stop follows
    timers[0][1]()
    assert called == [1]


def test_the_route_exists_as_a_post():
    assert any(m == "POST" and rx.match("/api/factory/restart") and name == "factory_restart" for m, rx, name in web.ROUTES)
