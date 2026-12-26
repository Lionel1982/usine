"""Epic-level merge rule and the "a step must change something observable" rule
(docs/spec-workflow-roles-and-lineage.md, section 4)."""

import pytest

from usine.contracts import Ticket
from usine.templates import (
    CODE_REVIEW,
    ENGINE_ONLY,
    IMPLEMENT,
    MAX_CHILDREN_PER_EPIC,
    MERGE,
    TemplateError,
    apply_epic_template,
    apply_template,
)


def child(cid, project):
    return {"id": cid, "project_id": project}


def merges(res):
    return [s for s in res.steps if s["role"] == MERGE]


def test_two_stories_of_one_project_get_an_epic_merge_verify():
    res = apply_epic_template([child("tkt_a", "regnes"), child("tkt_b", "regnes")])
    [m] = merges(res)
    assert sorted(m["depends_on"]) == ["tkt_a", "tkt_b"]
    assert m["project"] == "regnes" and m["scope"] == "epic"
    assert res.corrections


def test_one_story_per_project_gets_no_merge():
    res = apply_epic_template([child("tkt_a", "regnes"), child("tkt_b", "calc")])
    assert merges(res) == [] and res.corrections == []


def test_one_merge_per_project_with_two_or_more_stories():
    res = apply_epic_template(
        [child("tkt_a", "regnes"), child("tkt_b", "regnes"), child("tkt_c", "regnes"), child("tkt_d", "calc"), child("tkt_e", "calc"), child("tkt_f", "web")]
    )
    got = {m["project"]: sorted(m["depends_on"]) for m in merges(res)}
    assert got == {"calc": ["tkt_d", "tkt_e"], "regnes": ["tkt_a", "tkt_b", "tkt_c"]}


def test_existing_epic_merge_is_completed_not_duplicated():
    existing = {"id": "tsk_m", "role": MERGE, "title": "merge", "project": "regnes", "depends_on": ["tkt_a"]}
    res = apply_epic_template([child("tkt_a", "regnes"), child("tkt_b", "regnes")], [existing])
    [m] = merges(res)
    assert m["id"] == "tsk_m" and sorted(m["depends_on"]) == ["tkt_a", "tkt_b"]
    assert existing["depends_on"] == ["tkt_a"]  # input not mutated


def test_children_without_project_use_the_default_or_are_left_out():
    kids = [child("tkt_a", None), child("tkt_b", None)]
    assert merges(apply_epic_template(kids)) == []
    [m] = merges(apply_epic_template(kids, default_project="regnes"))
    assert sorted(m["depends_on"]) == ["tkt_a", "tkt_b"]


def test_ticket_objects_are_accepted():
    a = Ticket(title="Elves", project_id="regnes")
    b = Ticket(title="Water folk", project_id="regnes")
    [m] = merges(apply_epic_template([a, b]))
    assert sorted(m["depends_on"]) == sorted([a.id, b.id])


def test_too_many_children_refused():
    with pytest.raises(TemplateError):
        apply_epic_template([child(f"tkt_{i}", "p") for i in range(MAX_CHILDREN_PER_EPIC + 1)])


def test_review_only_chain_longer_than_two_is_refused():
    steps = [
        {"id": "i", "role": IMPLEMENT},
        {"id": "r1", "role": CODE_REVIEW, "depends_on": ["i"]},
        {"id": "r2", "role": CODE_REVIEW, "depends_on": ["r1"]},
        {"id": "r3", "role": CODE_REVIEW, "depends_on": ["r2"]},
        {"id": "a", "role": "software.verify", "depends_on": ["r3"]},
    ]
    with pytest.raises(TemplateError, match="review-only chain"):
        apply_template(steps, ENGINE_ONLY)


def test_review_chain_of_two_is_accepted():
    steps = [
        {"id": "i", "role": IMPLEMENT},
        {"id": "r1", "role": CODE_REVIEW, "depends_on": ["i"]},
        {"id": "r2", "role": CODE_REVIEW, "depends_on": ["r1"]},
        {"id": "a", "role": "software.verify", "depends_on": ["r2"]},
    ]
    res = apply_template(steps, ENGINE_ONLY)
    assert len(res.by_role(CODE_REVIEW)) == 2
