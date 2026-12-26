"""Overview triage (16 Dec 2026): what needs the user, grouped by ROOT cause, and what the graphics card can take.

From the review of the Overview page: « trop d'informations ont le même poids visuel » and « la carte graphique doit
devenir un indicateur de disponibilité ». Two pure functions, no I/O, tested here before the code:

  triage(problems, special, decisions, code)  -> {"level", "headline", "items": [...]}
  gpu_availability(gpu, special, bench)       -> {"state", "label", "free_mb", "loaded", "waiting", "risk"}

Real data of 15-16 Dec: ONE failed task (« Repair after failed test ») blocked 8 others: 11 'problems' were one cause.
"""

import pytest

from usine import overview_triage as T


def task(tid, ticket, title, status, reason="", cap="software.test", depends=()):
    return {
        "id": tid,
        "ticket_id": ticket,
        "ticket_title": f"Ticket {ticket}",
        "title": title,
        "capability": cap,
        "status": status,
        "status_reason": reason,
        "depends_on": list(depends),
    }


# ------------------------------------------------------------------ root cause


def test_a_chain_of_blocked_tasks_is_one_item_with_the_failed_task_as_root():
    problems = [
        task("t1", "A", "Repair after failed test (round 2)", "failed", "every capable component already failed"),
        task("t2", "A", "Run the tests (round 3)", "blocked", "dependency 'Repair after failed test (round 2)' is failed", depends=["t1"]),
        task("t3", "A", "Check the balance", "blocked", "dependency 'Run the tests (round 3)' is blocked", depends=["t2"]),
        task("t4", "A", "Deliver", "blocked", "dependency 'Check the balance' is blocked", depends=["t3"]),
    ]
    out = T.triage(problems, [], [], [])
    assert len(out["items"]) == 1
    item = out["items"][0]
    assert item["root_task"] == "t1" and item["blocked_count"] == 3
    assert "Repair after failed test" in item["title"] and item["ticket_id"] == "A"
    assert item["kind"] == "task_failed" and item["href"] == "#/tickets/A"


def test_two_separate_failures_are_two_items_and_the_one_blocking_more_comes_first():
    problems = [
        task("a1", "A", "Write the code", "failed", "boom"),
        task("a2", "A", "Test it", "blocked", "dependency 'Write the code' is failed", depends=["a1"]),
        task("b1", "B", "Other step", "failed", "boom"),
    ]
    out = T.triage(problems, [], [], [])
    assert [i["root_task"] for i in out["items"]] == ["a1", "b1"]
    assert [i["blocked_count"] for i in out["items"]] == [1, 0]


def test_a_blocked_task_whose_dependency_is_not_in_the_list_still_shows_up():
    problems = [task("x2", "A", "Orphan", "blocked", "dependency 'Gone' is failed", depends=["gone"])]
    out = T.triage(problems, [], [], [])
    assert len(out["items"]) == 1 and out["items"][0]["root_task"] == "x2"


def test_the_reason_is_in_plain_words_and_short():
    problems = [task("t1", "A", "Repair", "failed", "every capable component already failed (3); last error: gpt-oss:20b could not produce valid JSON for coder " + "x" * 400)]
    item = T.triage(problems, [], [], [])["items"][0]
    assert len(item["reason"]) <= 200 and "gpt-oss:20b" in item["reason"]


# ------------------------------------------------------------------ the other things that need a person


def test_an_open_decision_is_an_item_and_comes_before_a_failure():
    problems = [task("t1", "A", "Write", "failed", "boom")]
    decisions = [{"id": "d1", "ticket_id": "B", "ticket_title": "Cards", "question": "Split this request into 2 child tickets?\n- regles: Règles"}]
    out = T.triage(problems, [], decisions, [])
    assert [i["kind"] for i in out["items"]] == ["decision", "task_failed"]
    assert out["items"][0]["title"].startswith("Split this request") and "\n" not in out["items"][0]["title"]


def test_code_tickets_waiting_for_validation_and_blocked_are_items():
    code = [{"project": "regnes", "a_valider": [{"id": "U10", "titre": "Cartes"}, {"id": "U11", "titre": "Effets"}], "bloques": [{"id": "U12", "titre": "Test", "raison": "stagnation"}]}]
    out = T.triage([], [], [], code)
    kinds = [i["kind"] for i in out["items"]]
    assert kinds.count("to_validate") == 1 and kinds.count("code_blocked") == 1
    v = next(i for i in out["items"] if i["kind"] == "to_validate")
    assert v["count"] == 2 and v["href"] == "#/valider/regnes"


def test_a_failed_special_request_is_an_item_but_not_when_its_ticket_is_already_a_problem():
    special = [
        {"ticket_id": "A", "title": "CSV", "status": "failed", "cause": "les tests du programme échouent encore", "cause_detail": "dep"},
        {"ticket_id": "B", "title": "Dragon", "status": "failed", "cause": "le modèle n'a pas répondu", "cause_detail": ""},
        {"ticket_id": "C", "title": "Vidéo", "status": "done"},
    ]
    problems = [task("t1", "A", "Repair", "failed", "boom")]
    out = T.triage(problems, special, [], [])
    tickets = [i["ticket_id"] for i in out["items"]]
    assert tickets.count("A") == 1 and "B" in tickets and "C" not in tickets
    assert next(i for i in out["items"] if i["ticket_id"] == "A")["kind"] == "task_failed"


def test_the_same_ticket_never_appears_twice_even_with_a_decision_and_a_failure():
    problems = [task("t1", "A", "Write", "failed", "boom")]
    decisions = [{"id": "d1", "ticket_id": "A", "ticket_title": "T", "question": "Q?"}]
    out = T.triage(problems, [], decisions, [])
    assert [i["kind"] for i in out["items"]] == ["decision", "task_failed"]


# ------------------------------------------------------------------ the global level


def test_nothing_to_do_is_calm_and_says_so():
    out = T.triage([], [], [], [])
    assert out["level"] == "ok" and out["items"] == [] and "rien" in out["headline"].lower()


def test_a_decision_makes_the_level_attention_and_a_failure_makes_it_problem():
    d = [{"id": "d1", "ticket_id": "B", "ticket_title": "T", "question": "Q?"}]
    assert T.triage([], [], d, [])["level"] == "attention"
    assert T.triage([task("t1", "A", "W", "failed", "boom")], [], [], [])["level"] == "problem"
    assert T.triage([task("t1", "A", "W", "failed", "boom")], [], d, [])["level"] == "problem"


def test_the_headline_counts_items_not_blocked_tasks():
    problems = [task("t1", "A", "W", "failed", "boom")] + [task(f"b{i}", "A", f"B{i}", "blocked", "dependency 'W' is failed", depends=["t1"]) for i in range(8)]
    out = T.triage(problems, [], [], [])
    assert len(out["items"]) == 1 and "1" in out["headline"] and "8" not in out["headline"]


# ------------------------------------------------------------------ the graphics card as an availability indicator

CARD_FREE = {"name": "RTX 5070 Ti", "used_mb": 3000, "total_mb": 16303, "util": 5}
CARD_FULL = {"name": "RTX 5070 Ti", "used_mb": 15680, "total_mb": 16303, "util": 37}


def gpu(card=CARD_FULL, models=(("qwen3-coder:30b", 14555),), lease=None, media=None, programs=()):
    """Same shape as /api/overview: a loaded model is ALSO listed in `programs` (kind 'model'), as Ollama is in the real data."""
    progs = [{"name": "Ollama", "kind": "model", "vram_mb": sum(v for _, v in models), "util": 0.0}] if models else []
    return {
        "card": card,
        "models": [{"name": n, "vram_mb": v} for n, v in models],
        "lease": lease,
        "programs": progs + [dict(p) for p in programs],
        "media": media,
    }


def test_a_mostly_empty_card_is_available_and_says_how_much_is_free():
    a = T.gpu_availability(gpu(CARD_FREE, models=()), [], None)
    assert a["state"] == "free" and a["free_mb"] == 16303 - 3000 and a["risk"] == "none"


def test_a_card_nearly_full_with_a_model_loaded_is_busy_and_names_the_model():
    a = T.gpu_availability(gpu(), [], None)
    assert a["state"] == "busy" and a["loaded"] == ["qwen3-coder:30b"] and a["free_mb"] == 16303 - 15680


def test_comfyui_working_for_the_factory_makes_the_card_taken_by_media():
    a = T.gpu_availability(gpu(media={"sorte": "video", "titre": "Wombat"}), [], None)
    assert a["state"] == "media" and "vidéo" in a["label"].lower()


def test_a_lease_held_by_another_program_is_reported_as_reserved():
    a = T.gpu_availability(gpu(lease={"owner": "studio", "reason": "génération"}), [], None)
    assert a["state"] == "reserved" and "studio" in a["label"]


def test_the_model_bench_holding_the_card_is_reported():
    a = T.gpu_availability(gpu(), [], {"since": "08:12", "model": "gemma4"})
    assert a["state"] == "bench"


def test_requests_waiting_for_the_card_are_counted_in_order():
    special = [
        {"ticket_id": "A", "title": "Dragon", "state": "waiting_gpu", "status": "active"},
        {"ticket_id": "B", "title": "Vidéo", "state": "queued", "status": "active"},
        {"ticket_id": "C", "title": "Image", "state": "gpu", "status": "active"},
        {"ticket_id": "D", "title": "Fini", "state": "done", "status": "done"},
    ]
    a = T.gpu_availability(gpu(), special, None)
    assert a["waiting"] == ["Dragon", "Vidéo"]


@pytest.mark.parametrize(
    "card, models, programs, risk",
    [
        (CARD_FREE, (), (), "none"),
        (CARD_FULL, (("qwen3-coder:30b", 14555),), (), "high"),
        (CARD_FULL, (("qwen3-coder:30b", 14555),), ({"name": "ComfyUI", "kind": "comfy", "vram_mb": 6000, "util": 40},), "conflict"),
        ({"name": "x", "used_mb": 11000, "total_mb": 16303, "util": 10}, (("gpt-oss:20b", 10000),), (), "medium"),
    ],
)
def test_the_conflict_risk_follows_the_memory_and_the_two_big_programs(card, models, programs, risk):
    a = T.gpu_availability(gpu(card, models, programs=programs), [], None)
    assert a["risk"] == risk


def test_a_card_that_cannot_be_read_gives_an_unknown_state_not_a_crash():
    a = T.gpu_availability({"card": None, "models": [], "lease": None, "programs": []}, [], None)
    assert a["state"] == "unknown" and a["free_mb"] is None
    assert T.gpu_availability(None, [], None)["state"] == "unknown"


def test_the_code_board_gives_the_tickets_to_validate_as_plain_ids():
    """16/12: the board sends ids, not dicts: the whole overview page answered 500 ('str' object has no attribute 'get')."""
    items = T._code_items([{"project": "studio", "a_valider": ["U271", "U272"]}])
    assert items[0]["reason"] == "U271, U272"


def test_an_outside_comfy_job_is_not_presented_as_the_factories_own():
    a = T.gpu_availability(gpu(media={"sorte": "video", "titre": "Essai du contrôle visuel", "externe": True}), [], None)
    assert a["state"] == "media"
    assert "programme extérieur" in a["label"] and "Essai du contrôle visuel" in a["label"]
    assert "pour l'usine" not in a["label"].lower()
