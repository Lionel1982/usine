"""FORM-001: the factory forms the agents a plan needs and does not have."""

from usine import agent_profiles, formation, staffing

CAT = {"software.generate": {"components": ["w"]}, "media.image": {"components": []}}


def _decision(home, raw):
    return staffing.normalise_decision(raw, home=home, request="un jeu", catalogue=CAT, task_capabilities=[])


def test_forms_unbacked_role_as_hypothesis_with_gaps(tmp_path):
    raw = {"primary_profession": {"profession_id": "game_designer", "title": "Game designer",
                                  "capabilities": ["software.generate", "media.image"]}}
    decision = _decision(tmp_path, raw)
    assert not decision["primary"]["profile_backed"]
    formed = formation.form_missing_agents(tmp_path, decision, "un jeu", ticket_id="t1")
    assert [f["agent_id"] for f in formed] == ["agent_game_designer"]
    profile = agent_profiles.load_profile(tmp_path, "agent_game_designer")
    assert profile["status"] == "hypothesis" and profile["methods"] == []
    assert profile["gaps"] == ["media.image"]
    # re-staffing now finds the agent; a second pass forms nothing
    again = _decision(tmp_path, raw)
    assert again["primary"]["agent_id"] == "agent_game_designer"
    assert formation.form_missing_agents(tmp_path, again, "un jeu") == []


def test_never_forms_without_capabilities_or_when_ambiguous_or_capped(tmp_path):
    assert formation.form_missing_agents(tmp_path, _decision(tmp_path, {"primary_profession": {"title": "Poete"}}), "x") == []
    for i in range(5):
        agent_profiles.create_initial(tmp_path, f"a{i}x", profession_id="dev", title="Dev", mandate="m")
    decision = _decision(tmp_path, {"primary_profession": {"profession_id": "dev", "capabilities": ["software.generate"]}})
    assert decision["state"] == "ambiguous"
    assert formation.form_missing_agents(tmp_path, decision, "x") == []
    roles = [{"profession_id": f"p{i}", "title": f"P{i}", "capabilities": ["software.generate"]} for i in range(6)]
    big = _decision(tmp_path, {"primary_profession": roles[0], "complementary_professions": roles[1:]})
    assert len(formation.form_missing_agents(tmp_path, big, "x")) == formation.MAX_FORMED_PER_PLAN
