from usine import version


def test_entries_and_label(tmp_path):
    (tmp_path / "20261224-1000-a.md").write_text("# Premier\nDate: 2026-12-24\nThread: T\n", encoding="utf-8")
    (tmp_path / "20261224-1100-b.md").write_text("# Second\n", encoding="utf-8")
    snap = version.snapshot(tmp_path)
    assert snap["label"] == "v26.12.24-1100"
    assert snap["last"][0]["title"] == "Second"
    assert snap["last"][1]["thread"] == "T"


def test_current_reports_pending(monkeypatch):
    monkeypatch.setattr(version, "LOADED", {"n": 0, "label": "v0", "ids": [], "last": []})
    monkeypatch.setattr(version, "_cache", (0.0, {}))
    cur = version.current()
    assert cur["loaded"] == "v0" and cur["disk"] != "v1.0" and cur["pending"]


def test_real_journal_has_entry():
    assert version.LOADED["n"] >= 1


def test_stable_and_unique_versions():
    entries = version.read_entries()
    labels = [e["version"] for e in entries]
    assert len(labels) == len(set(labels)), "deux correctifs ont le même horodatage : changer l'heure du nom de fichier"
    assert all(lb.startswith("v") and "-" in lb for lb in labels)


def test_index_html_servi_avec_empreinte_des_fichiers_statiques():
    """Le ?v= de index.html suit le contenu : un app.js modifie n'est jamais masque par le cache d'un an (24/12)."""
    import hashlib
    import re
    from importlib import resources

    from usine.web import _stamp_assets

    html = (resources.files("usine") / "static" / "index.html").read_bytes()
    out = _stamp_assets(html).decode()
    for name in ("app.js", "app.css"):
        body = (resources.files("usine") / "static" / name).read_bytes()
        assert f"/static/{name}?v={hashlib.sha1(body).hexdigest()[:10]}" in out
    assert not re.search(r"statuts-reussite", out)
