from types import SimpleNamespace

from PIL import Image

from usine import lines, skills
from usine.builtins import scenes, studio_media


def _ctx(tmp_path, saved):
    def save_file(name, path, **kw):
        saved.append(name)
        return SimpleNamespace(id=f"art_{len(saved)}")

    return SimpleNamespace(inputs={}, params={"max_3d": 2}, settings=SimpleNamespace(home=tmp_path), state=tmp_path, save_file=save_file)


def test_each_chosen_element_gets_its_own_3d_branch_and_one_assembly(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_media, "list_workflows", lambda: [])
    monkeypatch.setattr(lines, "_workflow_3d", lambda *a, **k: {"name": "w3", "fields": [{"node": "LoadImage", "key": "9.image"}]})
    monkeypatch.setattr(skills, "journal", lambda home: [])
    sc = {"id": "sc_x", "pieces": [
        {"folder": "personnage-1", "kind": "character", "label": "A", "description": "d", "bbox_1000": [0, 0, 400, 800]},
        {"folder": "personnage-2", "kind": "character", "label": "B", "description": "d", "bbox_1000": [0, 0, 200, 400]},
        {"folder": "objet-1", "kind": "object", "label": "lamp", "description": "d", "bbox_1000": [0, 0, 900, 900]}]}
    for f in ("personnage-1", "personnage-2"):
        d = tmp_path / "scenes" / "sc_x" / f
        d.mkdir(parents=True)
        Image.new("RGB", (8, 8)).save(d / "crop.png")
    saved, out = [], {"scene": "art_scene"}
    tasks = scenes._plan_3d(_ctx(tmp_path, saved), sc, out)
    caps = [t["capability"] for t in tasks]
    assert caps == ["media.image", "media.workflow", "media.image", "media.workflow", "scene.assemble3d"]
    asm = tasks[-1]
    assert set(asm["depends_on"]) == {tasks[1]["id"], tasks[3]["id"]}
    assert asm["params"]["folders"] == {"1": "personnage-1", "2": "personnage-2"}
    assert out["left_out_3d"][0]["folder"] == "objet-1" and out["modelled_3d"] == ["personnage-1", "personnage-2"]
    assert tasks[1]["params"]["workflow"] == "w3" and tasks[1]["inputs"]["image"] == {"from_task": tasks[0]["id"]}


def test_no_3d_workflow_is_said_not_invented(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_media, "list_workflows", lambda: [])
    monkeypatch.setattr(lines, "_workflow_3d", lambda *a, **k: None)
    monkeypatch.setattr(skills, "journal", lambda home: [])
    out = {"scene": "x"}
    sc = {"id": "s", "pieces": [{"folder": "animal-1", "kind": "animal", "bbox_1000": [0, 0, 5, 5]}]}
    assert scenes._plan_3d(_ctx(tmp_path, []), sc, out) == [] and "capacité manquante" in out["model3d"]
