import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from usine.app import build
from usine.config import load
from usine.contracts import Decision, Request, Task, Ticket, TicketStatus
from usine.discord_bridge import DiscordBridge

OWNER = "42"


class FakeDiscord(BaseHTTPRequestHandler):
    """Minimal Discord REST: channels hold messages; posting can open a thread."""

    channels: dict[str, list[dict]] = {}
    sent: list[tuple[str, str]] = []
    next_id = 1000

    @classmethod
    def new_id(cls) -> str:
        cls.next_id += 1
        return str(cls.next_id)

    def do_GET(self):
        m = re.match(r"/channels/(\d+)/messages\?(.*)", self.path)
        chan, q = m.group(1), dict(x.split("=") for x in m.group(2).split("&"))
        msgs = self.channels.get(chan, [])
        if "after" in q:
            out = [x for x in msgs if int(x["id"]) > int(q["after"])]
        else:
            out = msgs[-int(q.get("limit", 50)) :][::-1]
        self._send(out)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        m = re.match(r"/channels/(\d+)/messages/(\d+)/threads", self.path)
        if m:
            tid = self.new_id()
            self.channels[tid] = []
            return self._send({"id": tid})
        chan = re.match(r"/channels/(\d+)/messages", self.path).group(1)
        msg = {"id": self.new_id(), "content": body["content"], "author": {"id": "1", "bot": True}}
        self.channels.setdefault(chan, []).append(msg)
        type(self).sent.append((chan, body["content"]))
        self._send(msg)

    def _send(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def human(chan: str, text: str, user: str = OWNER):
    FakeDiscord.channels.setdefault(chan, []).append(
        {"id": FakeDiscord.new_id(), "content": text, "author": {"id": user, "username": "owner"}}
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    FakeDiscord.channels = {"500": []}
    FakeDiscord.sent = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeDiscord)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    u = build(load())
    b = DiscordBridge(u, "tok", "500", {OWNER}, api=f"http://127.0.0.1:{srv.server_address[1]}")
    b.poll()  # first poll: remembers "now", never replays history
    yield u, b
    u.close()
    srv.shutdown()


def thread_of(u, ticket_id):
    return u.store.meta_get(f"discord.thread.{ticket_id}")


def test_message_in_channel_creates_request_and_thread(env):
    u, b = env
    human("500", "Crée-moi un site web pour mon club de jeux")
    b.poll()
    req = u.store.find(Request)[0]
    assert req.source == "discord" and "club" in req.text
    t = u.store.find(Ticket)[0]
    b.flush()
    th = thread_of(u, t.id)
    assert th and any(c == th for c, _ in FakeDiscord.sent) or th in FakeDiscord.channels


def test_identical_discord_request_reuses_the_active_ticket(env):
    u, b = env
    b.handle("500", {"content": "Crée-moi un site web pour mon club de jeux", "author": {"username": "owner"}})
    b.handle("500", {"content": "  crée-moi un site web pour mon club de jeux ", "author": {"username": "owner"}})
    assert len(u.store.find(Request)) == 1
    assert len(u.store.find(Ticket)) == 1
    assert any("Demande active identique" in text for _, text in FakeDiscord.sent)


def test_strangers_and_bots_are_ignored(env):
    u, b = env
    human("500", "do something", user="999")
    b.poll()
    assert u.store.find(Request) == []


def test_thread_commands_drive_the_ticket(env):
    u, b = env
    human("500", "Nouvelle série de cartes")
    b.poll()
    b.flush()
    t = u.store.find(Ticket)[0]
    th = thread_of(u, t.id)
    b.poll()  # initialise the thread cursor
    human(th, "!priorite 1")
    human(th, "!pause")
    human(th, "Plutôt des créatures marines")
    b.poll()
    t = u.store.require(Ticket, t.id)
    assert t.priority == 1 and t.status == TicketStatus.PAUSED
    msgs = [e for e in u.store.events(ticket_id=t.id) if e.type == "message.posted"]
    assert msgs[-1].data["text"] == "Plutôt des créatures marines" and msgs[-1].source == "discord"
    human(th, "!reprendre")
    b.poll()
    assert u.store.require(Ticket, t.id).status == TicketStatus.ACTIVE


def test_decision_posted_and_answered_from_discord(env):
    u, b = env
    human("500", "Nouvelle série de cartes")
    b.poll()
    b.flush()
    t = u.store.find(Ticket)[0]
    th = thread_of(u, t.id)
    b.poll()
    task = u.store.find(Task, ticket_id=t.id)[0]
    d = u.engine.open_decision(t.id, "Combien de cartes ?", ["12", "24"], recommended=0, task_id=task.id)
    b.flush()
    assert any(c == th and "Combien de cartes" in txt and "**2.** 24" in txt for c, txt in FakeDiscord.sent)
    human(th, "2")
    b.poll()
    d = u.store.require(Decision, d.id)
    assert d.answer == 1 and d.answered_by == "owner"
    b.flush()
    assert any(c == th and txt.startswith("✅ Décision") for c, txt in FakeDiscord.sent)


def test_variant_creates_linked_request(env):
    u, b = env
    human("500", "Une affiche pour le tournoi")
    b.poll()
    b.flush()
    t = u.store.find(Ticket)[0]
    th = thread_of(u, t.id)
    b.poll()
    human(th, "!variante en noir et blanc")
    b.poll()
    reqs = u.store.find(Request, order="id")
    assert len(reqs) == 2 and "noir et blanc" in reqs[1].text and "affiche" in reqs[1].text
