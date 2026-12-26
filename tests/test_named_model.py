"""25/12: the 3D model is saved under the name the request gives it."""

from usine.builtins import planner as P


def test_the_single_model_step_gets_the_name_the_request_gives():
    tasks = [{"capability": "media.image", "params": {}}, {"capability": "media.workflow", "params": {"workflow": "w"}}]
    P._name_model_file(tasks, "Livrer : esquisses.png, concept_art.png, figurine.glb, STL/3MF, rapport.md.")
    assert tasks[1]["params"]["save_as"] == "result/figurine.glb"
    assert "save_as" not in tasks[0]["params"]


def test_nothing_is_named_when_the_request_names_no_model_or_two_steps_could_claim_it():
    one = [{"capability": "media.workflow", "params": {}}]
    P._name_model_file(one, "Une figurine, livrer README.md")
    assert "save_as" not in one[0]["params"]
    two = [{"capability": "media.workflow", "params": {}}, {"capability": "media.workflow", "params": {}}]
    P._name_model_file(two, "figurine.glb")
    assert all("save_as" not in t["params"] for t in two)
