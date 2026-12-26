"""Target tests for plan.decompose (docs/spec-ticket-hierarchy-and-decompose.md, section 5).

Expected to FAIL until the capability exists. The model is scripted: no GPU, no network.
"""


from usine.builtins import decompose as dec

TEN = "Create expansions: Elves, Water folk, Dwarves, Spectres, Zombies, Otters, Robots, Super heroes, Blob, Gym addicts."
ONE = "Fix the typo in the rules title."


def child(key, text=None, **kw):
    return {"key": key, "title": f"{key.title()} expansion", "request": text or f"Create the {key} card series for the game.", **kw}


class ScriptedModel:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    def __call__(self, prompt, schema=None, **kw):
        self.calls += 1
        return self.answers.pop(0)


# ------------------------------------------------------------------ width check


def test_enumeration_of_ten_items_is_wide_without_any_model_call():
    model = ScriptedModel()
    assert dec.width(TEN, ask=model) == "wide"
    assert model.calls == 0


def test_short_single_request_is_narrow_without_any_model_call():
    model = ScriptedModel()
    assert dec.width(ONE, ask=model) == "narrow"
    assert model.calls == 0


def test_long_ambiguous_request_uses_one_cheap_classification():
    model = ScriptedModel({"verdict": "unsure"})
    assert dec.width("x " * 400, ask=model) == "unsure"
    assert model.calls == 1


def test_extract_items_finds_the_enumerated_names():
    items = dec.extract_items(TEN)
    assert len(items) == 10 and "Elves" in items and "Gym addicts" in items


# ------------------------------------------------------------------ coverage rule (enforced in code)


def test_answer_missing_an_enumerated_item_is_rejected_with_its_name():
    names = ["Elves", "Water folk", "Dwarves"]
    request = "Create expansions: " + ", ".join(names) + "."
    short = {"rationale": "r", "children": [child("elves"), child("water-folk")]}
    problems = dec.check_coverage(request, short["children"])
    assert any("Dwarves" in p for p in problems)


def test_complete_answer_passes_coverage():
    request = "Create expansions: Elves, Dwarves."
    assert dec.check_coverage(request, [child("elves", "Create the Elves series"), child("dwarves", "Create the Dwarves series")]) == []


def test_retry_after_missing_item_then_accept():
    request = "Create expansions: Elves, Dwarves."
    first = {"rationale": "r", "children": [child("elves", "Create the Elves series"), child("other", "Create something else")]}
    second = {"rationale": "r", "children": [child("elves", "Create the Elves series"), child("dwarves", "Create the Dwarves series")]}
    model = ScriptedModel(first, second)
    out = dec.decompose_request(request, ask=model, max_retries=2)
    assert model.calls == 2 and [c["key"] for c in out["children"]] == ["elves", "dwarves"]


def test_scope_invention_is_rejected():
    request = "Create expansions: Elves, Dwarves."
    inventive = [child("elves", "Create the Elves series"), child("dwarves", "Create the Dwarves series"), child("pirates", "Create a Pirates series")]
    assert any("pirates" in p.lower() for p in dec.check_coverage(request, inventive))


def test_children_must_be_self_contained():
    problems = dec.check_coverage("Create expansions: Elves, Dwarves.", [child("elves", "do it"), child("dwarves", "do it")])
    assert problems


# ------------------------------------------------------------------ foundation child


def test_shared_prerequisite_adds_a_foundation_child_everyone_depends_on():
    kids = [child("elves"), child("dwarves")]
    out = dec.add_foundation(kids, shared="Extension format and test harness")
    keys = [c["key"] for c in out]
    assert keys[0] == "foundation"
    assert all(c.get("depends_on") == ["foundation"] for c in out[1:])


# ------------------------------------------------------------------ approval flow


def test_without_auto_approve_a_question_is_returned_and_nothing_is_created(tmp_path):
    from usine.app import build
    from usine.config import load

    u = build(load(tmp_path))
    req = u.engine.create_request(TEN)
    root = u.engine.intake(req.id)
    result = dec.run_decompose(u, root.id, TEN, ask=ScriptedModel({"rationale": "r", "children": [child(n) for n in "abcdefghij"]}), auto_approve=False)
    assert result.question is not None and len(result.question.options) >= 2
    assert u.store.find(type(root), parent_id=root.id) == []
    u.close()


def test_the_split_is_decided_alone_unless_the_settings_ask_for_a_human():
    from types import SimpleNamespace

    assert dec.AUTO_APPROVE_DEFAULT is True
    assert dec._setting(None, "decompose", "auto_approve", dec.AUTO_APPROVE_DEFAULT) is True
    manual = SimpleNamespace(decompose={"auto_approve": False})
    assert dec._setting(manual, "decompose", "auto_approve", dec.AUTO_APPROVE_DEFAULT) is False
