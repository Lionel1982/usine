
"""24/12 : FIG01 v2 réparé échouait sur l'épaisseur (p5 = 0,21 mm pour 0,8 attendu). Ce qui est testé : l'épaississement local
par rayons — les zones fines sont repoussées le long de leur normale, la silhouette n'est touchée que là, la mesure après est refaite."""

import json
import subprocess
from pathlib import Path

import pytest

from usine.builtins import resin_figurine

PY = Path(resin_figurine._py())


@pytest.mark.skipif(not PY.is_file(), reason="mesh venv not installed")
def test_thin_walls_are_thickened_locally_and_measured_again():
    code = (
        f"import sys, json; sys.path.insert(0, {str(resin_figurine.SCRIPT.parent)!r}); import resin_prep as rp, trimesh;"
        "b = trimesh.creation.box(extents=[20.0, 20.0, 0.3]);"
        "before = rp.thickness_stats(b); n, log = rp.thicken_thin_walls(b); after = rp.thickness_stats(n);"
        "print(json.dumps({'before': before, 'after': after, 'log': len(log), 'wt': bool(n.is_watertight),"
        " 'ext': [float(x) for x in n.extents]}))"
    )
    r = subprocess.run([str(PY), "-I", "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-600:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    assert d["before"]["p5_mm"] < 0.8 <= d["after"]["p5_mm"]
    assert d["after"]["share_below_wall"] <= 0.02 and d["wt"] is True and d["log"] >= 1
    assert max(d["ext"][:2]) < 20.0 * 1.05  # la silhouette n'est que très légèrement élargie (épaisseur ajoutée)
@pytest.mark.skipif(not PY.is_file(), reason="mesh venv not installed")
def test_face_labels_and_keep_body_do_not_split_every_component():
    code = (
        f"import sys, json; sys.path.insert(0, {str(resin_figurine.SCRIPT.parent)!r}); import resin_prep as rp, trimesh;"
        "a = trimesh.creation.box(extents=[10.0, 10.0, 10.0]);"
        "b = trimesh.creation.box(extents=[0.1, 0.1, 0.1]); b.apply_translation([40.0, 40.0, 40.0]);"
        "m = trimesh.util.concatenate([a, b]);"
        "lab = rp.face_labels(m); counts = __import__('numpy').bincount(lab);"
        "body, info = rp.keep_body(m);"
        "print(json.dumps({'comps': len(counts), 'body_faces': len(body.faces), 'dropped': len(info)}))"
    )
    r = subprocess.run([str(PY), "-I", "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    assert d["comps"] == 2 and d["dropped"] == 1 and d["body_faces"] == 12
@pytest.mark.skipif(not PY.is_file(), reason="mesh venv not installed")
def test_voxel_rebuild_seals_and_fills_an_open_shell_to_full_height():
    # 24/12 : l'ancien voxel_rebuild TRONQUAIT une figurine (coque mince, ourlet ouvert) de 195 -> 109 mm en gardant la
    # plus grosse composante. Une coque ouverte doit devenir un solide étanche, de pleine hauteur, de volume positif.
    code = (
        f"import sys, json; sys.path.insert(0, {str(resin_figurine.SCRIPT.parent)!r}); import resin_prep as rp, trimesh;"
        "t = trimesh.creation.cylinder(radius=5.0, height=40.0, sections=48);"
        "c = t.triangles_center; z = c[:, 2];"
        "t.update_faces((z > -19.99) & (z < 19.99)); t.remove_unreferenced_vertices();"
        "r = rp.voxel_rebuild(t, pitch_mm=0.35);"
        "print(json.dumps({'wt': bool(r.is_watertight), 'h': float(r.extents[2]), 'vol': float(r.volume), 'n': len(r.faces)}))"
    )
    r = subprocess.run([str(PY), "-I", "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-600:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    assert d["wt"] is True
    assert 37.0 < d["h"] < 43.0  # pleine hauteur (la dilatation ajoute ~2 mm, pas une troncature à mi-hauteur)
    assert d["vol"] > 0