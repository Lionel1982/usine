"""Skills are given to a plan by what the plan does, not by the tools they share with other kinds of work (26/12).

Before: a 3D skill declares review.panel / deliver.package / media.image among its tools, so every plan that reviews or delivers
(audio, 2D, software) received modele-3d and model-3d-wolverine in its context, whatever the model."""

from usine import capability_engine, product, skill_docs


def _skill(home, name, tools, artifacts=()):
    skill_docs.propose(home, fields={"name": name, "description": name, "tools": list(tools), "artifacts": list(artifacts),
                                     "triggers": [name], "instructions": f"# {name}\n"})
    skill_docs.approve(home, name, "test")


def _bank(tmp_path):
    _skill(tmp_path, "modele-3d", ["deliver.package", "media.workflow", "review.panel", "review.visual_compare", "review.expert", "review.verdict"],
           ["delivery.zip", "result/ComfyUI_00062.glb"])
    _skill(tmp_path, "model-3d-wolverine", ["deliver.package", "media.image", "media.workflow", "review.panel", "review.expert", "3d.refine"],
           ["delivery.zip", "result/ComfyUI_00067.glb", "result/image_1.png"])
    _skill(tmp_path, "cap-review-panel", ["review.panel"], [])
    _skill(tmp_path, "cap-deliver-package", ["deliver.package"], ["delivery.zip"])
    _skill(tmp_path, "cap-software-generate", ["software.generate"], [])
    _skill(tmp_path, "cap-media-image", ["media.image"], ["result/image_1.png"])
    _skill(tmp_path, "son-annonce", ["audio.inspect", "review.panel"], ["annonce.wav"])


def _plan(*caps):
    return [{"key": f"t{i}", "capability": c} for i, c in enumerate(caps)]


def _names(tasks):
    return {n for t in tasks for n in (t.get("params") or {}).get("skills", [])}


def test_an_audio_plan_gets_no_3d_skill_but_keeps_the_transversal_ones(tmp_path):
    _bank(tmp_path)
    tasks = _plan("audio.inspect", "review.panel", "deliver.package")
    trace: list = []
    attached = capability_engine.attach_skills(tmp_path, tasks, domain="product", trace=trace)
    assert {"modele-3d", "model-3d-wolverine"}.isdisjoint(attached) and {"modele-3d", "model-3d-wolverine"}.isdisjoint(_names(tasks))
    assert {"cap-review-panel", "cap-deliver-package"} <= set(attached)
    assert {x["skill"] for x in trace} >= {"modele-3d", "model-3d-wolverine"} and all("bound to" in x["excluded"] for x in trace)  # traceable


def test_a_2d_or_software_plan_gets_no_3d_skill(tmp_path):
    _bank(tmp_path)
    request = "Réalise une animation 2D en boucle, une méduse en SVG"
    tasks = _plan("software.generate", "review.panel", "deliver.package")
    domain = product._infer_domain(request, tasks)
    assert domain != "3d"
    attached = capability_engine.attach_skills(tmp_path, tasks, domain=domain)
    assert {"modele-3d", "model-3d-wolverine"}.isdisjoint(attached) and "cap-software-generate" in attached
    image = _plan("media.image", "review.panel", "deliver.package")
    got = capability_engine.attach_skills(tmp_path, image, domain="image")
    assert {"modele-3d", "model-3d-wolverine"}.isdisjoint(got) and "cap-media-image" in got


def test_a_3d_plan_keeps_its_3d_skills(tmp_path):
    _bank(tmp_path)
    by_domain = _plan("media.workflow", "review.panel", "deliver.package")
    assert {"modele-3d", "model-3d-wolverine"} <= set(capability_engine.attach_skills(tmp_path, by_domain, domain="3d"))
    by_step = _plan("media.workflow", "3d.refine", "review.expert")  # the plan itself does 3D work, whatever its declared domain says
    assert {"modele-3d", "model-3d-wolverine"} <= set(capability_engine.attach_skills(tmp_path, by_step, domain="product"))


def test_an_audio_skill_goes_to_audio_work_only(tmp_path):
    _bank(tmp_path)
    assert "son-annonce" in capability_engine.attach_skills(tmp_path, _plan("audio.inspect", "review.panel"), domain="music")
    assert "son-annonce" not in capability_engine.attach_skills(tmp_path, _plan("software.generate", "review.panel"), domain="application")


def test_a_skill_the_model_picked_for_the_wrong_work_is_dropped_whatever_the_model(tmp_path):
    _bank(tmp_path)
    for picked in (["modele-3d"], ["model-3d-wolverine", "cap-review-panel"], []):  # three different "models" choosing differently
        tasks = _plan("audio.inspect", "review.panel")
        for t in tasks:
            t["params"] = {"skills": list(picked)} if picked else {}
        attached = capability_engine.attach_skills(tmp_path, tasks, extra=picked, domain="product")
        assert {"modele-3d", "model-3d-wolverine"}.isdisjoint(attached) and {"modele-3d", "model-3d-wolverine"}.isdisjoint(_names(tasks))
    same = [capability_engine.attach_skills(tmp_path, _plan("audio.inspect", "review.panel", "deliver.package"), domain="product") for _ in range(2)]
    assert same[0] == same[1]  # the answer does not depend on who planned


def test_the_context_of_an_audio_plan_is_smaller_without_3d_skills(tmp_path):
    _bank(tmp_path)
    tasks = _plan("audio.inspect", "review.panel", "deliver.package")
    capability_engine.attach_skills(tmp_path, tasks, domain="product")
    with_filter = skill_docs.prompt_size(tmp_path, sorted(_names(tasks)))
    everything = skill_docs.prompt_size(tmp_path, [d.name for d in skill_docs.list_all(tmp_path)])
    assert sum(with_filter.values()) < sum(everything.values())


def test_without_a_known_plan_domain_old_behaviour_for_unbound_skills_is_unchanged(tmp_path):
    _bank(tmp_path)
    tasks = _plan("software.generate", "deliver.package")
    attached = capability_engine.attach_skills(tmp_path, tasks)
    assert {"cap-software-generate", "cap-deliver-package"} <= set(attached)
