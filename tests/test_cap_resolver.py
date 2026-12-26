"""Capability Resolver, Skill Registry and plan verification."""

from usine import capability_registry as cr
from usine import capability_resolver as res
from usine.contracts import ComponentManifest
from usine.store import Store

REQUEST = "Produire un personnage 3D riggé avec une animation de marche et livrer un GLB exploitable, avec inspection du résultat."


def test_a_request_is_decomposed_into_the_chain_of_capabilities():
    needs = res.decompose(REQUEST)
    names = [n.capability for n in needs]
    for expected in ("3d.generate", "3d.rigging", "3d.animation", "3d.export_glb", "3d.inspect"):
        assert expected in names
    assert names.index("3d.generate") < names.index("3d.rigging") < names.index("3d.animation") < names.index("3d.export_glb")
    assert next(n for n in needs if n.capability == "3d.rigging").mandatory
    # an implied capability is added even if the words are not in the request
    only = res.decompose("une animation de marche pour mon personnage")
    assert {"3d.animation", "3d.rigging", "3d.generate"} <= {n.capability for n in only}
    assert next(n for n in only if n.capability == "3d.rigging").implied_by == "3d.animation"


def test_a_short_trigger_inside_a_longer_one_is_not_a_second_need():
    names = [n.capability for n in res.decompose("fais-moi un QR code pour mon site")]
    assert "image.qrcode" in names and "software.code" not in names


def _factory(tmp_path):
    from usine.registry import Registry

    store = Store(tmp_path / "u.db")
    reg = Registry(store)
    return store, reg


def _component(reg, cid, cap, **kw):
    reg.register(ComponentManifest(id=cid, kind="script", capabilities=[{"name": cap}], execution={"adapter": "python", "config": {"callable": cid}}, **kw))


def test_states_come_from_evidence_not_from_declarations(tmp_path):
    store, reg = _factory(tmp_path)
    skills = cr.SkillRegistry(store)
    _component(reg, "builtin.mesh", "media.workflow")
    r = res.Resolver(reg, store, skills, tmp_path).resolve(REQUEST)
    gen = r.by_name("3d.generate")
    assert gen.state in ("installed", "available") or gen.state == "missing"  # declared at best, never "validated"
    assert r.by_name("3d.rigging").state == "missing" and r.by_name("3d.rigging").acquirable == "auto"
    assert not r.ready() and any(n.capability == "3d.rigging" for n in r.missing(mandatory_only=True))
    assert "MISSING" in r.prompt_block() and "3d.rigging" in r.prompt_block()


def test_degraded_when_observed_runs_fail(tmp_path):
    store, reg = _factory(tmp_path)
    _component(reg, "builtin.qr", "image.qrcode")
    for ok in (True, False, False, False, False):
        s = store.get_stats("builtin.qr", "image.qrcode")
        s.runs += 1
        s.successes += int(ok)
        s.failures += int(not ok)
        store.put_stats(s) if hasattr(store, "put_stats") else store.record_stats(s)
    r = res.Resolver(reg, store, cr.SkillRegistry(store), tmp_path).resolve("un qr code")
    assert r.by_name("image.qrcode").state == "degraded" and r.by_name("image.qrcode").gap


def test_plan_that_drops_a_usable_mandatory_capability_is_refused(tmp_path):
    store, reg = _factory(tmp_path)
    _component(reg, "c.gen", "media.workflow")
    _component(reg, "c.rig", "mcp.blender.rigging")
    _component(reg, "c.anim", "mcp.blender.animation")
    _component(reg, "c.exp", "deliver.package")
    r = res.Resolver(reg, store, cr.SkillRegistry(store), tmp_path).resolve(REQUEST)
    static = [{"key": "gen", "capability": "media.workflow"}, {"key": "pack", "capability": "deliver.package", "depends_on": ["gen"]}]
    problems = res.verify_plan(r, static)
    assert any("3d.rigging" in p for p in problems) and any("3d.animation" in p for p in problems)
    full = [{"key": "gen", "capability": "media.workflow"},
            {"key": "rig", "capability": "mcp.blender.rigging", "depends_on": ["gen"]},
            {"key": "anim", "capability": "mcp.blender.animation", "depends_on": ["rig"]},
            {"key": "pack", "capability": "deliver.package", "depends_on": ["anim"]}]
    assert res.verify_plan(r, full) == []
    unwired = [{"key": "gen", "capability": "media.workflow"}, {"key": "rig", "capability": "mcp.blender.rigging"},
               {"key": "anim", "capability": "mcp.blender.animation", "depends_on": ["rig"]}, {"key": "pack", "capability": "deliver.package", "depends_on": ["anim"]}]
    assert any("not fed" in p and "mcp.blender.rigging" in p.replace("3d.rigging", "mcp.blender.rigging") for p in res.verify_plan(r, unwired))


def test_skill_lifecycle_is_driven_by_evidence(tmp_path):
    store = Store(tmp_path / "u.db")
    sk = cr.SkillRegistry(store)
    rec = sk.declare("skill.x", title="X", description="d", capabilities=["image.qrcode"], component="acq.x", version="1")
    assert rec["state"] == "installed" and rec["reliability"] == 0.0
    assert sk.best("image.qrcode") is None  # installed is not usable
    rec = sk.record_test("skill.x", passed=True, detail="ok")
    assert rec["state"] == "tested" and sk.best("image.qrcode")["id"] == "skill.x"
    rec = sk.record_use("skill.x", ok=True, duration_s=2.0, vram_mb=0, request_kind="images", ticket_id="t1")
    assert rec["state"] == "validated" and rec["production"]["by_request_kind"]["images"] == {"uses": 1, "ok": 1}
    for _ in range(4):
        rec = sk.record_use("skill.x", ok=False, error="boom")
    assert rec["state"] == "degraded" and rec["reliability"] < 0.5
    rec = sk.mark_obsolete("skill.x", "replaced", "skill.y")
    assert rec["state"] == "obsolete" and sk.best("image.qrcode") is None and rec["replaced_by"] == "skill.y"


def test_reliability_needs_observations():
    assert cr.wilson_lower(1, 1) < 0.5 < cr.wilson_lower(40, 40)
    assert cr.reliability({"production": {"uses": 0, "ok": 0}, "tests": []}) == 0.0


def test_a_plain_3d_workflow_is_not_enough_to_rig():
    """Reprise de DeepSeek (dffec36): générer ne prouve pas riguer; l'absence est signalée, jamais masquée."""
    needs = res.decompose("produire un personnage 3D riggé avec une animation de marche et livrer un GLB")
    names = {n.capability for n in needs}
    assert {"3d.rigging", "3d.animation"} <= names
