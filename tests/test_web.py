import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Task, TaskStatus
from usine.web import Api, make_handler, waves


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Api(u)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield u, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    u.close()


def call(base, path, body=None):
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{path}: {e.code} {e.read().decode()}") from e


def test_request_creates_ticket_with_planning_task(srv):
    u, base = srv
    res = call(base, "/api/requests", {"text": "Make a dashboard from my CSV"})
    t = call(base, f"/api/tickets/{res['ticket']['id']}")
    assert t["request"]["text"] == "Make a dashboard from my CSV"
    assert [x["capability"] for x in t["tasks"]] == ["plan.request"]
    ov = call(base, "/api/overview")
    assert ov["active_tickets"][0]["id"] == res["ticket"]["id"]


def test_ticket_detail_exposes_task_agents_and_participants(srv):
    from usine import agent_profiles

    u, base = srv
    tid = call(base, "/api/requests", {"text": "Une image du renard"})["ticket"]["id"]
    profile = agent_profiles.create_initial(
        u.settings.home, "agent_image", profession_id="image", title="Producteur d'images",
        mandate="Produire des images vérifiées.", required_capabilities=["media.image"],
    )
    identity = agent_profiles.agent_identity(profile)
    task = Task(
        ticket_id=tid, title="Produire l'image", capability="media.image",
        status=TaskStatus.SUCCEEDED, outputs={"verified": True},
        params={"agent_id": "agent_image"},
    )
    u.store.put(task)
    detail = call(base, f"/api/tickets/{tid}")
    assert detail["task_agents"][task.id]["agent_id"] == "agent_image"
    assert detail["task_agents"][task.id]["agent_name"] == identity["name"]
    assert detail["task_agents"][task.id]["agent_role"] == "Producteur d'images"
    assert detail["task_agents"][task.id]["xp"] > 0
    assert detail["task_agents"][task.id]["reward"]["points"] == detail["task_agents"][task.id]["xp"]
    participants = {row["agent_id"]: row for row in detail["participants"]}
    assert participants["agent_image"]["total"] >= detail["task_agents"][task.id]["xp"]
    assert "bonus_by_agent" in detail
    profile_detail = call(base, "/api/agent-profiles/agent_image")
    assert profile_detail["identity"] == {"name": identity["name"], "role": "Producteur d'images"}


def test_run_failed_event_and_task_agents_expose_agent_name_and_role(srv):
    from usine import agent_profiles

    u, base = srv
    profile = agent_profiles.create_initial(
        u.settings.home, "agent_image", profession_id="image", title="Producteur d'images",
        mandate="Produire des images vérifiées.", required_capabilities=["media.image"],
    )
    identity = agent_profiles.agent_identity(profile)
    ticket = u.engine.create_ticket("Mission événement agent")
    u.engine.activate(ticket.id)
    (task,) = u.engine.add_tasks(ticket.id, [Task(
        ticket_id=ticket.id, title="Produire l'image", capability="media.image",
        params={"agent_id": "agent_image"},
    )])
    run = u.engine.start_run(task.id, "builtin.expert")
    u.engine.fail_run(run.id, "erreur de test")
    detail = call(base, f"/api/tickets/{ticket.id}")
    failed = next(event for event in detail["events"] if event["type"] == "run.failed")
    assert failed["data"]["agent_id"] == "agent_image"
    assert failed["data"]["agent_name"] == identity["name"]
    assert failed["data"]["agent_role"] == "Producteur d'images"
    entry = detail["task_agents"][task.id]
    assert entry["agent_id"] == "agent_image"
    assert entry["agent_name"] == identity["name"]
    assert entry["agent_role"] == "Producteur d'images"


def test_actions_and_messages(srv):
    u, base = srv
    tid = call(base, "/api/requests", {"text": "x"})["ticket"]["id"]
    assert call(base, f"/api/tickets/{tid}", {"action": "pause"})["status"] == "paused"
    assert call(base, f"/api/tickets/{tid}", {"action": "priority", "value": 1})["priority"] == 1
    call(base, "/api/messages", {"text": "darker please", "ticket_id": tid, "author": "the owner"})
    msgs = call(base, "/api/messages")
    assert any(m["type"] == "message.posted" and m["ticket_id"] == tid for m in msgs)
    task = u.store.find(Task, ticket_id=tid)[0]
    d = u.engine.open_decision(tid, "Which style?", ["a", "b"], task_id=task.id)
    assert call(base, f"/api/decisions/{d.id}", {"choice": 1})["status"] == "answered"


def test_index_is_served(srv):
    _, base = srv
    with urllib.request.urlopen(base + "/") as r:
        assert b"Usine" in r.read()


def test_waves():
    a = Task(ticket_id="t", title="a", capability="x")
    b = Task(ticket_id="t", title="b", capability="x", depends_on=[a.id])
    c = Task(ticket_id="t", title="c", capability="x")
    d = Task(ticket_id="t", title="d", capability="x", depends_on=[b.id, c.id])
    assert waves([a, b, c, d]) == {a.id: 0, b.id: 1, c.id: 0, d.id: 2}


def test_code_factories_view_reads_the_repo_folders(srv, tmp_path):
    u, base = srv
    assert call(base, "/api/code") == []
    d = u.settings.home / "repos" / "studio"
    (d / "tickets").mkdir(parents=True)
    (d / "etat.json").write_text(json.dumps({"phase": "développeur", "ticket": "U179", "essai": 1}), encoding="utf-8")
    (d / "tickets" / "U179.json").write_text(
        json.dumps({"id": "U179", "titre": "Filtrer", "statut": "a_faire", "essais": 0}), encoding="utf-8"
    )
    (d / "tickets" / "U180.json").write_text("{damaged", encoding="utf-8")
    (d / "notifications.log").write_text("2026-12-11 16:19:00 Usine locale démarrée\n", encoding="utf-8")
    (f,) = call(base, "/api/code")
    assert f["project"] == "studio" and f["state"]["ticket"] == "U179" and f["state_recent"]
    assert f["counts"] == {"a_faire": 1} and f["tickets"][0]["titre"] == "Filtrer"
    assert "démarrée" in f["notifications"][-1]


def test_code_ticket_routes(srv):
    u, base = srv
    d = u.settings.home / "repos" / "studio"
    (d / "tickets").mkdir(parents=True)
    (d / "memoire" / "U3").mkdir(parents=True)
    (d / "memoire" / "U3" / "capture-essai-1.png").write_bytes(b"\x89PNG-test")
    for t in ({"id": "U3", "titre": "Écran", "statut": "abandonne"}, {"id": "U4", "titre": "Bloqué", "statut": "bloque"}):
        (d / "tickets" / f"{t['id']}.json").write_text(json.dumps(t), encoding="utf-8")
    assert {t["id"] for t in call(base, "/api/code/studio/tickets")} == {"U3", "U4"}
    det = call(base, "/api/code/studio/tickets/U3")
    assert det["ticket"]["titre"] == "Écran" and det["captures"] == ["capture-essai-1.png"]
    with urllib.request.urlopen(base + "/code-captures/studio/U3/capture-essai-1.png") as r:
        assert r.read() == b"\x89PNG-test" and r.headers["Content-Type"] == "image/png"
    call(base, "/api/code/studio/tickets/U4", {"action": "analyse", "note": "pourquoi ?"})
    assert call(base, "/api/code/studio/tickets/U4")["ticket"]["analyse_demandee"]
    call(base, "/api/code/studio/tickets/U3", {"action": "abandon"})
    assert [t["id"] for t in call(base, "/api/code/studio/tickets")] == ["U4"]
    with pytest.raises(AssertionError, match="400"):
        call(base, "/api/code/studio/tickets/U4", {"action": "valider"})  # no root configured for this project
    with pytest.raises(AssertionError, match="404"):
        call(base, "/api/code/nope/tickets")


def test_overview_deliveries_one_line_per_ticket(srv):
    u, base = srv
    tid = call(base, "/api/requests", {"text": "Make a dashboard"})["ticket"]["id"]
    A = u.artifacts
    A.put_bytes("inputs/data.csv", b"a,b", ticket_id=tid)
    A.put_bytes("app/app.py", b"x=1", ticket_id=tid)
    A.put_bytes("app/app.py", b"x=2", ticket_id=tid)
    A.put_bytes("app/README.md", b"# doc", ticket_id=tid)
    A.put_bytes("result/dashboard.html", b"<p>", ticket_id=tid)
    A.put_bytes("delivery.zip", b"PK", ticket_id=tid)
    ov = call(base, "/api/overview")
    [g] = ov["deliveries"]
    [it] = g["items"]
    assert it["ticket_id"] == tid and it["count"] == 4  # the input is not a delivery, two versions of app.py are one file
    assert [f["role"] for f in it["files"]] == ["zip", "page", "doc"]
    assert "code" in ov and "gpu" in ov


def test_overview_shows_a_special_request_its_line_and_progress(srv):
    """15/12 (the owner): « quand je fais une demande spéciale, il n'y a rien » in the factory block"""
    from usine.contracts import TaskStatus

    u, base = srv
    tid = call(base, "/api/requests", {"text": "génère une courte vidéo de 2 min d'un wombat"})["ticket"]["id"]
    sp = call(base, "/api/overview")["special"]
    assert sp[0]["ticket_id"] == tid and "wombat" in sp[0]["request"] and sp[0]["planned"] is False
    plan = u.store.find(Task, ticket_id=tid)[0]
    plan.outputs = {"line": "video", "recipe": "short-video", "tasks": 2}
    plan.status = TaskStatus.SUCCEEDED
    u.store.put(plan)
    vid = Task(ticket_id=tid, title="Faire la vidéo", capability="media.video", depends_on=[plan.id], status=TaskStatus.RUNNING)
    u.store.put(vid)
    u.store.put(Task(ticket_id=tid, title="Livrer", capability="deliver.package", depends_on=[vid.id]))
    d = u.settings.home / "media" / tid
    d.mkdir(parents=True)
    (d / "progress.json").write_text(json.dumps({"ticket_id": tid, "sorte": "video", "total": 24, "fait": 7, "etape": "plan 8 : animation"}), encoding="utf-8")
    [s] = call(base, "/api/overview")["special"]
    assert s["line"] == "video" and s["planned"] and s["current"] == "Faire la vidéo"
    assert [x["title"] for x in s["steps"]] == ["Faire la vidéo", "Livrer"] and s["steps"][0]["status"] == "running"
    assert s["media"]["fait"] == 7 and s["media"]["total"] == 24


def test_delete_purge_resume_now_queue_and_title(srv):
    """15/12 (the owner): delete a cancelled request, purge them all, « reprendre maintenant », the next tasks of the queue"""
    from usine.contracts import Request, Ticket

    u, base = srv
    a = call(base, "/api/requests", {"title": "Dragon", "text": "un dragon", "line": "image"})["ticket"]
    assert a["title"] == "Dragon"
    [plan] = u.store.find(Task, ticket_id=a["id"])
    assert plan.inputs["line"] == "image"
    b = call(base, "/api/requests", {"text": "un autre"})["ticket"]
    c = call(base, "/api/requests", {"text": "un troisième"})["ticket"]
    call(base, f"/api/tickets/{b['id']}", {"action": "pause"})
    r = call(base, f"/api/tickets/{b['id']}", {"action": "resume_now"})
    assert r["status"] == "active" and r["priority"] == 0
    q = call(base, "/api/overview")["queue"]
    assert q["items"][0]["id"] == b["id"] and q["total"] == 3
    call(base, f"/api/tickets/{a['id']}", {"action": "cancel"})
    call(base, f"/api/tickets/{a['id']}", {"action": "delete"})
    assert u.store.get(Ticket, a["id"]) is None and u.store.get(Request, a["request_id"]) is None
    assert u.store.find(Task, ticket_id=a["id"]) == []
    call(base, f"/api/tickets/{c['id']}", {"action": "cancel"})
    assert call(base, "/api/purge", {}) == {"deleted": 1, "kept": 0}
    assert [t.id for t in u.store.find(Ticket)] == [b["id"]]


def test_chosen_type_beats_the_words():
    from usine import lines

    assert lines.choose("une image d'un dragon", forced="video", recipes={"short-video": 1, "image": 1}).line == "video"
    assert lines.choose("un dragon", forced="image", recipes={"image": 1}).line == "image"
    assert lines.choose("une image d'un dragon", recipes={"image": 1}).line == "image"


def test_model_bench_pause_is_explained_and_blocks_special_requests(srv):
    """15/12 (the owner: « finit son essai... de quoi ? »): the bench is named, and nothing else is « en cours » meanwhile"""
    u, base = srv
    d = u.settings.home / "repos" / "studio"
    (d / "tickets").mkdir(parents=True)
    tid = call(base, "/api/requests", {"text": "une image d'un dragon"})["ticket"]["id"]
    (d / "PAUSE").write_text("banc des rôles 2026-12-15 21:34", encoding="utf-8")
    o = call(base, "/api/overview")
    assert o["bench"]["bench"] and o["code"][0]["pause"]["bench"]
    [s] = [x for x in o["special"] if x["ticket_id"] == tid]
    assert s["state"] == "waiting_gpu" and "mesure des modèles" in s["state_reason"]


def test_steps_of_a_dropped_plan_are_not_counted_as_done(srv):
    """15/12 (the owner: « étape 4 sur 4, tout vert, alors qu'on en est pas là »)"""
    from datetime import timedelta

    from usine.contracts import TaskStatus

    u, base = srv
    tid = call(base, "/api/requests", {"text": "une série de cartes"})["ticket"]["id"]
    [plan] = u.store.find(Task, ticket_id=tid)
    plan.status = TaskStatus.SUCCEEDED
    u.store.put(plan)

    def add(title, status, reason="", after=1, cap="software.change"):
        t = Task(ticket_id=tid, title=title, capability=cap, status=status, status_reason=reason,
                 created_at=plan.created_at + timedelta(seconds=after))
        u.store.put(t)
        return t

    add("Lire", TaskStatus.SUCCEEDED)
    add("Écrire", TaskStatus.CANCELLED, "replaced by a new plan (failed: no JSON)")
    add("Tester", TaskStatus.CANCELLED, "replaced by a new plan (blocked)")
    again = add("Refaire le plan", TaskStatus.READY, after=2, cap="plan.request")
    [s] = call(base, "/api/overview")["special"]
    assert [x["status"] for x in s["steps"]].count("replaced") == 2 and len(s["steps"]) == 3
    [row] = call(base, "/api/tickets")
    assert (row["tasks_done"], row["tasks_total"]) == (2, 5)  # both plans, plus « Lire »; nothing dropped counts
    again.status = TaskStatus.SUCCEEDED
    u.store.put(again)
    add("Lire", TaskStatus.PENDING, after=3)
    add("Écrire autrement", TaskStatus.PENDING, after=3)
    [s] = call(base, "/api/overview")["special"]
    assert sorted(x["title"] for x in s["steps"]) == ["Lire", "Écrire autrement"]


def test_a_recipe_needing_a_file_is_not_offered_without_one():
    from usine.builtins.planner import files_needed

    assert files_needed([{"inputs": {"file": "{attachment:0}"}}]) == 1
    assert files_needed([{"inputs": {"request": "{request}"}}]) == 0


def test_a_technical_error_is_said_in_one_french_sentence():
    from usine.web import _fr_wait, _plain_cause

    error = "no available component for plan.request (builtin.planner: cannot import name X)"
    assert "redémarrage" in _fr_wait(error) and "cannot" not in _fr_wait(error)
    assert _plain_cause("this kind of result needs an attached file (#1)") == "il manquait un fichier joint à la demande"
    assert _plain_cause("") == ""


def test_a_restart_waits_for_the_work_in_progress(monkeypatch):
    import time
    from types import SimpleNamespace

    from usine import drain
    from usine.web import Api

    api = Api(SimpleNamespace())
    busy, restarted = ["ticket de code U1"], []
    monkeypatch.setattr(api, "_restart_blockers", lambda: list(busy))
    monkeypatch.setattr(api, "_restart_now", lambda hard: restarted.append(hard))
    api.restart = lambda: None
    try:
        assert api.factory_restart({"confirm": False})["waiting_for"] == busy
        assert api.factory_restart({"confirm": True})["pending"] and drain.requested.is_set()
        time.sleep(3)
        assert not restarted
        busy.clear()
        time.sleep(7)
        assert restarted
        api.factory_restart({"cancel": True})
        assert not drain.requested.is_set()
    finally:
        drain.requested.clear()


def test_no_new_dashboard_tab_when_one_was_listening_just_before_a_restart(tmp_path):
    from usine import web

    assert not web.dashboard_open(tmp_path)
    (tmp_path / "viewer.txt").write_text(str(time.time() - 60))
    assert web.dashboard_open(tmp_path)
    (tmp_path / "viewer.txt").write_text(str(time.time() - 3600))
    assert not web.dashboard_open(tmp_path)


def test_a_pending_restart_waits_at_most_a_set_time_then_cuts(srv, monkeypatch):
    from usine import drain

    u, base = srv
    api = Api(u)
    monkeypatch.setattr(api, "_restart_blockers", lambda: ["ticket de code R58"])
    monkeypatch.setattr(Api, "RESTART_MAX_WAIT_S", 0)
    cut = []
    monkeypatch.setattr(api, "_restart_now", lambda s: cut.append(s))
    monkeypatch.setattr("usine.web.time.sleep", lambda s: None)
    drain.requested.set()
    try:
        api._restart_when_free()
    finally:
        drain.requested.clear()
    assert cut == [30]
    assert api.factory_restart_state()["max_wait_min"] == 0


def test_a_request_typed_in_the_dashboard_takes_the_card_like_a_direct_one(srv):
    u, base = srv
    r = u.engine.create_request("vidéos", source="web", author="the owner")
    t = u.engine.intake(r.id, priority=5, flow="project")
    assert u.orchestrator._direct(t)
    r2 = u.engine.create_request("suite", source="api", author="usine")
    assert not u.orchestrator._direct(u.engine.intake(r2.id, priority=5, flow="project"))


def test_a_benchmark_request_is_not_a_priority_human_request(srv):
    u, _ = srv
    bench = u.engine.intake(u.engine.create_request("B01 — test de banc", source="web", author="banc-essai-usine").id, priority=6, flow="project")
    human = u.engine.intake(u.engine.create_request("demande tapée par the owner", source="web", author="the owner").id, priority=6, flow="project")
    assert not u.orchestrator._direct(bench)
    assert u.orchestrator._direct(human)


def test_a_cli_request_of_priority_0_goes_before_a_web_request_of_priority_1(srv):
    u, _ = srv
    web = u.engine.intake(u.engine.create_request("photo du dragon", source="web", author="the owner").id, priority=1, flow="project")
    cli = u.engine.intake(u.engine.create_request("jeu", source="cli", author="human").id, priority=0, flow="project")
    bench = u.engine.intake(u.engine.create_request("B01", source="cli", author="banc-essai-usine").id, priority=0, flow="project")
    o = u.orchestrator
    assert o._typed_in_cli(cli) and not o._typed_in_cli(bench) and not o._typed_in_cli(web)
    assert not o._direct(cli)  # ordering only: it does not get the right to cut a running production

    def key(t):
        return (0 if (o._direct(t) or o._typed_in_cli(t)) else 1, t.priority)

    assert key(cli) < key(web)


def test_waiting_for_another_request_is_not_said_to_be_a_failure():
    from usine.web import _fr_wait

    assert "échoué" not in _fr_wait("« Nouvelle série » (priorité 5) garde la carte jusqu'à sa fin")


def test_a_request_typed_by_a_person_goes_first_in_the_queue(srv):
    u, base = srv
    older = u.engine.intake(u.engine.create_request("série", source="api", author="usine").id, priority=5, flow="project")
    typed = u.engine.intake(u.engine.create_request("vidéos", source="web", author="the owner").id, priority=5, flow="project")
    assert u.orchestrator._direct(typed) and not u.orchestrator._direct(older)


def test_a_direct_request_never_cuts_its_own_steps(srv, monkeypatch):
    u, base = srv
    t = u.engine.intake(u.engine.create_request("perso 3D", source="web", author="the owner").id, priority=0, flow="project")
    monkeypatch.setattr("usine.orchestrator.card_info", lambda: {"ticket_id": t.id, "model": "m", "role": "judge", "since": 0})
    assert u.orchestrator._occupant(t) is None


def test_a_delivered_ticket_sends_one_discord_message(srv, tmp_path):
    from usine import discord_notify

    u, base = srv
    root = tmp_path / "proj"
    (root / "data").mkdir(parents=True)
    (root / "data" / "discord_webhook.txt").write_text("https://example.invalid/hook")
    u.settings.projects = [type("P", (), {"root": root})()]
    sent = []
    discord_notify.subscribe(u, "http://127.0.0.1:1", sender=lambda url, text: sent.append((url, text)))
    t = u.engine.intake(u.engine.create_request("une série").id, title="Série Flibustiers")
    for _ in range(2):
        u.bus.emit("ticket.status", "done", ticket_id=t.id, data={"to": "done"})
    assert len(sent) == 1 and "Livré : Série Flibustiers" in sent[0][1] and t.id in sent[0][1]

def test_incoming_photo_is_visible_with_comment_mode_and_focus(srv):
    """Lot 1 « photos entrantes » : la photo jointe est visible dans le detail du ticket avec les mots de l'humain."""
    import base64

    u, base = srv
    png = base64.b64encode(bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63fcff9fa10e00050001ff9f4d9d8d0000000049454e44ae426082"
    )).decode()
    csv = base64.b64encode(b"animal,score\nchat,3\n").decode()
    res = call(base, "/api/requests", {
        "text": "Utilise cette photo comme exemple",
        "files": [
            {"name": "photo.png", "data": png, "comment": "C'est le personnage de gauche qui compte",
             "mode": "deep", "focus": ["some_characters", "background"],
             "focus_notes": {"some_characters": "celui de gauche", "other": "ignore"}},
            {"name": "scores.csv", "data": csv, "comment": "Le tableau des scores"},
        ],
    })
    t = call(base, f"/api/tickets/{res['ticket']['id']}")
    inc = t["request"]["incoming_files"]
    assert [x["name"] for x in inc] == ["photo.png", "scores.csv"]
    photo, table = inc
    assert photo["kind"] == "image" and photo["mime"] == "image/png"
    assert photo["url"].startswith("/artifacts/art_")
    assert photo["comment"] == "C'est le personnage de gauche qui compte"
    assert photo["mode"] == "deep"
    assert photo["focus"] == ["some_characters", "background"]
    assert photo["focus_notes"] == {"some_characters": "celui de gauche", "other": "ignore"}
    assert table["kind"] != "image" and table["comment"] == "Le tableau des scores"
    assert table["mode"] == "one_shot" and table["focus"] == []
    # ce ne sont pas des livrables : le filtrage inputs/ des productions reste inchange
    assert all(not a["name"].startswith("inputs/") for a in t["artifacts"])
    # la demande existante sans fichiers reste lisible
    plain = call(base, "/api/requests", {"text": "sans fichier"})
    assert call(base, f"/api/tickets/{plain['ticket']['id']}")["request"]["incoming_files"] == []


def test_the_judges_follow_up_is_not_a_direct_request(srv):
    u, _ = srv
    follow = u.engine.intake(u.engine.create_request("v2 : modele 3D", source="web", author="juge").id, priority=1, flow="project")
    assert not u.orchestrator._direct(follow)


def test_a_priority_0_bench_ticket_goes_before_a_person_s_request_of_lower_priority(srv):
    u, _ = srv
    o = u.orchestrator
    fig = u.engine.intake(u.engine.create_request("FIG01", source="web", author="banc-figurines").id, priority=0, flow="project")
    person = u.engine.intake(u.engine.create_request("photo", source="web", author="the owner").id, priority=5, flow="project")
    other_bench = u.engine.intake(u.engine.create_request("B01", source="web", author="banc-essai").id, priority=2, flow="project")
    judge = u.engine.intake(u.engine.create_request("suite", source="web", author="juge").id, priority=1, flow="project")

    def key(t):
        return (o._card_class(t), t.priority)

    assert key(fig) < key(person) < key(other_bench) and key(fig) < key(judge)
    assert not o._direct(fig)  # it orders the queue, it never cuts a running production


def test_an_applications_quick_request_goes_before_a_priority_0_ticket(srv):
    u, _ = srv
    o = u.orchestrator
    fig = u.engine.intake(u.engine.create_request("FIG01", source="web", author="banc-figurines").id, priority=0, flow="project")
    live = u.engine.intake(u.engine.create_request("une image", source="api", author="regnes").id, priority=5, flow="app_live")
    assert (o._card_class(live), live.priority) < (o._card_class(fig), fig.priority)

def test_the_products_page_has_an_inline_glb_viewer():
    """26/12 (the owner) : visionneuse 3D dans l'onglet « Derniers produits » : complete, fil de fer, argile (monochrome)."""
    from pathlib import Path

    static = Path(__file__).resolve().parent.parent / "src" / "usine" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    assert 'id="glb-dialog"' in html and 'id="glb-canvas"' in html
    for m in ("complete", "wire", "clay"):
        assert f'data-glb-mode="{m}"' in html
    assert "glbviewer.js" in html and "importmap" in html
    assert "rp-glb-view" in js and "openGlbViewer" in js and "data-glb-url" in js and "GlbViewer.load" in js
    for rel in ("glbviewer.js", "vendor/three.module.min.js", "vendor/three.core.min.js",
                "vendor/loaders/GLTFLoader.js", "vendor/controls/OrbitControls.js"):
        f = static / rel
        assert f.is_file() and f.stat().st_size > 1000, rel

def test_gallery_3d_button_en_file_and_drag_drop_priority():
    """26/12 (the owner) : visionneuse 3D dans la galerie Studio et l'accueil, statut « en file », et glisser-deposer pour la priorite."""
    from pathlib import Path

    static = Path(__file__).resolve().parent.parent / "src" / "usine" / "static"
    ux = (static / "ux.js").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    assert "ux-3d-btn" in ux and "data-glb-url" in ux  # UX.media : galerie Studio + Derniers resultats
    assert "wireOrderDrag" in ux and 'draggable="true"' in ux and "api(\"/api/ordre\"" in ux
    assert '["en-cours", "En file"]' in ux
    assert 'active: "en file"' in app
    assert "dragstart" in app and "ord-row" in app

def test_the_latest_results_title_opens_a_dedicated_screen():
    """26/12 (the owner) : le titre « Derniers resultats » de l'accueil mene a un ecran dedie de tous les resultats."""
    from pathlib import Path

    static = Path(__file__).resolve().parent.parent / "src" / "usine" / "static"
    ux = (static / "ux.js").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    assert "ux-panel-link" in ux and "async function resultats" in ux
    assert 'href="#/resultats"' in ux  # le Quartier général ouvre toujours l'écran dédié des résultats
    assert "accueil, missions, agentsLive, resultats" in ux
    assert '"/resultats": "resultats"' in app
    assert 'resultats: "Derniers résultats"' in app
