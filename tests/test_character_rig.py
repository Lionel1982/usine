"""26/12: Creation Studio's skeleton and skin weights are back in the factory (character.rig)."""

import os
from pathlib import Path

import pytest

from usine.builtins import character_rig as C


def test_the_taken_back_scripts_are_shipped_and_free_of_studio_paths():
    for n in ("rig_perso.py", "squelette_auto.py", "retarget.py"):
        text = (C.TOOL / n).read_text(encoding="utf-8")
        assert "creation-studio" not in text and "persos" not in text, n


def test_check_says_where_blender_is_or_that_it_is_missing(monkeypatch):
    monkeypatch.setattr(C, "find_blender", lambda: "")
    ok, why = C.check(None, None)
    assert not ok and "Blender" in why


def test_the_animation_library_is_optional(monkeypatch):
    monkeypatch.setenv("USINE_MIXAMO_DIR", r"C:\nowhere")
    assert C._mixamo() == ""


@pytest.mark.skipif(not os.environ.get("USINE_TEST_RIG"), reason="runs Blender for real (opt-in: USINE_TEST_RIG=<painted glb>)")
def test_a_real_rig_leaves_no_vertex_without_a_bone(tmp_path):
    import json
    import subprocess

    glb = Path(os.environ["USINE_TEST_RIG"])
    env = {**os.environ, "FIGURINE_GLB": str(glb), "OUT_DIR": str(tmp_path), "MIXAMO_DIR": C._mixamo()}
    r = subprocess.run([C.find_blender(), "-b", "--factory-startup", "-P", str(C.TOOL / "rig_perso.py"), "--", "t"], env=env, capture_output=True, timeout=900)
    assert r.returncode == 0 and (tmp_path / "t_rigge.blend").is_file()
    assert json.loads((tmp_path / "squelette" / "mesures.json").read_text(encoding="utf-8"))["sans_os_pct"] < 2
