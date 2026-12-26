"""23/12, the owner: the factory lists ComfyUI's model files, understands what a LoRA is for, picks and chains LoRA by request,
and edits workflows without touching the original."""

import json
import struct

import pytest

from usine import comfy_compose as C
from usine import comfy_resources as R


def safetensors(path, keys, meta=None):
    head = {k: {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]} for k in keys}
    if meta:
        head["__metadata__"] = meta
    b = json.dumps(head).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<Q", len(b)) + b + b"\0\0")


def models(tmp_path):
    L = tmp_path / "loras"
    safetensors(L / "wan22_lightx2v_i2v_4steps_HIGH.safetensors", ["diffusion_model.blocks.0.cross_attn.k.alpha"])
    safetensors(L / "wan22_lightx2v_i2v_4steps_LOW.safetensors", ["diffusion_model.blocks.0.cross_attn.k.alpha"])
    safetensors(L / "Qwen-Lightning-4steps.safetensors", ["transformer_blocks.0.attn.add_k_proj.alpha"])
    safetensors(L / "Fireworks_style.safetensors", ["diffusion_model.blocks.0.cross_attn.k.alpha"])
    safetensors(L / "hmstyle.safetensors", ["diffusion_model.blocks.0.attn.out_proj.lora_A.weight"], {"ss_base_model_version": "minimax_h3"})
    (L / "put_loras_here").write_text("x")
    (tmp_path / "unet").mkdir()
    (tmp_path / "unet" / "Wan2.2-I2V-A14B-HighNoise-Q4.gguf").write_bytes(b"x")
    return tmp_path


def test_scan_reads_the_files_themselves(tmp_path):
    res = {r["file"]: r for r in R.scan(models(tmp_path))}
    assert "put_loras_here" not in res
    assert res["Qwen-Lightning-4steps.safetensors"]["family"] == "qwen_image"
    assert res["Qwen-Lightning-4steps.safetensors"]["role"] == "accelerator"
    assert res["wan22_lightx2v_i2v_4steps_HIGH.safetensors"]["stage"] == "high"
    assert res["Fireworks_style.safetensors"]["family"] == "wan" and res["Fireworks_style.safetensors"]["role"] == "content"
    assert res["hmstyle.safetensors"]["family"] == "minimax_h3" and res["hmstyle.safetensors"]["source"] == "header"
    assert res["Wan2.2-I2V-A14B-HighNoise-Q4.gguf"]["family"] == "wan"


def test_choice_follows_request_family_and_exclusion(tmp_path):
    root = models(tmp_path)
    res = R.scan(root)
    got = {p["file"] for p in R.choose_loras(res, "a firework show over the sea", "wan", "i2v")}
    assert got == {"wan22_lightx2v_i2v_4steps_HIGH.safetensors", "wan22_lightx2v_i2v_4steps_LOW.safetensors", "Fireworks_style.safetensors"}
    plain = {p["file"] for p in R.choose_loras(res, "a quiet lake", "wan", "i2v")}
    assert "Fireworks_style.safetensors" not in plain
    assert R.choose_loras(res, "a quiet lake", "wan", "i2v", fast=False) == []
    home = tmp_path / "home"
    R.set_excluded(home, "Fireworks_style.safetensors", True)
    res = R.scan(root, home)
    assert "Fireworks_style.safetensors" not in {p["file"] for p in R.choose_loras(res, "fireworks", "wan", "i2v")}


def wan_graph():
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "Wan2.2-I2V-A14B-HighNoise-Q4.gguf"}},
        "2": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "Wan2.2-I2V-A14B-LowNoise-Q4.gguf"}},
        "3": {"class_type": "KSamplerAdvanced", "inputs": {"model": ["1", 0]}},
        "4": {"class_type": "KSamplerAdvanced", "inputs": {"model": ["2", 0]}},
    }


def test_loras_are_chained_on_the_matching_model_and_original_is_untouched(tmp_path):
    g = wan_graph()
    before = json.dumps(g)
    res = R.scan(models(tmp_path))
    picks = R.choose_loras(res, "fireworks", "wan", "i2v")
    out, notes = C.add_loras(g, picks)
    assert json.dumps(g) == before
    chain3, node = [], out["3"]["inputs"]["model"][0]
    while node != "1":
        chain3.append(out[node]["inputs"]["lora_name"])
        node = out[node]["inputs"]["model"][0]
    assert "wan22_lightx2v_i2v_4steps_HIGH.safetensors" in chain3 and "wan22_lightx2v_i2v_4steps_LOW.safetensors" not in chain3
    node, chain4 = out["4"]["inputs"]["model"][0], []
    while node != "2":
        chain4.append(out[node]["inputs"]["lora_name"])
        node = out[node]["inputs"]["model"][0]
    assert "wan22_lightx2v_i2v_4steps_LOW.safetensors" in chain4 and "wan22_lightx2v_i2v_4steps_HIGH.safetensors" not in chain4
    assert C.validate(out, models_root=tmp_path) == []
    assert len(notes) == 4  # accelerator + style, on each of the two models (HIGH/LOW pair splits, style goes on both)


def test_validate_and_edit(tmp_path):
    g = wan_graph()
    out, _ = C.add_loras(g, [{"file": "ghost.safetensors", "strength": 1.0}])
    assert any("ghost.safetensors is not installed" in p for p in C.validate(out, models_root=tmp_path))
    bad = C.apply_ops(g, [{"op": "set", "node": "3", "field": "model", "value": ["99", 0]}])
    assert any("missing node 99" in p for p in C.validate(bad))
    info = {"UnetLoaderGGUF": {"input": {"required": {"unet_name": []}}}}
    assert any("does not know the node class KSamplerAdvanced" in p for p in C.validate(g, info))
    cut = C.apply_ops(out, [{"op": "remove", "node": "5"}]) if "5" in out else out
    assert C.validate(cut, models_root=tmp_path)  # ghost still not installed


def test_save_never_overwrites_a_foreign_name(tmp_path):
    p = C.save(wan_graph(), "my video", tmp_path)
    assert p.name == "usine_my_video.api.json" and json.loads(p.read_text())["1"]["class_type"] == "UnetLoaderGGUF"


def test_compose_takes_the_pair_for_a_two_model_graph_and_the_single_one_otherwise(tmp_path):
    root = models(tmp_path)
    safetensors(root / "loras" / "lightx2v_480p_distill.safetensors", ["diffusion_model.blocks.0.cross_attn.k.alpha"])
    res = R.scan(root)
    prof = {"gives": "video", "takes": ["image"], "models": ["Wan2.2-I2V-A14B-HighNoise-Q4.gguf"]}
    out = C.compose(wan_graph(), prof, "a quiet lake", res)
    assert {p["file"] for p in out["picks"]} == {"wan22_lightx2v_i2v_4steps_HIGH.safetensors", "wan22_lightx2v_i2v_4steps_LOW.safetensors"}
    one = {"1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "Wan2.2-I2V-A14B.gguf"}}, "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0]}}}
    out = C.compose(one, prof, "a quiet lake", res)
    assert [p["file"] for p in out["picks"]] == ["lightx2v_480p_distill.safetensors"]
    assert out["graph"]["2"]["inputs"]["model"][0] not in ("1",)


def test_a_lora_for_one_release_is_not_put_on_another(tmp_path):
    root = models(tmp_path)
    safetensors(root / "loras" / "Qwen-Edit-2511-Lightning-4steps.safetensors", ["transformer_blocks.0.attn.add_k_proj.alpha"])
    res = R.scan(root)
    new = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen_image_2.1_int8.safetensors"}}}
    old = {"1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "qwen-image-edit-2511-Q4_K_M.gguf"}}}
    prof = {"gives": "image", "takes": ["image"], "models": []}
    assert "Qwen-Edit-2511-Lightning-4steps.safetensors" not in [p["file"] for p in C.compose(new, prof, "x", res)["picks"]]
    assert "Qwen-Edit-2511-Lightning-4steps.safetensors" in [p["file"] for p in C.compose(old, prof, "x", res)["picks"]]


def test_a_speed_lora_sets_the_sampler_to_its_steps_and_cfg_1(tmp_path):
    root = models(tmp_path)
    res = R.scan(root)
    g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen_image.safetensors"}},
         "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "steps": 25, "cfg": 4.0}}}
    prof = {"gives": "image", "takes": ["text"], "models": []}
    out = C.compose(g, prof, "x", res, fast=True)
    assert out["graph"]["2"]["inputs"]["steps"] == 4 and out["graph"]["2"]["inputs"]["cfg"] == 1.0
    plain = C.compose(g, prof, "x", res, fast=False)
    assert plain["graph"]["2"]["inputs"]["steps"] == 25 and plain["picks"] == []


@pytest.fixture
def u(tmp_path, monkeypatch):
    from usine.app import build
    from usine.config import load

    monkeypatch.setenv("USINE_HOME", str(tmp_path / "home"))
    app = build(load())
    yield app
    app.close()


def test_media_workflow_picks_the_content_lora_for_the_request(u, tmp_path, monkeypatch):
    """The factory run of a workflow that makes an image: the LoRA that fits the request is chained, the choice is logged,
    the file of the workflow is not changed, and no speed LoRA is taken unless fast is asked."""
    import time

    from fake_comfy import use

    from usine.adapters.base import RunContext
    from usine.builtins import studio_media as M
    from usine.contracts import Task

    root = tmp_path / "comfyroot"
    safetensors(root / "models" / "loras" / "Fireworks_style.safetensors", ["diffusion_model.blocks.0.cross_attn.k.alpha"])
    safetensors(root / "models" / "loras" / "wan22_lightx2v_4steps.safetensors", ["diffusion_model.blocks.0.cross_attn.k.alpha"])
    (root / "models" / "diffusion_models").mkdir(parents=True)
    (root / "models" / "diffusion_models" / "Wan2.2-T2V.safetensors").write_bytes(b"x")
    monkeypatch.setenv("USINE_COMFY_DIR", str(root))
    wf = tmp_path / "wf"
    wf.mkdir()
    graph = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "Wan2.2-T2V.safetensors"}},
             "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "steps": 20, "cfg": 4.0}},
             "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}}}
    (wf / "pic.api.json").write_text(json.dumps(graph))
    ws = M.list_workflows([wf], tmp_path / "none.json")
    monkeypatch.setattr(M, "list_workflows", lambda: ws)
    srv, calls, _ = use(monkeypatch, tmp_path)

    def run(params):
        t = Task(ticket_id="tkt_x", title="Image", capability="media.workflow", params={"workflow": "pic", **params})
        ctx = RunContext(task=t, inputs={}, run_id="r", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
        M.workflow(ctx)
        return calls[-1][2], ctx.log_lines

    g, log = run({"prompt": "a fireworks show"})
    loras = [n["inputs"]["lora_name"] for n in g.values() if n["class_type"] == "LoraLoaderModelOnly"]
    assert loras == ["Fireworks_style.safetensors"] and g["2"]["inputs"]["steps"] == 20
    assert any("Fireworks_style.safetensors" in x and "request mentions" in x for x in log)
    g, _ = run({"prompt": "a quiet lake"})
    assert not any(n["class_type"] == "LoraLoaderModelOnly" for n in g.values())
    g, _ = run({"prompt": "a quiet lake", "fast": True})
    assert g["2"]["inputs"]["steps"] == 4 and any(n["class_type"] == "LoraLoaderModelOnly" for n in g.values())
    g, _ = run({"prompt": "a fireworks show", "auto_lora": False})
    assert not any(n["class_type"] == "LoraLoaderModelOnly" for n in g.values())
    assert json.loads((wf / "pic.api.json").read_text()) == graph
    srv.shutdown()


def test_media_image_picks_a_content_lora_with_guards(u, tmp_path, monkeypatch):
    """The ordinary image line (Qwen) also takes the content LoRA that fits the request; it is logged; off by a parameter or by the
    setting; and a failure of the choice leaves the image made without LoRA."""
    import time

    from fake_comfy import use

    from usine import comfy_resources as CR
    from usine.adapters.base import RunContext
    from usine.builtins import studio_media as M
    from usine.contracts import Task

    root = tmp_path / "comfyroot"
    safetensors(root / "models" / "loras" / "Sunset_glow_style.safetensors", ["transformer_blocks.0.attn.add_k_proj.alpha"])
    monkeypatch.setenv("USINE_COMFY_DIR", str(root))
    srv, calls, _ = use(monkeypatch, tmp_path)

    def run(params, prompt="a sunset glow over the sea"):
        t = Task(ticket_id="tkt_x", title="Image", capability="media.image", params=params, inputs={"request": prompt})
        ctx = RunContext(task=t, inputs={"request": prompt}, run_id="r", workdir=tmp_path, artifacts=u.artifacts, deadline=time.monotonic() + 60, settings=u.settings)
        M.image(ctx)
        g = calls[-1][2]
        return [n["inputs"]["lora_name"] for n in g.values() if n["class_type"] == "LoraLoaderModelOnly"], ctx.log_lines

    loras, log = run({"quality": "qualite"})
    assert loras == ["Sunset_glow_style.safetensors"] and any("LoRA chosen by the factory" in x for x in log)
    assert run({"quality": "qualite"}, "a quiet lake")[0] == []
    assert run({"quality": "qualite", "auto_lora": False})[0] == []
    CR.save_settings(u.settings.home, {"exclude": [], "notes": {}, "image_auto": False})
    assert run({"quality": "qualite"})[0] == []
    CR.save_settings(u.settings.home, {"exclude": [], "notes": {}, "image_auto": True})
    monkeypatch.setattr(CR, "scan", lambda **k: (_ for _ in ()).throw(RuntimeError("boom")))
    loras, log = run({"quality": "qualite"})
    assert loras == [] and any("skipped" in x for x in log)
    srv.shutdown()
