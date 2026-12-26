from types import SimpleNamespace

from usine import discovery
from usine.contracts import ComponentManifest


class Store:
    def __init__(self): self.data = {}
    def meta_set(self, key, value): self.data[key] = value
    def meta_get(self, key, default=None): return self.data.get(key, default)


def manifest(cid, name, description="", caps=None):
    return ComponentManifest.model_validate({"id": cid, "name": name, "description": description, "kind": "agent",
        "capabilities": caps or [{"name": "x", "description": "declared"}],
        "execution": {"adapter": "python", "config": {"callable": "x:y"}}})


def test_manifest_discovery_keeps_declared_skill_and_provenance():
    st = Store()
    m = manifest("builtin.native", "Native")
    row = discovery.discover_component(m, SimpleNamespace(), st)
    assert row["adapter"] == "manifest"
    assert row["skills"][0]["status"] == "installed"
    assert st.meta_get("skills.discovery.builtin.native")["component"] == "builtin.native"


def test_blender_discovery_does_not_invent_api_when_unavailable(monkeypatch):
    monkeypatch.setattr(discovery.shutil, "which", lambda _: None)
    st = Store()
    m = manifest("builtin.3d-renderer", "Blender 3D renderer", "Blender headless")
    row = discovery.discover_component(m, SimpleNamespace(), st)
    assert [s["name"] for s in row["skills"]] == ["x"]


def test_comfy_discovery_records_real_workflow_inventory(monkeypatch):
    monkeypatch.setattr("usine.builtins.studio_media.list_workflows", lambda: [{"name": "image_real"}])
    st = Store()
    m = manifest("builtin.comfy-workflow", "ComfyUI workflows")
    row = discovery.discover_component(m, SimpleNamespace(), st)
    assert "workflow.comfyui" in [s["name"] for s in row["skills"]]
    assert row["skills"][-1]["evidence"] == "1 workflows discovered"


def test_registration_hook_discovers_once_per_registration():
    st = Store()
    seen = []
    class Registry:
        def __init__(self): self.hook = None
        def set_registration_hook(self, hook): self.hook = hook
        def register(self, m): self.hook(m)
    reg = Registry()
    reg.set_registration_hook(lambda m: seen.append(discovery.discover_component(m, SimpleNamespace(), st)))
    m = manifest("native.once", "Native")
    reg.register(m)
    reg.register(m)
    assert len(seen) == 2 and st.meta_get("skills.discovery.native.once")["component"] == "native.once"
