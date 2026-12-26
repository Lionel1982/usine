"""GET /api/journal (16 Dec 2026): the Journal page reads both sources through one route.

  /api/journal?category=blocked&actor=rédacteur&limit=100  ->  {"entries": [...], "summary": {...}}

The code factory's journal.jsonl is read from the end only (8 534 lines, 2 MB in 3 weeks): never the whole file.
"""

import json
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.web import Api, make_handler


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield u, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    u.close()


def get(base, path, **q):
    url = base + path + (("?" + urllib.parse.urlencode(q)) if q else "")
    with urllib.request.urlopen(url) as r:
        return json.loads(r.read())


def write_code_journal(u, project, rows):
    d = u.settings.home / "repos" / project
    d.mkdir(parents=True, exist_ok=True)
    (d / "journal.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def test_an_empty_factory_returns_an_empty_journal_not_an_error(srv):
    u, base = srv
    j = get(base, "/api/journal")
    assert j["entries"] == [] and j["summary"]["counts"] == {"delivered": 0, "decided": 0, "blocked": 0, "changed": 0}


def test_platform_events_and_code_journal_come_back_merged(srv):
    u, base = srv
    u.engine.create_request("Make a dashboard", source="api", author="test")
    u.bus.emit("ticket.deleted", "1 ticket(s) deleted by web")
    write_code_journal(u, "studio", [{"t": "2026-12-16 09:30:00", "etape": "redacteur_ticket", "item": "E1", "ticket": "U1", "essai": 1}, {"t": "2026-12-16 09:31:00", "etape": "dev", "ticket": "U1", "essai": 1}])
    j = get(base, "/api/journal")
    sources = {e["source"] for e in j["entries"]}
    assert sources == {"platform", "code"}
    assert all(e["category"] in ("delivered", "decided", "blocked", "changed") for e in j["entries"])
    assert not any("dev" == e["title"] for e in j["entries"])  # the noise line of the code factory is not an entry


def test_the_code_journal_of_every_project_is_read_and_the_link_names_its_project(srv):
    u, base = srv
    write_code_journal(u, "regnes", [{"t": "2026-12-16 09:30:00", "etape": "redacteur_ticket", "item": "E9", "ticket": "R7", "essai": 2}])
    j = get(base, "/api/journal")
    assert j["entries"][0]["href"] == "#/code/regnes/R7"


def test_filters_by_category_and_actor_and_limit(srv):
    u, base = srv
    write_code_journal(
        u,
        "studio",
        [
            {"t": "2026-12-16 09:30:00", "etape": "redacteur_ticket", "item": "E1", "ticket": "U1", "essai": 1},
            {"t": "2026-12-16 09:40:00", "etape": "redacteur_abandon", "item": "E2", "echecs": 1, "cause": "test_ne_compile_pas", "causes": {"test_ne_compile_pas": 3}},
            {"t": "2026-12-16 09:50:00", "etape": "planificateur_abandon", "item": "T1", "modele": "gemma4"},
        ],
    )
    assert {e["category"] for e in get(base, "/api/journal", category="blocked")["entries"]} == {"blocked"}
    assert {e["actor"] for e in get(base, "/api/journal", actor="rédacteur")["entries"]} == {"rédacteur"}
    assert len(get(base, "/api/journal", limit="2")["entries"]) == 2
    s = get(base, "/api/journal", category="blocked")["summary"]
    assert s["counts"]["delivered"] == 1 and s["counts"]["blocked"] == 2  # the summary counts ALL entries, not only the filtered ones


def test_only_the_end_of_a_huge_code_journal_is_read(srv):
    u, base = srv
    rows = [{"t": "2026-11-25 08:00:00", "etape": "dev", "ticket": "U1", "essai": 1}] * 30000
    rows += [{"t": "2026-12-16 09:30:00", "etape": "redacteur_ticket", "item": "E1", "ticket": "U1", "essai": 1}]
    write_code_journal(u, "studio", rows)
    j = get(base, "/api/journal")
    assert [e["title"] for e in j["entries"]] == ["U1 écrit pour E1"]


def test_a_broken_line_in_the_code_journal_is_skipped(srv):
    u, base = srv
    d = u.settings.home / "repos" / "studio"
    d.mkdir(parents=True)
    (d / "journal.jsonl").write_text('{"t": "2026-12-16 09:30:00", "etape": "redacteur_ticket", "item": "E1", "ticket": "U1", "essai": 1}\n{pas du json\n', encoding="utf-8")
    assert len(get(base, "/api/journal")["entries"]) == 1


def test_a_subject_blocked_many_times_is_one_line_with_its_count_and_the_summary_counts_subjects(srv):
    u, base = srv
    rows = [{"t": f"2026-12-16 0{h}:00:00", "etape": "planificateur_abandon", "item": "E177", "modele": "gemma4"} for h in range(1, 6)]
    rows.append({"t": "2026-12-16 09:30:00", "etape": "redacteur_ticket", "item": "E1", "ticket": "U1", "essai": 1})
    write_code_journal(u, "studio", rows)
    j = get(base, "/api/journal")
    blocked = [e for e in j["entries"] if e["category"] == "blocked"]
    assert len(blocked) == 1 and blocked[0]["count"] == 5
    assert j["summary"]["counts"]["blocked"] == 1 and j["summary"]["counts"]["delivered"] == 1

