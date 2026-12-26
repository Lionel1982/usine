"""12/12 (Règnes, second project): what was written for the Studio only is a setting (ticket prefix, test paths,
forbidden files, build check), and several projects share the machine's single loop in turn."""

import threading
import types

from usine import cli
from usine.repo import loop as LP
from usine.repo.factory import Factory


def fac(tmp_path, name="studio", **conf):
    root = tmp_path / ("root_" + name)
    root.mkdir(exist_ok=True)
    return Factory(root, tmp_path / "repos" / name, conf)


def test_studio_defaults_unchanged(tmp_path):
    f = fac(tmp_path)
    assert f.nouvel_id() == "U01"
    assert f.est_test("tests/u14_onglet.mjs") and f.est_test("projets/anim/test_fl2v.py")
    assert not f.est_test("regnes/tests/x.mjs")
    assert f.interdit("package.json") and f.interdit("agents/usine/x.md") and not f.interdit("src/App.jsx")
    assert "vite build" in f.controle_build("U07", ["src/App.jsx"])[0] and "usine-build-u07" in f.controle_build("U07", ["src/App.jsx"])[0]
    assert f.controle_build("U07", ["projets/x.py"]) == []


def test_regnes_settings(tmp_path):
    f = fac(
        tmp_path,
        "regnes",
        prefixe_ticket="R",
        test_motif=r"regnes/tests/[\w-]+\.mjs",
        fichiers_interdits=r"^(dist/|\.git)|package(-lock)?\.json$",
        controle_build="",
    )
    f.new_ticket({"id": "R03", "titre": "x"})
    f.new_ticket({"id": "U40", "titre": "intrus"})  # another prefix never counts
    assert f.num_max() == 3 and f.nouvel_id() == "R04"
    assert f.est_test("regnes/tests/rituels.mjs") and not f.est_test("tests/rituels.mjs")
    assert f.interdit("regnes/package.json") and f.interdit("dist/index.html") and not f.interdit("agents/x.md")
    assert f.controle_build("R04", ["src/App.jsx"]) == []


def test_shared_projects_from_settings():
    P = lambda i, root, part: types.SimpleNamespace(id=i, root=root, settings={"repo": {"boucle_partagee": part}})  # noqa: E731
    s = types.SimpleNamespace(
        projects=[P("studio", "C:/s", False), P("regnes", "C:/r", True), P("vieux", None, True), P("bd", "C:/b", False)]
    )
    assert cli._projets_partages(s, "studio") == ["regnes"]
    assert cli._projets_partages(s, "regnes") == []


def test_shared_loop_takes_turns(tmp_path, monkeypatch):
    a, b = fac(tmp_path, "studio"), fac(tmp_path, "regnes", prefixe_ticket="R")
    for f, ids in ((a, ["U01", "U02", "U03"]), (b, ["R01", "R02"])):
        for i in ids:
            f.new_ticket({"id": i, "titre": i, "statut": "a_faire", "essais": 0})
    monkeypatch.setattr(Factory, "pret", lambda self, t, L: t.get("statut") == "a_faire")
    monkeypatch.setattr(Factory, "recharger", lambda self: None)
    fait: list[str] = []
    stop = threading.Event()

    def traiter(f, t, L):
        fait.append(t["id"])
        t["statut"] = "fait"
        f.sauver(t)
        if len(fait) == 5:
            stop.set()

    monkeypatch.setattr(LP, "traiter", traiter)
    monkeypatch.setattr(LP, "reprendre", lambda f: None)
    LP.run_partage([a, b], when_empty=lambda f, L: False, stop=stop)
    assert fait == ["U01", "R01", "U02", "R02", "U03"]


def test_shared_loop_pauses_all_when_one_home_has_pause(tmp_path, monkeypatch):
    a, b = fac(tmp_path, "studio"), fac(tmp_path, "regnes", prefixe_ticket="R")
    b.new_ticket({"id": "R01", "titre": "x", "statut": "a_faire", "essais": 0})
    (a.home / "PAUSE").write_text("banc")
    monkeypatch.setattr(Factory, "liberer_gpu", lambda self: None)
    stop = threading.Event()
    monkeypatch.setattr(LP, "traiter", lambda f, t, L: (_ for _ in ()).throw(AssertionError("no work during a pause")))
    monkeypatch.setattr(LP, "reprendre", lambda f: None)
    th = threading.Thread(target=LP.run_partage, args=([a, b],), kwargs={"stop": stop})
    th.start()
    th.join(0.5)
    stop.set()
    th.join(5)
    assert b.state.get("phase") in ("en pause (banc)", "arrêt")


def test_shared_loop_follows_priority_and_owners_order(tmp_path, monkeypatch):
    """14/12: priority 0 then lower numbers first across projects; inside a project, the order set on the dashboard"""
    from usine.repo import ordre as ORD

    a, b = fac(tmp_path, "studio"), fac(tmp_path, "regnes", prefixe_ticket="R")
    for f, tks in ((a, [("U01", 2), ("U02", 2), ("U03", 1)]), (b, [("R01", 0), ("R02", 3)])):
        for i, p in tks:
            f.new_ticket({"id": i, "titre": i, "statut": "a_faire", "essais": 0, "priorite": p})
    ORD.ecrire(a.home, ["U02"])
    monkeypatch.setattr(Factory, "pret", lambda self, t, L: t.get("statut") == "a_faire")
    monkeypatch.setattr(Factory, "recharger", lambda self: None)
    fait: list[str] = []
    stop = threading.Event()

    def traiter(f, t, L):
        fait.append(t["id"])
        t["statut"] = "fait"
        f.sauver(t)
        if len(fait) == 5:
            stop.set()

    monkeypatch.setattr(LP, "traiter", traiter)
    monkeypatch.setattr(LP, "reprendre", lambda f: None)
    LP.run_partage([a, b], when_empty=lambda f, L: False, stop=stop)
    # R01 (priority 0) first; then studio's head U02 (placed first by the owner, priority 2) beats R02 (3); then U03, U01
    assert fait == ["R01", "U02", "U03", "U01", "R02"]
