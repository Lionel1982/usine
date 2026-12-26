import json
import time
from datetime import datetime

from usine import overview_board as OB


def _w(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _home(tmp_path):
    d = tmp_path / "repos" / "studio"
    T = {
        "U1": {"id": "U1", "titre": "Un", "statut": "fait", "essais": 1, "duree_active_s": 600},
        "U2": {"id": "U2", "titre": "Deux", "statut": "a_valider", "integre": True, "essais": 3, "duree_active_s": 1200},
        "U3": {"id": "U3", "titre": "Trois", "statut": "a_faire", "essais": 2, "fichiers": ["server.js"]},
        "U4": {"id": "U4", "titre": "Quatre", "statut": "a_faire", "apres": ["U2"], "priorite": 1},
        "U5": {"id": "U5", "titre": "Cinq", "statut": "a_faire", "apres": ["U9"]},
        "U6": {"id": "U6", "titre": "Six", "statut": "bloque", "raison_blocage": "budget"},
    }
    for t in T.values():
        _w(d / "tickets" / f"{t['id']}.json", t)
    _w(d / "etat.json", {"ticket": "U3", "phase": "contrôles", "essai": 2, "phase_ts": time.time() - 120})
    today = datetime.now().strftime("%Y-%m-%d")
    J = [
        {"ticket": "U1", "statut": "a_valider", "t": f"{today} 08:00:00"},
        {"ticket": "U1", "statut": "fait", "validation": "tableau de bord", "par": "the owner", "t": f"{today} 09:00:00"},
        {"ticket": "U2", "essai": 3, "etape": "dev", "modele": "gpt-oss:20b", "t": f"{today} 09:10:00"},
        {"ticket": "U2", "essai": 3, "etape": "controles", "ok": True, "t": f"{today} 09:11:00"},
        {"ticket": "U2", "statut": "a_valider", "t": f"{today} 09:20:00"},
        {"ticket": "U6", "statut": "bloque", "t": f"{today} 09:30:00"},
        {"ticket": "U3", "etape": "architecte", "t": f"{today} 10:00:00"},
        {"ticket": "U3", "essai": 1, "etape": "dev", "modele": "qwen3-coder:30b", "t": f"{today} 10:05:00"},
        {"ticket": "U3", "essai": 1, "etape": "progres", "jetons_essai": 5000, "t": f"{today} 10:06:00"},
        {"etape": "ancien", "t": "2020-01-01 00:00:00", "ticket": "U1", "statut": "a_valider"},
    ]
    (d / "journal.jsonl").write_text("\n".join(json.dumps(x) for x in J) + "\nnot json\n", encoding="utf-8")
    return tmp_path / "repos"


def test_current_next_and_numbers(tmp_path):
    [c] = OB.code_projects(_home(tmp_path))
    assert c["current"]["id"] == "U3" and c["current"]["titre"] == "Trois" and c["current"]["essai"] == 2
    assert c["current"]["debut"].endswith("10:00:00") and 100 <= c["current"]["phase_depuis_s"] <= 200
    assert [t["id"] for t in c["next"]] == ["U4"]  # U3 is running, U5 waits for an unknown ticket
    s = c["stats"]
    assert s["livres_aujourdhui"] == 2 and s["livres_7j"] == 2 and s["bloques_7j"] == 1 and s["valides_7j"] == 1
    assert s["reussite_7j"] == 67
    assert s["essais_moyens"] == 2.0 and s["duree_moyenne_min"] == 15
    assert s["jetons_aujourdhui"] == 5000 and s["essais_aujourdhui"] == 2
    assert {m["modele"]: m["reussis"] for m in s["modeles_7j"]} == {"gpt-oss:20b": 1, "qwen3-coder:30b": 0}
    assert c["a_valider"] == ["U2"] and c["bloques"][0]["raison"] == "budget"
    assert [t["id"] for t in c["derniers"]] == ["U2", "U1"]


def test_missing_or_broken_files_do_not_fail(tmp_path):
    d = tmp_path / "repos" / "vide"
    (d / "tickets").mkdir(parents=True)
    (d / "tickets" / "U1.json").write_text("{cassé", encoding="utf-8")
    [c] = OB.code_projects(tmp_path / "repos")
    assert c["current"] is None and c["next"] == [] and c["stats"]["reussite_7j"] is None
    assert OB.code_projects(tmp_path / "absent") == []


def test_gpu_reader_never_raises(monkeypatch):
    OB._cache.pop("gpu", None)
    monkeypatch.setattr(OB.shutil, "which", lambda _: None)
    g = OB.gpu()
    assert g["card"] is None and isinstance(g["models"], list)


def test_program_memory_never_exceeds_the_card():
    """16/12: « Edge 248 Go » on a 16 GB card."""
    rows = [
        {"name": "Edge", "kind": "app", "vram_mb": 247565, "util": 2.0},
        {"name": "Ollama", "kind": "model", "vram_mb": 14186, "util": 94.0},
        {"name": "Windows (affichage)", "kind": "system", "vram_mb": 3000, "util": 4.0},
        {"name": "Autre", "kind": "app", "vram_mb": 1000, "util": 0.0},
    ]
    out = {p["name"]: p["vram_mb"] for p in OB.fit_to_card(rows, 15742)}
    assert out["Edge"] == 0 and out["Ollama"] == 14186
    assert sum(out.values()) <= 15742 and out["Windows (affichage)"] > out["Autre"] > 0
    assert OB.fit_to_card(rows, None) == rows
