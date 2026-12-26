"""Every acquisition is told to the owner and can be taken back (ACQ-001, 23/12)."""

from __future__ import annotations

from pathlib import Path

import pytest

from usine import capability_notices as notices
from usine import capability_registry, skill_docs
from usine.contracts import ComponentManifest
from usine.store import Store
from usine.tray import Tray


class FakeRegistry:
    def __init__(self):
        self.components = {}

    def register(self, manifest, source=""):
        self.components[manifest.id] = manifest

    def unregister(self, cid):
        self.components.pop(cid, None)


def manifest(version: str) -> ComponentManifest:
    return ComponentManifest.model_validate({"id": "acq.image-qrcode-segno", "name": "qr", "version": version, "kind": "script",
                                             "capabilities": [{"name": "image.qrcode", "description": "qr"}],
                                             "execution": {"adapter": "subprocess", "config": {"command": ["python"]}}})


def install(home: Path, store: Store, registry: FakeRegistry, version: str) -> dict:
    """What the acquirer leaves behind: sandbox, manifest, skill record, SKILL.md and the notice."""
    sandbox = home / "sandbox" / "skill-image-qrcode-segno" / version
    sandbox.mkdir(parents=True)
    (home / "components").mkdir(exist_ok=True)
    m = manifest(version)
    (home / "components" / f"{m.id}.json").write_text(m.model_dump_json(), encoding="utf-8")
    registry.register(m)
    capability_registry.SkillRegistry(store).declare("skill.image-qrcode-segno", title="QR", description="qr", capabilities=["image.qrcode"],
                                                     component=m.id, version=version, manifest=m.model_dump(mode="json"), sandbox=str(sandbox))
    skill_docs.propose(home, fields={"name": "image-qrcode-segno", "description": "qr", "version": 1, "triggers": ["qr"], "tools": ["image.qrcode"],
                                     "artifacts": [], "source_run": "r", "instructions": "use it", "examples": "x"})
    skill_docs.approve(home, "image-qrcode-segno", by="capability-engine:functional-test")
    return notices.add(store, skill_id="skill.image-qrcode-segno", component_id=m.id, capability="image.qrcode", package="segno", version=version,
                       why="besoin d'un QR code", source="https://pypi.org/project/segno", license="BSD-3-Clause", test="ok")


def test_undo_removes_everything_and_the_library_stays_out(tmp_path):
    store, registry = Store(tmp_path / "u.db"), FakeRegistry()
    n = install(tmp_path, store, registry, "1")
    assert [x["id"] for x in notices.unseen(store)] == [n["id"]] and n["license"] == "BSD-3-Clause" and n["source"]
    done = notices.undo(store, registry, tmp_path, n["id"])
    assert done["undone_at"] and not registry.components and not notices.unseen(store)
    assert not (tmp_path / "components" / "acq.image-qrcode-segno.json").exists()
    assert not (tmp_path / "sandbox" / "skill-image-qrcode-segno" / "1").exists()
    assert not skill_docs.list_all(tmp_path)
    assert capability_registry.SkillRegistry(store).best("image.qrcode") is None
    assert notices.blocked(store, "image.qrcode") == {"segno"}
    notices.allow(store, "image.qrcode", "segno")
    assert not notices.blocked(store, "image.qrcode")
    store.close()


def test_undo_of_an_upgrade_restores_the_previous_version(tmp_path):
    store, registry = Store(tmp_path / "u.db"), FakeRegistry()
    first = install(tmp_path, store, registry, "1")
    second = install(tmp_path, store, registry, "2")
    with pytest.raises(ValueError):
        notices.undo(store, registry, tmp_path, first["id"])
    done = notices.undo(store, registry, tmp_path, second["id"])
    assert done["restored"] == "1" and registry.components["acq.image-qrcode-segno"].version == "1"
    assert (tmp_path / "sandbox" / "skill-image-qrcode-segno" / "1").is_dir()
    assert capability_registry.SkillRegistry(store).get("skill.image-qrcode-segno")["current"] == "1"
    assert not notices.blocked(store, "image.qrcode")
    store.close()


def test_tray_tells_each_acquisition_once(tmp_path):
    store, registry = Store(tmp_path / "u.db"), FakeRegistry()
    install(tmp_path, store, registry, "1")
    tray = Tray(on_exit=lambda: None, win32=None, notices=lambda: notices.tray_feed(store))
    assert "segno" in tray.new_notices()[0]
    assert tray.new_notices() == []
    store.close()


def test_undo_waits_for_the_step_that_is_using_the_tool(tmp_path, monkeypatch):
    store, registry = Store(tmp_path / "u.db"), FakeRegistry()
    n = install(tmp_path, store, registry, "1")
    monkeypatch.setattr(notices, "_in_use", lambda *a: True)
    assert not notices.undo(store, registry, tmp_path, n["id"])["undone_at"] and registry.components
    monkeypatch.setattr(notices, "_in_use", lambda *a: False)
    assert [x["id"] for x in notices.apply_requested(store, registry, tmp_path)] == [n["id"]] and not registry.components
    store.close()
