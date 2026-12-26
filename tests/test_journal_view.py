"""Journal view (16 Dec 2026): what the factory decided, delivered, was blocked on, and what changed.

Review of the Overview: « je veux pouvoir suivre l'autonomie réelle de l'Usine, pas simplement son activité ».
Two sources, one list of entries:
  - the platform `events` table (511 events: 187 task.status, 54 run.started... mostly noise);
  - the code factory's journal.jsonl (8 534 lines in 3 weeks: 985 duree_phase, 958 dev, 902 controles...).
Only SIGNIFICANT events become entries. Pure functions, no I/O: the real shapes of the events are reproduced below.
"""

from datetime import UTC

import pytest

from usine import journal_view as J


def pev(type_, summary="", ticket_id="tkt_A", task_id=None, ts="2026-12-16T08:00:00+00:00", source="engine", data=None, id_=1):
    return {"id": id_, "ts": ts, "type": type_, "summary": summary, "ticket_id": ticket_id, "task_id": task_id, "source": source, "data": data or {}}


def cev(etape=None, t="2026-12-16 08:13:06", **kw):
    row = {"t": t, **kw}
    if etape:
        row["etape"] = etape
    return row


# ------------------------------------------------------------------ the noise is dropped


@pytest.mark.parametrize("type_", ["task.status", "task.created", "run.started", "task.waiting", "plan.changed", "request.status", "request.created", "ticket.created", "ticket.revised"])
def test_platform_noise_never_becomes_an_entry(type_):
    assert J.from_platform([pev(type_, "x")]) == []


@pytest.mark.parametrize(
    "etape", ["duree_phase", "dev", "controles", "lint", "progres", "non_regression", "non_regression_reference", "architecte", "relecture", "audit_mineurs", "capture", "resync", "design", "regles", "preuve", "verificateur"]
)
def test_code_factory_noise_never_becomes_an_entry(etape):
    assert J.from_code([cev(etape, ticket="U01", essai=1)]) == []


# ------------------------------------------------------------------ platform events


def test_a_decision_opened_is_a_decided_entry_with_the_first_line_of_the_question_only():
    e = J.from_platform([pev("decision.opened", "Split this request into 2 child tickets?\n- regles: Règles du jeu", task_id="tsk_1")])[0]
    assert e["category"] == "decided" and e["actor"] == "système"
    assert e["title"] == "Split this request into 2 child tickets?" and "\n" not in e["title"]
    assert e["href"] == "#/tickets/tkt_A" and e["source"] == "platform"


def test_an_answered_decision_names_who_answered():
    e = J.from_platform([pev("decision.answered", "Quel type d'interface ? -> Interface Web (by the owner)", source="web", data={"choice": 2, "by": "the owner"})])[0]
    assert e["category"] == "decided" and e["actor"] == "vous" and "Interface Web" in e["title"]


def test_a_decomposition_and_a_resplit_are_decided_entries():
    got = J.from_platform([pev("ticket.decomposed", "2 child ticket(s) created", data={"children": ["a", "b"]}), pev("ticket.resplit", "work too big, ticket re-split: 22 tasks (max 15)")])
    assert [g["category"] for g in got] == ["decided", "decided"]
    assert got[0]["actor"] == "découpeur" and got[1]["actor"] == "moteur"


def test_a_failed_run_is_a_blocked_entry_attributed_to_its_component():
    e = J.from_platform([pev("run.failed", "Run the tests failed on builtin.software-tester: tests still failing", data={"component": "builtin.software-tester", "error": "tests still failing after 3 round(s)", "failure_kind": "component"})])[0]
    assert e["category"] == "blocked" and e["actor"] == "testeur" and "tests still failing" in e["detail"]


def test_an_environment_failure_is_not_presented_as_a_quality_failure():
    e = J.from_platform([pev("run.failed", "x failed", data={"component": "mcp.regnes", "error": "cannot start MCP server", "failure_kind": "environment"})])[0]
    assert e["category"] == "blocked" and e["kind_label"] == "environnement"


def test_a_ticket_done_is_delivered_and_a_ticket_failed_is_blocked_other_statuses_are_dropped():
    got = J.from_platform(
        [
            pev("ticket.status", "active -> done: all tasks finished", data={"from": "active", "to": "done"}),
            pev("ticket.status", "active -> failed: no task can progress", data={"from": "active", "to": "failed", "reason": "no task can progress"}),
            pev("ticket.status", "draft -> active: activated", data={"from": "draft", "to": "active"}),
            pev("ticket.status", "active -> waiting_decision: waiting", data={"from": "active", "to": "waiting_decision"}),
        ]
    )
    assert [g["category"] for g in got] == ["delivered", "blocked"]


def test_a_task_that_succeeded_is_dropped_but_the_last_delivery_task_counts():
    got = J.from_platform([pev("run.succeeded", "Understand the request done by builtin.planner", data={"component": "builtin.planner"}), pev("run.succeeded", "Package the result done by builtin.packager", data={"component": "builtin.packager"})])
    assert [g["actor"] for g in got] == ["emballeur"] and got[0]["category"] == "delivered"


def test_changes_project_status_and_priority_are_changed_entries():
    got = J.from_platform([pev("project.status", "project regnes-deck is connected", ticket_id=None, source="connection", data={"state": "connected", "previous": "not_connected"}), pev("ticket.priority", "priority 5 -> 0", data={"to": 0})])
    assert [g["category"] for g in got] == ["changed", "changed"]
    assert got[0]["href"] == "#/projects"


def test_a_deleted_ticket_is_a_changed_entry():
    assert J.from_platform([pev("ticket.deleted", "1 ticket(s) deleted by web")])[0]["category"] == "changed"


# ------------------------------------------------------------------ code factory journal


def test_a_ticket_written_by_the_writer_is_delivered_by_the_redacteur():
    e = J.from_code([cev("redacteur_ticket", item="E078", ticket="U270", essai=3)])[0]
    assert e["category"] == "delivered" and e["actor"] == "rédacteur" and "U270" in e["title"] and "E078" in e["title"]
    assert e["href"] == "#/code/studio/U270" and e["source"] == "code"


def test_a_validated_ticket_is_delivered_by_the_user():
    e = J.from_code([cev(None, ticket="U244", statut="fait", validation="tableau de bord", par="the owner", t="2026-12-16 09:52:10")])[0]
    assert e["category"] == "delivered" and e["actor"] == "vous" and "U244" in e["title"]


def test_a_ticket_waiting_for_validation_is_not_noise_it_is_a_changed_entry():
    e = J.from_code([cev(None, ticket="U10", statut="a_valider")])[0]
    assert e["category"] == "changed" and "à valider" in e["title"]


def test_a_blocked_ticket_says_why_in_plain_words():
    e = J.from_code([cev(None, ticket="U245", statut="bloque", raison="fichier_ignore_par_git", fichiers=["projets/diagnostic/plante.py"])])[0]
    assert e["category"] == "blocked" and "git" in e["detail"].lower() and "U245" in e["title"]
    loop = J.from_code([cev(None, ticket="U9", statut="bloque", raison="boucle", type="stagnation")])[0]
    assert "stagnation" in loop["detail"].lower() or "boucle" in loop["detail"].lower()


def test_a_blocked_ticket_without_a_known_reason_still_shows_up():
    e = J.from_code([cev(None, ticket="U9", statut="bloque")])[0]
    assert e["category"] == "blocked" and e["detail"]


def test_the_writer_abandon_carries_the_cause_recorded_since_the_reliability_work_and_old_ones_say_unknown():
    new = J.from_code([cev("redacteur_abandon", item="E004", echecs=2, cause="test_ne_compile_pas", causes={"test_ne_compile_pas": 3})])[0]
    old = J.from_code([cev("redacteur_abandon", item="E004", echecs=2)])[0]
    assert new["category"] == "blocked" and new["actor"] == "rédacteur" and "ne compile pas" in new["detail"]
    assert "cause non enregistrée" in old["detail"]


def test_the_planner_abandon_and_the_resplit_abandon_are_blocked_entries():
    got = J.from_code([cev("planificateur_abandon", item="T044", modele="gemma4"), cev("redecoupe_abandon", ticket="U268")])
    assert [g["actor"] for g in got] == ["planificateur", "découpeur"] and {g["category"] for g in got} == {"blocked"}


def test_a_decomposition_of_a_code_ticket_is_a_decided_entry():
    e = J.from_code([cev(None, ticket="U20", statut="decoupe")])[0]
    assert e["category"] == "decided" and e["actor"] == "découpeur"


def test_a_refused_validation_is_blocked_and_says_why():
    e = J.from_code([cev("validation_refusee", ticket="U215", par="the owner", raison="fusion refusée par git, rien n'a changé")])[0]
    assert e["category"] == "blocked" and "fusion refusée" in e["detail"]


def test_a_plan_written_is_a_decided_entry():
    e = J.from_code([cev("planificateur_plan", item="E078", modele="qwen3-coder:30b", essai=2)])[0]
    assert e["category"] == "decided" and e["actor"] == "planificateur" and "E078" in e["title"]


# ------------------------------------------------------------------ the list


def test_entries_of_both_sources_are_merged_newest_first():
    p = J.from_platform([pev("ticket.deleted", "x", ts="2026-12-16T07:00:00+00:00")])
    c = J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t="2026-12-16 09:30:00")])
    out = J.merge(p, c)
    assert [e["source"] for e in out] == ["code", "platform"]


def test_platform_times_with_an_explicit_offset_become_utc():
    p = J.from_platform([pev("ticket.deleted", "x", ts="2026-12-16T08:00:00+00:00")])[0]
    assert p["at"] == "2026-12-16T08:00:00Z"
    off = J.from_platform([pev("ticket.deleted", "x", ts="2026-12-16T09:00:00+01:00")])[0]
    assert off["at"] == "2026-12-16T08:00:00Z"


def test_code_times_are_utc_instants_and_keep_their_order():
    a = J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t="2026-12-16 09:00:00")])[0]
    b = J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t="2026-12-16 09:30:00")])[0]
    assert a["at"].endswith("Z") and len(a["at"]) == 20
    assert b["at"] > a["at"]


def test_local_code_time_is_converted_with_the_machine_offset_of_that_very_date_winter_and_summer():
    """No assumption about the zone: the expected value uses the machine's own offset for each date, so it holds anywhere
    (+1 in December and +2 in July on this PC in Europe/Paris, 0 and 0 on a machine in UTC)."""
    from datetime import datetime

    for stamp in ("2026-12-16 09:00:00", "2026-07-01 12:00:00"):
        local = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        expected = (local - local.astimezone().utcoffset()).strftime("%Y-%m-%dT%H:%M:%SZ")
        got = J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t=stamp)])[0]["at"]
        assert got == expected, stamp


def test_the_two_sources_are_comparable_on_one_clock():
    """08:00 UTC on the platform and the same instant written locally by the code factory sort together, whatever the machine zone."""
    from datetime import datetime

    utc = datetime(2026, 12, 16, 8, 0, 0, tzinfo=UTC)
    local_text = utc.astimezone().strftime("%Y-%m-%d %H:%M:%S")  # what time.strftime would have written at that instant
    p = J.from_platform([pev("ticket.deleted", "x", ts=utc.isoformat())])[0]
    c = J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t=local_text)])[0]
    assert p["at"] == c["at"] == "2026-12-16T08:00:00Z"


def test_filtering_by_category_and_actor_and_a_limit():
    entries = J.merge(
        J.from_platform([pev("ticket.decomposed", "x", id_=1, ts="2026-12-16T06:00:00+00:00"), pev("ticket.deleted", "y", id_=2, ts="2026-12-16T07:00:00+00:00")]),
        J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t="2026-12-16 09:30:00"), cev("redacteur_abandon", item="E2", echecs=1, t="2026-12-16 09:40:00")]),
    )
    assert {e["category"] for e in J.select(entries, category="blocked")} == {"blocked"}
    assert [e["actor"] for e in J.select(entries, actor="rédacteur")] == ["rédacteur", "rédacteur"]
    assert len(J.select(entries, limit=2)) == 2
    assert J.select(entries, category="decided", actor="découpeur")[0]["actor"] == "découpeur"


def test_the_summary_counts_each_category_and_lists_the_actors_that_appear():
    entries = J.merge(
        J.from_platform([pev("ticket.decomposed", "x", id_=1), pev("ticket.deleted", "y", id_=2)]),
        J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1), cev("redacteur_abandon", item="E2", echecs=1)]),
    )
    s = J.summary(entries)
    assert s["counts"] == {"delivered": 1, "decided": 1, "blocked": 1, "changed": 1}
    assert set(s["actors"]) == {"découpeur", "système", "rédacteur"}


def test_a_row_that_cannot_be_read_is_skipped_not_fatal():
    assert J.from_code([{"t": "bad"}, {"etape": "redacteur_ticket"}, None, {"etape": "redacteur_ticket", "t": "pas une date", "ticket": "U1", "item": "E1"}]) == []
    assert J.from_platform([{"type": "ticket.deleted"}, None, {"type": "ticket.deleted", "ts": "n'importe quoi"}]) == []


# ------------------------------------------------------------------ real data of 16 Dec: 938 entries, 628 « blocked », the same sentence 11 times


def test_the_user_is_one_actor_whatever_the_source_calls_them():
    """The platform writes « the owner » (the name in the answer), the code factory « the owner » (par), the page « vous »: one actor."""
    got = J.merge(
        J.from_platform([pev("decision.answered", "Q -> A (by the owner)", data={"by": "the owner"}), pev("ticket.priority", "p", id_=2)]),
        J.from_code([cev(None, ticket="U1", statut="fait", validation="x", par="the owner", t="2026-12-16 09:52:10")]),
    )
    assert {e["actor"] for e in got} == {"vous"}


def test_the_same_blocked_item_repeated_becomes_one_line_with_a_count():
    rows = [cev("planificateur_abandon", item="E177", modele="gemma4", t=f"2026-12-1{d} 0{h}:00:00") for d in (4, 5) for h in (1, 2, 3)]
    out = J.collapse(J.from_code(rows))
    assert len(out) == 1
    assert out[0]["count"] == 6 and out[0]["title"] == "E177 : pas de plan"
    assert out[0]["first_at"] < out[0]["at"]  # the line shows the LAST time and keeps the first


def test_collapse_never_merges_different_items_actors_or_categories():
    rows = J.from_code([cev("planificateur_abandon", item="E1", modele="g", t="2026-12-16 09:00:00"), cev("planificateur_abandon", item="E2", modele="g", t="2026-12-16 09:01:00")])
    rows += J.from_code([cev("redacteur_abandon", item="E1", echecs=1, t="2026-12-16 09:02:00")])
    out = J.collapse(rows)
    assert len(out) == 3 and all(e["count"] == 1 for e in out)


def test_collapse_only_merges_blocked_entries_a_repeated_delivery_stays_visible():
    rows = J.from_code([cev("redacteur_ticket", item="E1", ticket="U1", essai=1, t="2026-12-16 09:00:00"), cev("redacteur_ticket", item="E1", ticket="U2", essai=1, t="2026-12-16 09:10:00")])
    assert len(J.collapse(rows)) == 2


def test_repeated_demand_failures_of_one_ticket_are_one_line_and_two_tickets_stay_two():
    evs = [pev("ticket.status", "x", ticket_id="tkt_A", data={"to": "failed", "reason": "no task can progress"}, ts=f"2026-12-16T0{h}:00:00+00:00", id_=h) for h in (1, 2, 3)]
    evs += [pev("ticket.status", "x", ticket_id="tkt_B", data={"to": "failed", "reason": "no task can progress"}, ts="2026-12-16T04:00:00+00:00", id_=9)]
    out = J.collapse(J.from_platform(evs))
    assert sorted((e["href"], e["count"]) for e in out) == [("#/tickets/tkt_A", 3), ("#/tickets/tkt_B", 1)]


def test_the_summary_counts_distinct_subjects_not_repeats():
    rows = J.from_code([cev("planificateur_abandon", item="E177", modele="g", t=f"2026-12-16 0{h}:00:00") for h in range(1, 6)])
    assert J.summary(J.collapse(rows))["counts"]["blocked"] == 1
