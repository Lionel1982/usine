"""Manual pause of a project's pipeline (18/12, the owner): file format, automatic resume, what the loop does, dashboard, API."""

import json
import threading
from datetime import datetime, timedelta

import pytest
from test_web import call, srv  # noqa: F401  (fixture)

from usine import overview_board as OB
from usine import pause as PM
from usine.repo import loop as LP


def test_pause_file_roundtrip_and_automatic_resume(tmp_path):
    assert PM.read(tmp_path) is None
    PM.request(tmp_path, "+30")
    d = PM.read(tmp_path)
    assert d and d["until"] and d["by"] == "the owner"
    later = (datetime.now() + timedelta(minutes=31)).timestamp()
    assert PM.read(tmp_path, now=later) is None  # the resume time passed: lifted by the first one who looks
    assert not (tmp_path / PM.NAME).exists()
    PM.request(tmp_path)  # manual resume only
    assert PM.read(tmp_path)["until"] is None
    assert PM.lift(tmp_path) and not PM.lift(tmp_path)


def test_unreadable_pause_file_still_pauses(tmp_path):
    (tmp_path / PM.NAME).write_text("{pas du json", encoding="utf-8")
    assert PM.read(tmp_path) == {}


def test_parse_until():
    now = datetime(2026, 12, 18, 10, 0, 0)
    assert PM.parse_until("manuel", now) is None and PM.parse_until("", now) is None
    assert PM.parse_until("+90", now) == "2026-12-18 11:30:00"
    assert PM.parse_until("19:00", now) == "2026-12-18 19:00:00"
    assert PM.parse_until("07:00", now) == "2026-12-19 07:00:00"  # already past today: tomorrow
    for bad in ("25:00", "+0", "n'importe quoi", "2020-01-01 10:00"):
        with pytest.raises(ValueError):
            PM.parse_until(bad, now)


def _projet(base, name):
    d = base / "repos" / name
    (d / "tickets").mkdir(parents=True)
    (d / "tickets" / "U1.json").write_text(json.dumps({"id": "U1", "titre": "Un", "statut": "a_faire"}), encoding="utf-8")
    return d


def test_dashboard_shows_the_manual_pause(tmp_path):
    d = _projet(tmp_path, "studio")
    assert OB.code_project(d)["paused"] is False
    PM.request(d, "+120")
    c = OB.code_project(d)
    assert c["paused"] and c["pause"]["manual"] and c["pause"]["until_txt"] and not c["pause"]["bench"]
    assert OB.bench_pause(tmp_path) is None  # not the model bench


class Stub:
    """Just what the shared loop touches of a Factory."""

    def __init__(self, home, nom):
        self.home, self.nom_projet, self.state, self.phases, self.gpu = home, nom, {}, [], 0

    def phase(self, p, **k):
        self.state["phase"] = p
        self.phases.append(p)

    def liberer_gpu(self):
        self.gpu += 1

    def recharger(self):
        pass

    def tickets(self):
        return [{"id": f"{self.nom_projet}1", "statut": "a_faire"}]

    def pret(self, t, L):
        return True

    def discord(self, *a, **k):
        pass


def test_shared_loop_skips_only_the_paused_project(tmp_path, monkeypatch):
    a, b = Stub(tmp_path / "a", "A"), Stub(tmp_path / "b", "B")
    a.home.mkdir()
    b.home.mkdir()
    PM.request(a.home)
    stop, taken = threading.Event(), []
    monkeypatch.setattr(LP, "reprendre", lambda f: None)
    monkeypatch.setattr(LP, "vider_memoire", lambda f: None)
    monkeypatch.setattr(LP, "_traiter", lambda f, t, L: (taken.append((f.nom_projet, t["id"])), stop.set()))
    LP.run_partage([a, b], when_empty=None, stop=stop)
    assert taken == [("B", "B1")]
    assert a.phases[0] == "en pause (demandée)" and a.gpu == 1
    assert not any(p.startswith("attente (une seule") for p in a.phases)  # B's turn does not rewrite A's phase


def test_shared_loop_takes_nothing_when_all_paused(tmp_path, monkeypatch):
    a, b = Stub(tmp_path / "a", "A"), Stub(tmp_path / "b", "B")
    for s in (a, b):
        s.home.mkdir()
        PM.request(s.home)
    stop, taken = threading.Event(), []
    monkeypatch.setattr(LP, "reprendre", lambda f: None)
    monkeypatch.setattr(LP, "_traiter", lambda f, t, L: taken.append(t["id"]))
    stop.wait = lambda t=None: stop.set()  # one round only
    LP.run_partage([a, b], when_empty=lambda *x: pytest.fail("the writer must not run"), stop=stop)
    assert taken == [] and a.phases[0] == "en pause (demandée)"


def test_api_pause_and_resume(srv, tmp_path):  # noqa: F811
    u, base = srv
    for n in ("studio", "regnes"):
        _projet(u.settings.home, n)
    r = call(base, "/api/code/studio/pause", {"until": "+60"})
    assert r["studio"]["until"] and "regnes" not in r
    assert not (u.settings.home / "repos" / "regnes" / PM.NAME).exists()
    r = call(base, "/api/pause", {})
    assert r["studio"]["until"] is None and r["regnes"]["manual"]  # everyone, manual resume
    ov = call(base, "/api/overview")
    assert all(c["paused"] for c in ov["code"])
    r = call(base, "/api/code/regnes/reprise", {})
    assert r["regnes"] is None and PM.read(u.settings.home / "repos" / "studio")
    assert call(base, "/api/reprise", {}) == {"studio": None, "regnes": None}
    with pytest.raises(AssertionError, match="400"):
        call(base, "/api/pause", {"until": "pas une heure"})
    with pytest.raises(AssertionError, match="404"):
        call(base, "/api/code/nope/pause", {})
