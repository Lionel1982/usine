"""25/12 : un plan qui remplit une entrée de workflow ComfyUI inexistante est refusé à la planification, pas au lancement (méduse B02A01)."""

from __future__ import annotations

import json

from usine.builtins import planner, studio_media

GRAPH = {
    "470": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
    "475": {"class_type": "LoadImage", "inputs": {"image": "b.png"}},
    "461": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}},
}


def _tasks(values):
    return [{"id": "t1", "title": "Animer la méduse", "capability": "media.workflow", "params": {"workflow": "wf", "values": values}}]


def _patch(monkeypatch, tmp_path):
    f = tmp_path / "wf.json"
    f.write_text(json.dumps(GRAPH), encoding="utf-8")
    monkeypatch.setattr(studio_media, "list_workflows", lambda: [{"name": "wf", "file": str(f)}])


def test_noeud_inexistant_est_signale_avec_les_vraies_entrees_image(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path)
    out = planner._unknown_workflow_inputs(_tasks({"1.image": "m.png", "470.image": "m.png"}))
    assert out == [("Animer la méduse", "wf", ["1.image"], ["470.image", "475.image"])]


def test_entrees_valides_ou_sans_valeurs_passent(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path)
    assert planner._unknown_workflow_inputs(_tasks({"470.image": "m.png", "461.filename_prefix": "m"})) == []
    assert planner._unknown_workflow_inputs([{"id": "t", "capability": "media.workflow", "params": {"workflow": "wf"}}]) == []
    assert planner._unknown_workflow_inputs(_tasks({"1.image": "m.png"})[:0]) == []


def test_champ_manquant_et_autres_capacites(monkeypatch, tmp_path):
    _patch(monkeypatch, tmp_path)
    assert planner._unknown_workflow_inputs(_tasks({"470": "m.png"}))[0][2] == ["470"]
    other = [{"id": "t", "capability": "media.image", "params": {"workflow": "wf", "values": {"1.image": "x"}}}]
    assert planner._unknown_workflow_inputs(other) == []
