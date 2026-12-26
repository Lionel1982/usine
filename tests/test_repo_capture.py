"""Lot H: test_lot3.py translated, the REAL Playwright capture with the installed Chrome (regressions on purpose: blank page,
JS error, missing text). Runs where a node_modules with playwright exists (USINE_TEST_NODE_MODULES, default: the Studio's);
skipped elsewhere."""

import os
import shutil
import subprocess

import pytest

from usine.repo import roles as RO
from usine.repo.factory import Factory

NM = os.environ.get("USINE_TEST_NODE_MODULES", r"<WORKDIR>\node_modules")
pytestmark = pytest.mark.skipif(
    not (shutil.which("node") and os.path.isdir(os.path.join(NM, "playwright"))), reason="node + playwright not available here"
)

PAGES = {
    "bonne.html": "<html><body style='background:#111;color:#eee'><h1>Backlog du Studio</h1><button>Valider</button></body></html>",
    "vide.html": "<html><body style='background:#fff'></body></html>",
    "erreur.html": "<html><body><h1>Backlog du Studio</h1><script>indefini.appel()</script></body></html>",
}


@pytest.fixture
def copie(tmp_path):
    d = tmp_path / "copie"
    (d / "web").mkdir(parents=True)
    for n, c in PAGES.items():
        (d / "web" / n).write_text(c, encoding="utf-8")
    if os.name == "nt":
        made = subprocess.run(f'cmd /c mklink /J "{d / "node_modules"}" "{NM}"', shell=True, capture_output=True, text=True)
        if made.returncode != 0:
            pytest.skip(f"node_modules junction is not available here: {(made.stderr or made.stdout).strip()[:300]}")
    else:
        os.symlink(NM, d / "node_modules")
    f = Factory(tmp_path / "root", tmp_path / "home", {})
    yield f, str(d)
    if os.name == "nt":
        os.rmdir(d / "node_modules")  # the junction only, never the target


def cap(f, d, page, textes, k=1):
    t = {"id": "U01", "fichiers": ["web/" + page], "capture": {"page": "web/" + page, "textes": textes}}
    return RO.capture_ecran(f, t, d, k)


def test_real_capture_good_page(copie):
    f, d = copie
    ok, pb, rem, png = cap(f, d, "bonne.html", ["Backlog du Studio", "Valider"])
    assert ok, pb
    assert png and os.path.exists(png)
    assert not os.path.exists(os.path.join(d, ".usine-capture.mjs"))  # the script never stays in the working copy


def test_real_capture_regressions(copie):
    f, d = copie
    ok, pb, _, _ = cap(f, d, "erreur.html", ["Backlog du Studio"], 2)
    assert not ok and "JavaScript" in pb
    ok, pb, _, _ = cap(f, d, "bonne.html", ["Refuser"], 3)
    assert not ok and "Refuser" in pb
    pytest.importorskip("PIL")
    ok, pb, _, _ = cap(f, d, "vide.html", [], 4)
    assert not ok and "vide" in pb
