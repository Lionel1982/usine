"""The dashboard ships a French/English chrome catalogue and a persistent language switch."""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src" / "usine" / "static"


def test_static_index_loads_the_language_catalogue_and_switch():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="lang-toggle"' in html
    assert "/static/i18n.js?v=" in html
    assert "/static/app.js?v=" in html
    i18n = (STATIC / "i18n.js").read_text(encoding="utf-8")
    assert '"Vue d\'ensemble": "Overview"' in i18n
    assert '"Nouvelle demande": "New request"' in i18n
    assert 'localStorage' in i18n


def test_dynamic_views_are_translated_after_render_and_in_the_request_dialog():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'UsineI18n?.apply(document.getElementById("main"))' in app
    assert "UsineI18n?.apply(dlg)" in app
    assert 'window.UsineI18n?.translate(text)' in app

def test_incoming_photos_texts_are_translated_and_rendered():
    i18n = (STATIC / "i18n.js").read_text(encoding="utf-8")
    for fr, en in (
        ("Pourquoi cette photo est importante ?", "Why does this photo matter?"),
        ("Rapide (one shot)", "Fast (one shot)"),
        ("Analyse approfondie", "Deep analysis"),
        ("Tous les personnages", "All characters"),
        ("Personnages en particulier", "Particular characters"),
        ("Décor / arrière-plan à reprendre", "Setting / background to reuse"),
        ("Animal", "Animal"),
        ("Objet(s)", "Object(s)"),
        ("Autre", "Other"),
        ("Fichiers entrants", "Incoming files"),
    ):
        assert f'"{fr}": "{en}"' in i18n
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "incoming_files" in app and "incoming-focus-" in app and "incoming-mode-" in app
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="incoming-files"' in html
