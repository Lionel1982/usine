"""16/12: two writer refusals that came from the factory itself (E005: `from projets.3d.x import` is a SyntaxError;
T021: the module the ticket must create was reported as absent from the environment)."""

from usine.quality import checks as FB
from usine.repo import guards as G


def _run(tmp_path, monkeypatch, line: str) -> str:
    d = tmp_path / "projets" / "3d"
    d.mkdir(parents=True, exist_ok=True)
    (d / "vues_chiffre_t.py").write_text("def liste_angles():\n    return [0, 90]\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    ns: dict = {}
    exec(compile(FB.fix_digit_folder_imports(line), "t", "exec"), ns)
    f = ns.get("liste_angles") or (ns.get("VG") or ns["vues_chiffre_t"]).liste_angles
    return f()


def test_dossier_chiffre_importable(tmp_path, monkeypatch):
    for line in (
        "from projets.3d.vues_chiffre_t import liste_angles\n",
        "import projets.3d.vues_chiffre_t as VG\n",
        "from projets.3d import vues_chiffre_t\n",
    ):
        assert _run(tmp_path, monkeypatch, line) == [0, 90], line


def test_imports_normaux_intacts():
    src = "import os\nfrom projets.diagnostic import plante\n    from a.b import c\n"
    assert FB.fix_digit_folder_imports(src) == src


def test_module_a_creer_vu_par_son_chemin_pointe():
    out = "ModuleNotFoundError: No module named 'projets.diagnostic.evenements_windows'"
    assert G.echec_environnement(out, ["projets/diagnostic/evenements_windows.py"]) == ""
    assert G.echec_environnement("No module named 'bpy'", ["projets/diagnostic/evenements_windows.py"]) == "bpy"
