"""24/12: resin_prep ray casts ran all samples at once and peaked around 15 Go on a real figure. Regression:
thickness_stats and _thin_samples must hand at most 25 rays to the ray engine per call."""
import json
import subprocess
from pathlib import Path

import pytest

from usine.builtins import resin_figurine

PY = Path(resin_figurine._py())


@pytest.mark.skipif(not PY.is_file(), reason="mesh venv not installed")
def test_thickness_rays_are_cast_in_batches_of_25():
    code = """import sys, json
sys.path.insert(0, __DIR__)
import numpy as np
import trimesh
import resin_prep as rp

class FakeRay:
    def __init__(self):
        self.calls = []
    def intersects_location(self, o, r, multiple_hits=False):
        self.calls.append(len(o))
        return o - r, np.arange(len(o)), np.zeros(len(o), dtype=np.int64)

m = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
m.ray = FakeRay()
s = rp.thickness_stats(m, n=60)
c1 = list(m.ray.calls)
m.ray = FakeRay()
p, d = rp._thin_samples(m, n=60)
c2 = list(m.ray.calls)
print(json.dumps({"c1": c1, "c2": c2, "samples": len(p), "ok": s.get("samples") == 60}))
""".replace("__DIR__", repr(str(resin_figurine.SCRIPT.parent)))
    r = subprocess.run([str(PY), "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-600:]
    d = json.loads(r.stdout.strip().splitlines()[-1])
    assert d["c1"] == [25, 25, 10] and d["c2"] == [25, 25, 10]
    assert d["samples"] == 60 and d["ok"]
