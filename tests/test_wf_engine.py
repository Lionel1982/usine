"""Native workflow engine: the tests look at the FILES that come out (meshes, pictures, ledgers), not only at contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from usine.wf import (
    compose,
    learning,
    mesh_io,
    ops_native,  # noqa: F401 - registers the operations
    runner,
    solver,
)
from usine.wf import inspect3d as I
from usine.wf import ops as O
from usine.wf.store import WorkflowStore, validate


@pytest.fixture(autouse=True)
def registry():
    saved = dict(O.REGISTRY)
    yield O.REGISTRY
    O.REGISTRY.clear()
    O.REGISTRY.update(saved)


def picture(path: Path, bg=(150, 146, 142), clipped=False) -> Path:
    """A grey-background picture of a red 'figure' (body + head) -- tall, like a character."""
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (400, 800), bg)
    d = ImageDraw.Draw(im)
    top = 0 if clipped else 60
    d.ellipse((150, top, 250, top + 100), fill=(200, 60, 40))  # head
    d.rectangle((130, top + 100, 270, 560), fill=(40, 90, 200))  # body
    d.rectangle((150, 560, 190, 740), fill=(30, 30, 30))  # legs
    d.rectangle((210, 560, 250, 740), fill=(30, 30, 30))
    im.save(path)
    return path


def box(mesh: mesh_io.Mesh, lo, hi) -> None:
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    base = mesh.n_vertices
    for x in (x0, x1):
        for y in (y0, y1):
            for z in (z0, z1):
                mesh.pos.extend((x, y, z))
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    for a, b, c, d in quads:
        mesh.idx.extend((base + a, base + b, base + c, base + a, base + c, base + d))


def board_model(path: Path, with_plate: bool) -> Path:
    """A body 0.3 x 1.9 x 0.3 (a box is the worst case for the detector: flat ends) with or without a 0.8 x 1.96 board behind it."""
    m = mesh_io.Mesh()
    box(m, (-0.15, -0.95, 0.0), (0.15, 0.95, 0.3))
    if with_plate:
        box(m, (-0.4, -0.98, -0.04), (0.4, 0.98, -0.02))
        # weld the board to the body through one bridging triangle (positions shared with both boxes): ONE connected piece, as Hunyuan makes it
        base = m.n_vertices
        m.pos.extend((0.4, 0.98, -0.02, 0.15, 0.95, 0.0, 0.15, -0.95, 0.0))
        m.idx.extend((base, base + 1, base + 2))
    return mesh_io.write_glb(path, m)


# ------------------------------------------------------------------ inspection of the stages
def test_board_behind_a_body_is_found_and_a_plain_box_is_not(tmp_path):
    plate = I.inspect_model(board_model(tmp_path / "plate.glb", True))
    plain = I.inspect_model(board_model(tmp_path / "plain.glb", False))
    assert plate["plate_cover"] > 1.5 and plain["plate_cover"] < 0.2
    d = I.diagnose(plate)
    assert "backplate" in {x["code"] for x in d}
    assert not I.passed(d) and I.quality(d) < I.PASS_MARK
    assert "backplate" not in {x["code"] for x in I.diagnose(plain)}


def test_grey_background_and_clipped_subject_are_input_defects(tmp_path):
    grey = I.diagnose(I.inspect_image(picture(tmp_path / "a.png")))
    assert "input_bg_not_white" in {d["code"] for d in grey}
    clipped = I.diagnose(I.inspect_image(picture(tmp_path / "b.png", clipped=True)))
    assert "input_clipped" in {d["code"] for d in clipped}


# ------------------------------------------------------------------ native operations on real files
def test_prepare_gives_white_background_and_a_margin(tmp_path):
    from PIL import Image

    env = O.Env(workdir=tmp_path / "w")
    out = Path(O.REGISTRY["image.prepare"].run(env, {"image": picture(tmp_path / "a.png", clipped=True)}))
    im = Image.open(out).convert("RGB")
    assert im.size == (1024, 1024)
    assert all(im.getpixel(p) == (255, 255, 255) for p in [(2, 2), (1020, 3), (3, 1020), (1020, 1020)])
    rep = I.inspect_image(out)
    assert not rep["touches"] or not any(rep["touches"])
    assert rep["margin"] >= 0.08
    assert not I.diagnose(rep)


def test_inflate_makes_a_closed_body_that_matches_the_silhouette(tmp_path):
    env = O.Env(workdir=tmp_path / "w")
    prep = O.REGISTRY["image.prepare"].run(env, {"image": picture(tmp_path / "a.png")})
    glb = O.REGISTRY["mesh.inflate"].run(env, {"image": prep, "cells": 120})
    rep = I.inspect_model(glb, prep)
    assert rep["open_edge_ratio"] == 0 and rep["pieces"] == 1
    assert rep["silhouette_iou"] > 0.85 and rep["depth_ratio"] > 0.1


def test_texture_projection_puts_the_pictures_colours_on_the_right_side(tmp_path):
    env = O.Env(workdir=tmp_path / "w")
    prep = O.REGISTRY["image.prepare"].run(env, {"image": picture(tmp_path / "a.png")})
    shape = O.REGISTRY["mesh.inflate"].run(env, {"image": prep, "cells": 120})
    assert not modeler_facts(shape)["base_colour_texture"]
    tex = O.REGISTRY["mesh.texture_project"].run(env, {"mesh": shape, "image": prep})
    f = modeler_facts(tex)
    assert f["base_colour_texture"] and f["uv"] and f["textures"] == 1
    m = mesh_io.read_glb(tex)
    # the head is red and the body blue in the picture: vertices near the top of the front must sample red, the middle blue
    import io

    from PIL import Image

    j, binary = __import__("usine.modeler", fromlist=["x"])._glb_chunks(Path(tex).read_bytes())
    img = Image.open(io.BytesIO(binary[j["bufferViews"][j["images"][0]["bufferView"]]["byteOffset"]:][: j["bufferViews"][j["images"][0]["bufferView"]]["byteLength"]])).convert("RGB")
    W, H = img.size

    def colour_at(vx, vy):
        i = min(range(m.n_vertices), key=lambda k: (m.pos[3 * k] - vx) ** 2 + (m.pos[3 * k + 1] - vy) ** 2 + (m.pos[3 * k + 2] - 0.05) ** 2 if m.pos[3 * k + 2] > 0 else 9)
        return img.getpixel((min(W - 1, int(m.uv[2 * i] * W)), min(H - 1, int(m.uv[2 * i + 1] * H))))

    lo, hi = m.bbox()
    head = colour_at(0.0, hi[1] - 0.06 * (hi[1] - lo[1]))
    body = colour_at(0.0, lo[1] + 0.5 * (hi[1] - lo[1]))
    assert head[0] > 150 and head[2] < 100, head
    assert body[2] > 150 and body[0] < 100, body
    rep = I.inspect_model(tex, prep)
    assert not {d["code"] for d in I.diagnose(rep)} & {"no_colour", "no_uv"}


def modeler_facts(p):
    from usine import modeler

    return modeler.glb_facts(p)


# ------------------------------------------------------------------ typed graphs, the runner
def op_count(name: str, calls: list, fail_first: bool = False, unavailable: bool = False):
    state = {"n": 0}

    def run(env, a):
        calls.append(name)
        state["n"] += 1
        if unavailable:
            raise O.Unavailable("card busy")
        if fail_first and state["n"] == 1:
            raise O.OpError("boom")
        p = env.workdir / f"{name}.txt"
        p.write_text(name + str(a.get("x", "")), encoding="utf-8")
        return str(p)

    return run


def test_validation_catches_unknown_ops_types_cycles_and_missing_inputs():
    O.register(O.Op("t.mk", {}, "image", "native", lambda e, a: ""))
    O.register(O.Op("t.use", {"mesh": "mesh"}, "report", "native", lambda e, a: ""))
    wf = {"name": "x", "inputs": {}, "nodes": [{"id": "a", "op": "t.mk", "args": {}}, {"id": "b", "op": "t.use", "args": {"mesh": {"$ref": "a"}}},
                                              {"id": "c", "op": "nope", "args": {}}], "outputs": {"r": "b"}}
    problems = " | ".join(validate(wf))
    assert "unknown operation 'nope'" in problems and "wants mesh, node 'a' makes image" in problems
    cyc = {"name": "y", "inputs": {}, "nodes": [{"id": "a", "op": "t.use", "args": {"mesh": {"$ref": "b"}}}, {"id": "b", "op": "t.use", "args": {"mesh": {"$ref": "a"}}}], "outputs": {}}
    assert any("cycle" in p for p in validate(cyc))


def test_run_resumes_reuses_and_uses_alternatives_with_provenance(tmp_path):
    calls: list[str] = []
    O.register(O.Op("t.one", {}, "image", "native", op_count("one", calls)))
    O.register(O.Op("t.two", {"image": "image"}, "image", "native", op_count("two", calls, fail_first=True)))
    O.register(O.Op("t.busy", {"image": "image"}, "image", "comfy", op_count("busy", calls, unavailable=True), requires={"gpu_idle": True}))
    O.register(O.Op("t.cpu", {"image": "image"}, "image", "native", op_count("cpu", calls)))
    wf = {"name": "r", "inputs": {}, "nodes": [{"id": "a", "op": "t.one", "args": {}}, {"id": "b", "op": "t.two", "args": {"image": {"$ref": "a"}}},
                                                {"id": "c", "op": "t.busy", "args": {"image": {"$ref": "b"}}, "alternatives": [{"op": "t.cpu", "args": {"image": {"$ref": "b"}}}]}],
          "outputs": {"result": "c"}}
    env = O.Env(workdir=tmp_path, hw={"gpu_busy": True})
    first = runner.run(wf, {}, env, tmp_path / "run")
    assert first.status == "partial" and first.failed_node == "b" and calls == ["one", "two"]
    second = runner.run(wf, {}, env, tmp_path / "run")  # same folder: 'a' is reused, 'b' runs again, 'c' falls back to the CPU operation
    assert second.status == "done" and calls == ["one", "two", "two", "cpu"] and second.nodes["a"]["status"] == "reused"
    assert second.nodes["c"]["alternative"] == 1 and Path(second.outputs["result"]).read_text(encoding="utf-8").startswith("cpu")
    prov = json.loads((tmp_path / "run" / "provenance.json").read_text(encoding="utf-8"))
    assert prov["nodes"]["c"]["op"] == "t.cpu" and prov["nodes"]["c"]["alternative"] and prov["nodes"]["b"]["made"]
    assert (tmp_path / "run" / "trace.jsonl").read_text(encoding="utf-8").count('"event"') >= 6


def test_compose_designs_chains_from_types_and_the_machine():
    chains = compose.chains("mesh_textured", {"image": "image"}, {"blender": True, "comfy": False}, goal="g")
    assert chains and {c["method"] for c in chains} == {"mesh.inflate"}
    assert [n["op"] for n in chains[0]["nodes"]] == ["mesh.inflate", "mesh.texture_project"]
    assert not validate(chains[0])
    O.register(O.Op("t.gen", {"image": "image"}, "mesh_shape", "comfy", lambda e, a: "", requires={"comfy": True}, cost=3))
    with_comfy = compose.chains("mesh_textured", {"image": "image"}, {"blender": True, "comfy": True}, goal="g")
    assert {c["method"] for c in with_comfy} == {"mesh.inflate", "t.gen"}
    assert [n["op"] for n in next(c for c in with_comfy if c["method"] == "t.gen")["nodes"]] == ["t.gen", "mesh.texture_project"]


# ------------------------------------------------------------------ solver: diagnosis -> correction -> change of method -> memory
def fake_generator(name: str, plate_first: bool, calls: list):
    """A generator that gives a board-on-a-body unless the picture it receives is white-backed (what Hunyuan did with a grey wall)."""
    def run(env, a):
        from PIL import Image

        calls.append((name, a["image"]))
        white = Image.open(a["image"]).convert("RGB").getpixel((3, 3)) == (255, 255, 255)
        bad = plate_first and not white
        return str(board_model(env.workdir / f"{name}.glb", bad))

    return run


def test_solver_corrects_the_cause_then_keeps_the_method_that_worked(tmp_path):
    calls: list = []
    O.register(O.Op("t.hun", {"image": "image"}, "mesh_shape", "comfy", fake_generator("hun", True, calls), cost=2, defaults={"cfg": None, "seed": None}))
    store = WorkflowStore(tmp_path / "home")
    env = O.Env(workdir=tmp_path / "w", hw={"blender": True, "comfy": True})
    # no other generator can run here: only t.hun and the native ones; the native inflate must be ranked below the prior of t.hun
    out = solver.solve("g", {"image": str(picture(tmp_path / "ref.png"))}, env, store, tmp_path / "run", tags=["object"], max_attempts=4)
    assert out["status"] == "passed" and out["delivered"] and Path(out["delivered"]).is_file()
    # the picture was prepared BEFORE the first run (input diagnosis), so the plate never appeared: every generator call got a white picture
    assert all(__import__("PIL.Image", fromlist=["x"]).open(p).convert("RGB").getpixel((3, 3)) == (255, 255, 255) for _, p in calls)
    rows = store.ledger()
    assert rows and all(r["quality"] is not None for r in rows if r["technical"])
    assert max(store.index(w)["current"] for w in store.names()) >= 2  # the corrected workflow was saved as a new version


def test_solver_never_repeats_a_variant_and_switches_method_on_a_plate(tmp_path):
    # a generator that always makes a plate, whatever the picture
    O.register(O.Op("t.plate", {"image": "image"}, "mesh_shape", "comfy", lambda env, a: str(board_model(env.workdir / "p.glb", True)), cost=1,
                    defaults={"cfg": None, "seed": None}))
    store = WorkflowStore(tmp_path / "home")
    env = O.Env(workdir=tmp_path / "w", hw={"blender": True, "comfy": True})
    out = solver.solve("g", {"image": str(picture(tmp_path / "ref.png"))}, env, store, tmp_path / "run", tags=["prop"], max_attempts=8)
    methods = [a["method"] for a in out["attempts"]]
    assert "t.plate" in methods and "mesh.inflate" in methods, methods  # it changed method after the plate refused it
    plate_rows = [r for r in store.ledger() if r["method"] == "t.plate"]
    assert plate_rows and all("backplate" in r["defects"] for r in plate_rows)
    fixed_attempts = [a for a in out["attempts"] if a["method"] == "t.plate"]
    assert len({(a["fix"], json.dumps(a["fix_args"], sort_keys=True, default=str)) for a in fixed_attempts if a["fix"] != "new_seed"}) == len([a for a in fixed_attempts if a["fix"] != "new_seed"])
    assert out["status"] == "passed" and out["quality"] >= I.PASS_MARK


def test_a_busy_card_is_not_held_against_the_method(tmp_path):
    O.register(O.Op("t.gpu", {"image": "image"}, "mesh_textured", "comfy", lambda e, a: "", requires={"gpu_idle": True}, cost=1))
    store = WorkflowStore(tmp_path / "home")
    env = O.Env(workdir=tmp_path / "w", hw={"blender": True, "comfy": True, "gpu_busy": True})
    out = solver.solve("g2", {"image": str(picture(tmp_path / "ref.png"))}, env, store, tmp_path / "run", tags=["object"])
    assert any("t.gpu not run now" in line or "method t.gpu" in line for line in out["log"])
    assert not [r for r in store.ledger() if r["method"] == "t.gpu"]


# ------------------------------------------------------------------ learning
def test_learning_prefers_what_worked_abandons_what_never_does_and_bakes_effective_fixes(tmp_path):
    rows = [{"method": "m.bad", "quality": 1.0, "passed": False, "tags": ["character"], "method_version": 1} for _ in range(3)]
    rows += [{"method": "m.good", "quality": 8.5, "passed": True, "tags": ["character"], "method_version": 1} for _ in range(3)]
    ranked = learning.rank(["m.bad", "m.good", "m.new"], rows, ["character"], {"m.bad": 1, "m.good": 1, "m.new": 1})
    assert [r["method"] for r in ranked][0] == "m.good" and next(r for r in ranked if r["method"] == "m.bad")["abandoned"]
    assert not next(r for r in ranked if r["method"] == "m.new")["abandoned"]
    # a new version of the method gets a new chance
    assert not learning.abandoned("m.bad", rows, ["character"], version=2)[0]
    # a method that works on objects is not credited for characters
    obj = [{"method": "mesh.inflate", "quality": 9.0, "passed": True, "tags": ["object"], "method_version": 1} for _ in range(5)]
    assert learning.expected("mesh.inflate", obj, ["character"])[0] < learning.expected("mesh.inflate", obj, ["object"])[0]
    # improvement: two cures of the same fix bake it into a new version
    store = WorkflowStore(tmp_path / "h")
    wf = {"name": "w", "goal": "g", "method": "t.hun", "inputs": {"image": "image"}, "nodes": [{"id": "n1", "op": "mesh.inflate", "args": {"image": {"$in": "image"}}}],
          "outputs": {"result": "n1"}}
    store.save(wf, origin="generated")
    for _ in range(2):
        store.record({"method": "t.hun", "fix": "prepare_input", "fix_for": ["input_bg_not_white"], "fixed": ["input_bg_not_white"], "delta": 2.0, "fix_args": {"margin": 0.1}})
    got = learning.improve(store, "w")
    assert got and got["version"] == 2 and any(n["op"] == "image.prepare" for n in store.load("w")["nodes"])
    assert store.diff("w", 1, 2)
    assert not validate(store.load("w"))
