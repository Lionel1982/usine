import json

from test_web import call, srv  # noqa: F401

from usine import atelier
from usine.contracts import Task, TaskStatus, Ticket, TicketStatus


def _broken(u, base):
    tid = call(base, "/api/requests", {"text": "Nouvelle série de cartes"})["ticket"]["id"]
    task = u.store.find(Task, ticket_id=tid)[0]
    u.engine._set_task(task, TaskStatus.FAILED, "answer truncated")
    u.engine._set_ticket_status(tid, TicketStatus.FAILED, "no task can progress")
    return tid


def test_analysis_blocks_until_the_verdict_and_the_workshop_reads_the_request(srv, tmp_path):  # noqa: F811
    u, base = srv
    tid = _broken(u, base)
    assert call(base, f"/api/subjects/{tid}", {"action": "analyse"})["analyse"] == "demandee"
    line = json.loads(atelier.requests_file(u.settings.home).read_text(encoding="utf-8").splitlines()[-1])
    assert line["sujet"] == tid and line["demande"] == "analyse"
    try:
        call(base, f"/api/subjects/{tid}", {"action": "resume"})
        raise AssertionError("resumed during the analysis")
    except AssertionError as e:
        assert "400" in str(e)
    call(base, f"/api/subjects/{tid}", {"action": "verdict", "text": "le codeur coupe sa réponse"})
    assert call(base, f"/api/subjects/{tid}", {"action": "corriger"})["correction"] == "demandee"


def test_set_aside_leaves_the_trouble_list_and_resume_retries(srv):  # noqa: F811
    u, base = srv
    tid = _broken(u, base)
    assert any(i["ticket_id"] == tid for i in call(base, "/api/overview")["triage"]["items"])
    call(base, f"/api/subjects/{tid}", {"action": "backlog"})
    assert not any(i.get("ticket_id") == tid for i in call(base, "/api/overview")["triage"]["items"])
    assert [s["atelier"] for s in call(base, "/api/subjects") if s["ticket_id"] == tid] == [{"backlog": True}]
    call(base, f"/api/subjects/{tid}", {"action": "resume"})
    assert u.store.require(Ticket, tid).status != TicketStatus.FAILED
    assert atelier.subject(u.settings.home, tid) == {}


def test_auto_gives_one_new_try_per_code_version_and_manual_none(srv):  # noqa: F811
    u, base = srv
    from usine.web import Api

    tid = _broken(u, base)
    api = Api(u)
    assert call(base, "/api/modes", {"project": "demandes", "mode": "manuel"})["demandes"] == "manuel"
    assert api.auto_retry("v1") == []
    call(base, "/api/modes", {"project": "demandes", "mode": "auto"})
    assert api.auto_retry("v1") == [tid]
    task = u.store.find(Task, ticket_id=tid)[0]
    u.engine._set_task(task, TaskStatus.FAILED, "again")
    u.engine._set_ticket_status(tid, TicketStatus.FAILED, "again")
    assert api.auto_retry("v1") == []
    assert not atelier.may_try(u.settings.home, tid, None, "v2")  # too soon after the last try
    assert atelier.may_try(u.settings.home, tid, None, "v2", now=10**12)


def test_the_same_code_gets_two_more_tries_then_waits_and_says_so(tmp_path):
    home = tmp_path
    assert atelier.may_try(home, "t", None, "v1", now=10**9)
    assert not atelier.may_try(home, "t", None, "v1", now=10**9 + 3600)  # too soon
    assert atelier.may_try(home, "t", None, "v1", now=10**9 + 4 * 3600)
    assert atelier.may_try(home, "t", None, "v1", now=10**9 + 8 * 3600)
    assert not atelier.may_try(home, "t", None, "v1", now=10**9 + 20 * 3600)  # used up
    assert "épuisés" in atelier.why_waiting(home, "t")
    assert "Relance auto" in atelier.why_waiting(home, "never")
