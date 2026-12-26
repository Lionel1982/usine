"""Tests of `usine start`: one process for the whole factory. Everything heavy is replaced by fakes (no server, no git, no icon)."""

import argparse
import sys
import types

import pytest

from usine import cli


class FakeFactory:
    def __init__(self, pid):
        self.nom_projet = pid
        self.state = {"ticket": None}

    def tickets(self):
        return [{"statut": "a_faire"}, {"statut": "a_valider"}, {"statut": "a_valider"}, {"statut": "fait"}]


class Recorder:
    def __init__(self):
        self.served = None
        self.loops = []
        self.tray = None
        self.watchers = []


def _settings(projects, tray=True):
    host = types.SimpleNamespace(tray=tray)
    web = types.SimpleNamespace(host="127.0.0.1", port=8765)
    plist = [types.SimpleNamespace(id=p, root="C:/x", settings={"repo": {"a": 1}}) for p in projects]
    return types.SimpleNamespace(projects=plist, web=web, host=host)


@pytest.fixture
def rig(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(cli, "_claim_machine", lambda s: object())
    monkeypatch.setattr(cli, "_repo_factory", lambda ns, pid: (None, FakeFactory(pid)))

    import usine.repo.loop as loop
    import usine.repo.relaunch as relaunch
    import usine.tray as tray_mod
    import usine.web as web

    monkeypatch.setattr(loop, "start_watchers", lambda f, stop: rec.watchers.append(f.nom_projet))
    monkeypatch.setattr(loop, "run_partage", lambda fs, when_empty, stop: (rec.loops.append([f.nom_projet for f in fs]), stop.wait(2)))
    monkeypatch.setattr(loop, "run", lambda f, ticket, once, when_empty, stop: (rec.loops.append([f.nom_projet]), stop.wait(2)))
    monkeypatch.setattr(relaunch, "when_empty", lambda *a, **k: None, raising=False)

    class FakeTray:
        def __init__(self, on_exit, status, dashboard_url, name):
            rec.tray = self
            self.on_exit, self.status, self.url, self.stopped = on_exit, status, dashboard_url, False

        def start(self):
            return True

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(tray_mod, "Tray", FakeTray)

    def fake_serve(settings, host, port, orchestrate, stop, restart=None):
        rec.served = {"host": host, "port": port, "orchestrate": orchestrate}
        rec.tray.on_exit() if rec.tray else stop.set()  # as if the user chose "Quitter" right away
        stop.wait(2)

    monkeypatch.setattr(web, "serve", fake_serve)
    monkeypatch.setattr("webbrowser.open", lambda url: None)
    return rec


def args(**kw):
    base = dict(home=None, host=None, port=None, no_browser=True, no_loop=False, no_orchestrator=False)
    base.update(kw)
    return argparse.Namespace(**base)


def run(monkeypatch, projects, **kw):
    monkeypatch.setattr(cli, "load", lambda home: _settings(projects, tray=kw.pop("tray", True)))
    try:
        cli.cmd_start(args(**kw))
    except SystemExit as e:  # "Quitter" ends the process with QUIT_REQUESTED; tests read the effects, not the exit
        assert e.code in (None, cli.QUIT_REQUESTED)


def test_one_shared_loop_handles_every_project(rig, monkeypatch):
    run(monkeypatch, ["studio", "regnes"])
    assert rig.loops == [["studio", "regnes"]] and rig.watchers == ["studio", "regnes"]


def test_dashboard_is_served_with_the_orchestrator(rig, monkeypatch):
    run(monkeypatch, ["studio"])
    assert rig.served == {"host": "127.0.0.1", "port": 8765, "orchestrate": True}


def test_icon_menu_view_opens_the_same_url_as_the_dashboard(rig, monkeypatch):
    run(monkeypatch, ["studio"])
    assert rig.tray.url == "http://127.0.0.1:8765"


def test_quit_from_the_icon_stops_the_loop_and_removes_the_icon(rig, monkeypatch):
    run(monkeypatch, ["studio", "regnes"])
    assert rig.tray.stopped is True


def test_status_line_shows_each_project_and_its_counts(rig, monkeypatch):
    run(monkeypatch, ["studio", "regnes"])
    line = rig.tray.status()
    assert "studio: idle (1 a_faire, 2 a_valider)" in line and "regnes: idle" in line and " | " in line


def test_no_loop_option_serves_only_the_dashboard(rig, monkeypatch):
    run(monkeypatch, ["studio", "regnes"], no_loop=True)
    assert rig.loops == [] and rig.served is not None and rig.tray.status() == "dashboard only"


def test_tray_can_be_disabled_by_configuration(rig, monkeypatch):
    rig.tray = None
    run(monkeypatch, ["studio"], tray=False)
    assert rig.tray is None and rig.served is not None


def test_a_second_start_stops_with_the_already_running_code(monkeypatch):
    monkeypatch.setattr(cli, "load", lambda home: _settings(["studio"]))

    def refuse(settings):
        sys.exit(cli.ALREADY_RUNNING)

    monkeypatch.setattr(cli, "_claim_machine", refuse)
    with pytest.raises(SystemExit) as e:
        cli.cmd_start(args())
    assert e.value.code == cli.ALREADY_RUNNING


def test_start_is_declared_on_the_command_line():
    with pytest.raises(SystemExit):  # --help exits 0; the point is that "start" parses
        cli.main(["start", "--help"])


def test_quit_from_the_icon_exits_with_the_code_that_stops_the_launcher(rig, monkeypatch):
    monkeypatch.setattr(cli, "load", lambda home: _settings(["studio"]))
    with pytest.raises(SystemExit) as e:
        cli.cmd_start(args())
    assert e.value.code == cli.QUIT_REQUESTED == 4


def test_the_loop_ending_by_itself_does_not_use_the_quit_code(rig, monkeypatch):
    """No icon, nobody asked to quit: the launcher must restart the factory, so the process must not exit with 4."""
    import usine.web as web

    monkeypatch.setattr(cli, "load", lambda home: _settings(["studio"], tray=False))
    monkeypatch.setattr(web, "serve", lambda settings, host, port, orchestrate, stop, restart=None: stop.set())
    cli.cmd_start(args())  # returns normally (exit code 0 for the launcher)


def test_restart_from_the_dashboard_exits_with_the_code_that_makes_the_launcher_start_again(rig, monkeypatch):
    import usine.web as web

    monkeypatch.setattr(cli, "load", lambda home: _settings(["studio"], tray=False))
    monkeypatch.setattr(web, "serve", lambda settings, host, port, orchestrate, stop, restart=None: restart())
    with pytest.raises(SystemExit) as e:
        cli.cmd_start(args())
    assert e.value.code == cli.RESTART_REQUESTED == 42
    assert cli.RESTART_REQUESTED != cli.QUIT_REQUESTED


def test_quit_wins_over_a_restart_asked_at_the_same_time(rig, monkeypatch):
    import usine.web as web

    monkeypatch.setattr(cli, "load", lambda home: _settings(["studio"], tray=False))

    def both(settings, host, port, orchestrate, stop, restart=None):
        restart()
        raise KeyboardInterrupt  # Ctrl+C in the same instant

    monkeypatch.setattr(web, "serve", both)
    with pytest.raises(SystemExit) as e:
        cli.cmd_start(args())
    assert e.value.code == cli.QUIT_REQUESTED
