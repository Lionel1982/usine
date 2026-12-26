"""23/12 (Opus 5.6 analysis): learn only from real productions, remember refused plans, tell them to the next plan."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from usine import memory, outcome, plan_ledger, skill_docs
from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus, TicketStatus


@pytest.fixture
def u(tmp_path):
    app = build(load(tmp_path / "home"))
    yield app
    app.close()


def _done(u, title, deliverable: bool):
    t = u.engine.create_ticket(title)
    t.status = TicketStatus.DONE
    u.store.put(t)
    u.store.put(Task(ticket_id=t.id, title="Make it", capability="software.generate", status=TaskStatus.SUCCEEDED))
    if deliverable:
        u.artifacts.put_bytes("app/index.html", b"<html><body>ok</body></html>", ticket_id=t.id)
    return t


# ------------------------------------------------------------------ 1. a done ticket is not a success
def test_a_done_ticket_without_deliverable_teaches_nothing(u):
    bad = _done(u, "Rien livre", deliverable=False)
    good = _done(u, "Un site livre", deliverable=True)
    assert outcome.for_ticket(u.store, bad.id)["outcome"] == outcome.EXECUTED
    assert not outcome.teaches(u.store, bad.id) and outcome.teaches(u.store, good.id)
    assert memory.remember(u.store, u.settings.home, bad.id) is None
    assert memory.remember(u.store, u.settings.home, good.id)["ticket_id"] == good.id
    with pytest.raises(ValueError, match="cannot teach"):
        skill_docs.propose_from_ticket(u.store, u.settings.home, bad.id)
    assert skill_docs.propose_from_ticket(u.store, u.settings.home, good.id).source_run == good.id


def test_collect_finished_keeps_failed_productions_out_of_memory_and_skills(u):
    ids = [_done(u, f"ok {i}", True).id for i in range(3)] + [_done(u, f"vide {i}", False).id for i in range(2)]
    host = SimpleNamespace(engine=u.engine, home=u.settings.home, store=u.store)
    assert sorted(e["ticket_id"] for e in memory.collect_finished(host)) == sorted(ids[:3])
    assert sorted(d.source_run for d in skill_docs.collect_finished(host)) == sorted(ids[:3])


# ------------------------------------------------------------------ 2. the ledger of refused plans
def test_normalize_makes_the_same_cause_meet():
    a = "\n\nYour plan was rejected: task 'Rendu multi-vues 3D' uses {attachment:2} but the request has 0 files."
    b = "\n\nYour plan was rejected: task 'Autre etape' uses {attachment:1} but the request has 1 files."
    ka, _ = plan_ledger.normalize(a)
    kb, _ = plan_ledger.normalize(b)
    assert ka == kb and "attachment" not in ka or ka == kb


def test_the_most_seen_reasons_of_the_last_days_are_told_to_the_first_attempt(u):
    s = u.store
    now = time.time()
    for _ in range(3):
        plan_ledger.record_rejection(s, "Your plan was rejected: task 'A' uses software.verify without params.command.", "t1", now - 3600)
    plan_ledger.record_rejection(s, "Your plan was rejected: depends_on unknown task 'x9'.", "t2", now - 7200)
    plan_ledger.record_rejection(s, "Your plan was rejected: old reason from last week.", "t3", now - 10 * 86400)
    block = plan_ledger.known_block(s, now=now)
    assert "refused 3x" in block and "software.verify" in block and "unknown task" in block and "last week" not in block
    assert block.index("refused 3x") < block.index("refused 1x")  # most seen first
    assert plan_ledger.known_block(u.store, now=now + 30 * 86400) == ""  # everything is old: nothing to say


def test_stats_give_the_first_try_rate(u):
    for a in (0, 0, 1, None):
        plan_ledger.record_result(u.store, a)
    st = plan_ledger.stats(u.store)
    assert (st["plans"], st["first_try"], st["second_try"], st["failed"], st["first_try_rate"]) == (4, 2, 1, 1, 0.5)


def test_the_planner_gets_known_refusals_in_its_first_prompt_and_records_new_ones(u):
    from usine.builtins import planner

    plan_ledger.record_rejection(u.store, "Your plan was rejected: depends_on unknown task 'zz'.", "t0")
    seen = []

    def fake_ask_json(ctx, role, prompt, schema, **kw):
        seen.append(prompt)
        raise RuntimeError("stop after the first prompt")

    old = planner.ask_json
    planner.ask_json = fake_ask_json
    try:
        t = u.engine.create_ticket("Un site simple")
        ctx = SimpleNamespace(
            inputs={"request": "Un site simple", "project_id": None, "attachments": []}, params={"replan": "x"},
            catalogue={"software.generate": {}}, settings=u.settings, artifacts=u.artifacts,
            task=SimpleNamespace(id="tsk_x", ticket_id=t.id), gate=None,
        )
        with pytest.raises(RuntimeError):
            planner.plan(ctx)
        ctx.params = {"replan": "x", "no_plan_ledger": True}
        with pytest.raises(RuntimeError):
            planner.plan(ctx)
    finally:
        planner.ask_json = old
    [p for p in seen if "PLAN" in p]
    assert "PLANS REFUSED IN THE LAST DAYS" in seen[0] and "unknown task" in seen[0]
    assert "PLANS REFUSED IN THE LAST DAYS" not in seen[1]


def _refusing_planner(u, counts):
    """Run plan() with a model that always answers an unknown skill; returns (number of model calls, error text)."""
    from usine.builtins import planner

    calls = []

    def fake_ask_json(ctx, role, prompt, schema, **kw):
        calls.append(prompt)
        return {"skills": ["no-such-skill"], "tasks": []}

    seq = iter(counts)
    old = (planner.ask_json, planner._problem_count)
    planner.ask_json, planner._problem_count = fake_ask_json, lambda feedback: next(seq)
    try:
        t = u.engine.create_ticket("Un site simple")
        ctx = SimpleNamespace(
            inputs={"request": "Un site simple", "project_id": None, "attachments": []}, params={"replan": "x", "no_plan_ledger": True},
            catalogue={"software.generate": {}}, settings=u.settings, artifacts=u.artifacts,
            task=SimpleNamespace(id="tsk_y", ticket_id=t.id), gate=None,
        )
        with pytest.raises(RuntimeError) as err:
            planner.plan(ctx)
    finally:
        planner.ask_json, planner._problem_count = old
    return len(calls), str(err.value)


def test_a_third_plan_is_tried_only_when_the_second_came_closer(u):
    calls, text = _refusing_planner(u, [4, 2])  # 4 problems, then 2: closer, one more try
    assert calls == 3 and "[contrat]" in text
    calls, text = _refusing_planner(u, [2, 2])  # no progress: the model is not converging, stop at two
    assert calls == 2 and "[contrat]" in text


def test_a_refusal_counts_what_it_names():
    from usine.builtins import planner

    assert planner._problem_count("rejected: one problem") == 1
    assert planner._problem_count("rejected: a; b; c") == 3
    assert planner._problem_count("rejected:\n- a\n- b") == 2


def test_a_plan_that_failed_for_good_is_counted_by_its_kind(u):
    plan_ledger.record_result(u.store, None, "contrat")
    plan_ledger.record_result(u.store, None, "contrat")
    plan_ledger.record_result(u.store, 2)
    assert plan_ledger.stats(u.store)["failed_by"] == {"contrat": 2}


# ------------------------------------------------------------------ 3. diagnose before retrying
from usine import attempts, diagnosis, patterns  # noqa: E402


@pytest.mark.parametrize("text,cause,change", [
    ("- Split the request [plan.decompose]: last error: ollama HTTP 404: model 'gemma4-26b' not found", "config", False),
    ("project banc-05 is not configured with a root folder in usine.toml", "config", False),
    ("GPU r\u00e9serv\u00e9 : file ComfyUI occup\u00e9e", "infra", False),
    ("ollama did not answer within 600 s", "infra", False),
    ("budget temporel \u00e9puis\u00e9", "budget", False),
    ("delivery blocked: relevant artifacts lack an accepted quality control: result/image_1.png=uninspected", "packaging", False),
    ("qwen3-coder:30b could not produce valid JSON for coder", "model_output", False),
    ("the planner could not produce an executable plan Your plan was rejected: depends_on unknown task 'x'", "plan", True),
    ("something nobody has seen before", "unknown", True),
])
def test_diagnose_names_the_cause_and_whether_the_method_should_change(text, cause, change):
    d = diagnosis.diagnose(text)
    assert d["cause"] == cause and d["change_pattern"] is change and d["advice"]


def test_a_failure_that_is_not_the_plan_keeps_the_pattern_and_says_why(u):
    t = u.engine.create_ticket("Une image")
    before = patterns.pattern_of(u.store, t.id)
    row = attempts.begin_retry(u.store, t, [], ["- Faire l'image [media.image]: GPU r\u00e9serv\u00e9 : file ComfyUI occup\u00e9e"])
    assert row["retry"]["pattern"] == before and row["retry"]["diagnosis"]["cause"] == "infra"
    assert "m\u00eame m\u00e9thode" in row["retry"]["why"]


def test_a_pattern_already_tried_on_this_ticket_is_not_replayed(u):
    t = u.engine.create_ticket("Un plan difficile")
    bad = "the planner could not produce an executable plan Your plan was rejected: depends_on unknown task 'x'"
    first = attempts.begin_retry(u.store, t, [], [bad])["retry"]["pattern"]
    assert first != patterns.pattern_of(u.store, t.id)  # a plan failure still changes the method
    u.store.meta_set(attempts.KEY + t.id, {"comparison": {"done": True}})  # the first retry is over: a second failure
    u.store.put(u.store.require(type(t), t.id))
    second = attempts.begin_retry(u.store, t, [], [bad])["retry"]["pattern"]
    # the pattern now in use is still the original one (the data of the ticket did not change): the first retry's pattern is
    # not proposed again for the same cause only when it was recorded as tried
    tried = [h["pattern"] for h in u.store.meta_get(attempts.HISTORY + t.id)]
    assert len(tried) == 2 and second != tried[-1]

def test_plan_replay_summary_counts_by_variant():
    from usine import plan_replay

    rows = [
        {"variant": "without", "first_try": 0, "second_try": 1, "failed": 0, "seconds": 300},
        {"variant": "without", "first_try": 0, "second_try": 0, "failed": 1, "seconds": 500},
        {"variant": "with", "first_try": 1, "second_try": 0, "failed": 0, "seconds": 200},
        {"variant": "with", "first_try": 0, "second_try": 1, "failed": 0, "seconds": 400},
    ]
    s = plan_replay.summarize(rows)
    assert s["without"] == {"requests": 2, "first_try": 0, "second_try": 1, "refused": 1, "mean_seconds": 400}
    assert s["with"] == {"requests": 2, "first_try": 1, "second_try": 1, "refused": 0, "mean_seconds": 300}
def test_the_prompt_catalogue_shortens_external_tools_only():
    from usine.builtins import planner

    long_text = "Render a view of the scene. " + "Details about every option. " * 40
    catalogue = {"mcp.blender.render": {"description": long_text}, "photo.scene": {"description": long_text}}
    short = planner.catalogue_for_prompt(catalogue)
    assert len(short["mcp.blender.render"]) <= planner.EXTERNAL_DESCRIPTION_CHARS
    assert short["mcp.blender.render"].startswith("Render a view of the scene.")
    assert short["photo.scene"] == long_text  # the factory's own capabilities are kept whole
    assert planner.catalogue_for_prompt(catalogue, full=True)["mcp.blender.render"] == long_text
    assert planner._short_description("brief") == "brief"


def test_web_capture_gets_its_page_from_the_code_task():
    from usine.builtins import planner

    tasks = [
        {"id": "t1", "capability": "software.generate", "title": "Write the page", "depends_on": []},
        {"id": "t2", "capability": "export.web_capture", "title": "Capture", "depends_on": ["t1"], "inputs": {}},
    ]
    assert planner._repair_web_capture_page(tasks) == ["Capture"]
    assert tasks[1]["inputs"]["page"] == {"from_task": "t1"}
    # nothing to repair when the page is already wired, or when no task could have written it
    assert planner._repair_web_capture_page(tasks) == []
    lone = [{"id": "c", "capability": "export.web_capture", "title": "Capture", "depends_on": []}]
    assert planner._repair_web_capture_page(lone) == []

def test_a_from_attachment_reference_means_the_attached_file_and_never_crashes():
    from usine.builtins import planner

    raw = [{"key": "a", "title": "x", "capability": "media.image", "inputs": {"source": {"from": "attachment:1"}, "other": {"from": "{attachment:1}"}}}]
    tasks = planner.instantiate(raw, "req", ["art_1", "art_2"])
    assert tasks[0]["inputs"]["source"] == "art_2"
    assert tasks[0]["inputs"]["other"] == "art_2"
