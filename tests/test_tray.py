"""Tests of usine.tray: menu content, tooltip limits, what Exit and a failing status do. No Windows desktop needed."""

from usine import tray as T


class FakeWin:
    """Stands in for the Windows layer: records calls, never opens anything."""

    def __init__(self, fail=False):
        self.closed = 0
        self.ran = 0
        self.fail = fail

    def run(self, tray):
        self.ran += 1
        if self.fail:
            raise RuntimeError("no desktop")
        tray.started = True
        tray._done.set()

    def post_close(self):
        self.closed += 1


def test_menu_has_status_dashboard_and_exit_last():
    items = T.menu_items("R26 developer", "http://127.0.0.1:8765")
    assert [i.ident for i in items] == [T.ID_STATUS, T.ID_DASHBOARD, T.ID_EXIT]
    assert items[0].enabled is False and items[0].label == "R26 developer"
    assert items[-1].label == T.LABEL_QUIT == "Quitter" and items[-1].enabled and items[1].label == T.LABEL_VIEW == "Voir"


def test_menu_without_dashboard_has_no_dashboard_entry():
    assert [i.ident for i in T.menu_items("x", None)] == [T.ID_STATUS, T.ID_EXIT]


def test_empty_status_still_shows_a_line():
    assert T.menu_items("", None)[0].label == "running"


def test_tooltip_fits_windows_limit():
    assert T.tooltip("ok") == "Usine - ok"
    long = T.tooltip("x" * 500)
    assert len(long) <= T.TIP_MAX and long.endswith("…")
    assert T.tooltip("") == "Usine"


def test_exit_calls_on_exit_then_closes_the_icon():
    calls = []
    w = FakeWin()
    t = T.Tray(on_exit=lambda: calls.append("exit"), win32=w)
    t.handle(T.ID_EXIT)
    assert calls == ["exit"] and w.closed == 1


def test_icon_is_removed_even_if_on_exit_raises():
    w = FakeWin()
    t = T.Tray(on_exit=lambda: (_ for _ in ()).throw(RuntimeError("boom")), win32=w)
    try:
        t.handle(T.ID_EXIT)
    except RuntimeError:
        pass
    assert w.closed == 1


def test_dashboard_click_opens_the_url(monkeypatch):
    opened = []
    monkeypatch.setattr(T.webbrowser, "open", lambda url: opened.append(url))
    T.Tray(on_exit=lambda: None, dashboard_url="http://127.0.0.1:8765", win32=FakeWin()).handle(T.ID_DASHBOARD)
    assert opened == ["http://127.0.0.1:8765"]


def test_dashboard_click_without_url_does_nothing(monkeypatch):
    opened = []
    monkeypatch.setattr(T.webbrowser, "open", lambda url: opened.append(url))
    T.Tray(on_exit=lambda: None, win32=FakeWin()).handle(T.ID_DASHBOARD)
    assert opened == []


def test_failing_status_never_takes_the_icon_down():
    t = T.Tray(on_exit=lambda: None, status=lambda: 1 / 0, win32=FakeWin())
    assert "status unavailable" in t.current_status()


def test_start_reports_true_when_the_icon_is_up():
    w = FakeWin()
    t = T.Tray(on_exit=lambda: None, win32=w)
    assert t.start() is True and w.ran == 1


def test_start_reports_false_when_there_is_no_desktop():
    t = T.Tray(on_exit=lambda: None, win32=FakeWin(fail=True))
    assert t.start() is False


def test_start_twice_does_not_create_two_icons():
    w = FakeWin()
    t = T.Tray(on_exit=lambda: None, win32=w)
    t.start()
    assert t.start() is False and w.ran == 1
