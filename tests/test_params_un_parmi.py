"""25/12 : une capacité peut exiger « l'un de » plusieurs paramètres (anyOf), vérifié à la planification et pas seulement à l'exécution."""

from __future__ import annotations

import tomllib
from importlib import resources
from types import SimpleNamespace

from usine.builtins.planner import _missing_required_params

SCHEMA = {"type": "object", "anyOf": [{"required": ["template"]}, {"required": ["scad"]}]}


def _ctx(schema=SCHEMA):
    return SimpleNamespace(catalogue={"3d.parametric.scad": {"inputs": schema}})


def _task(params=None, inputs=None):
    return {"id": "t1", "title": "Équerre", "capability": "3d.parametric.scad", "params": params or {}, "inputs": inputs or {}}


def test_plan_sans_template_ni_scad_est_refuse():
    out = _missing_required_params(_ctx(), [_task({"values": {"largeur": 40}})])
    assert out == [("Équerre", "3d.parametric.scad", ["template or scad"])]


def test_template_ou_scad_suffit():
    assert _missing_required_params(_ctx(), [_task({"template": "equerre"})]) == []
    assert _missing_required_params(_ctx(), [_task({"scad": "cube(1);"})]) == []
    assert _missing_required_params(_ctx(), [_task(inputs={"scad": "cube(1);"})]) == []


def test_le_manifeste_de_scad_declare_les_deux_possibilites():
    path = resources.files("usine") / "components" / "builtin.3d-parametric-scad.toml"
    spec = tomllib.loads(path.read_text(encoding="utf-8"))["capabilities"][0]["inputs"]
    assert spec["anyOf"] == [{"required": ["template"]}, {"required": ["scad"]}]


def test_les_capacites_sans_exigence_ne_changent_pas():
    assert _missing_required_params(_ctx({"type": "object"}), [_task()]) == []
    assert _missing_required_params(_ctx({"required": ["glb"]}), [_task()]) == [("Équerre", "3d.parametric.scad", ["glb"])]
