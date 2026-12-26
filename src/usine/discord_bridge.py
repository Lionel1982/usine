"""Discord as a two-way channel, on the same event system as the web dashboard.

Outgoing: important events are posted to the configured channel. Each ticket gets its own Discord
thread, so every exchange about a ticket stays attached to it.

Incoming (only from allowed user ids), polled with the REST API (no gateway, no extra dependency):
  in the main channel
    any text (+ attached files)      -> new request, planned like a web request
  in a ticket thread
    1, 2, 3...  or  !choix N         -> answers the open decision of the ticket
    !pause / !reprendre / !annuler   -> suspend, resume, cancel the ticket
    !priorite N                      -> change priority (0 = most urgent)
    !valider                         -> accept the delivered result
    !variante <text>                 -> new request derived from this ticket
    any other text                   -> instruction attached to the ticket (read by the components)
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .app import Usine
from .contracts import Decision, DecisionStatus, Event, Request, RequestStatus, Ticket

log = logging.getLogger(__name__)
API = "https://discord.com/api/v10"

# events worth a Discord message; the rest stays on the dashboard
POSTED = {
    "ticket.created",
    "ticket.revised",
    "decision.opened",
    "decision.answered",
    "ticket.status",
    "run.failed",
    "task.waiting",
}


def read_token(settings) -> str | None:
    import os

    d = settings.discord
    tok = os.environ.get(d.token_env)
    if tok:
        return tok.strip()
    token_file = getattr(d, "token_file", None)
    if token_file:
        p = Path(token_file).expanduser()
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if "=" in line and line.split("=", 1)[0].strip() in ("DISCORD_BOT_TOKEN", "TOKEN"):
                    return line.split("=", 1)[1].strip()
    return None


class DiscordBridge:
    def __init__(self, u: Usine, token: str, channel_id: str, allowed: set[str], api: str = API, poll_s: float = 5.0):
        self.u = u
        self.token = token
        self.channel = str(channel_id)
        self.allowed = {str(a) for a in allowed}
        self.api = api.rstrip("/")
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._out: list[Event] = []
        self._out_lock = threading.Lock()
        self._waiting_seen: set[str] = set()
        u.bus.subscribe(self._queue)

    # ------------------------------------------------------------------ HTTP

    def call(self, method: str, path: str, body: Any = None) -> Any:
        req = urllib.request.Request(
            self.api + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bot {self.token}", "Content-Type": "application/json", "User-Agent": "Usine (local, 0.1)"},
        )
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = r.read()
                    return json.loads(data) if data else None
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(float(json.loads(e.read() or b"{}").get("retry_after", 1)))
                    continue
                raise
        return None

    def send(self, channel: str, text: str) -> dict | None:
        return self.call("POST", f"/channels/{channel}/messages", {"content": text[:1900], "allowed_mentions": {"parse": []}})

    # ------------------------------------------------------------------ state (persisted in the store)

    def _thread_of(self, ticket_id: str) -> str | None:
        return self.u.store.meta_get(f"discord.thread.{ticket_id}")

    def _ticket_of(self, thread_id: str) -> str | None:
        return self.u.store.meta_get(f"discord.ticket.{thread_id}")

    def _bind(self, ticket_id: str, thread_id: str) -> None:
        self.u.store.meta_set(f"discord.thread.{ticket_id}", thread_id)
        self.u.store.meta_set(f"discord.ticket.{thread_id}", ticket_id)
        threads = self.u.store.meta_get("discord.threads", [])
        if thread_id not in threads:
            self.u.store.meta_set("discord.threads", [*threads, thread_id][-200:])

    # ------------------------------------------------------------------ outgoing

    def _queue(self, ev: Event) -> None:
        if ev.source == "discord" and ev.type == "message.posted":
            return  # do not echo what came from Discord
        if ev.type not in POSTED:
            return
        if ev.type == "task.waiting":  # once per task, it can repeat a lot
            if ev.task_id in self._waiting_seen:
                return
            self._waiting_seen.add(ev.task_id or "")
        with self._out_lock:
            self._out.append(ev)

    def flush(self) -> None:
        with self._out_lock:
            evs, self._out = self._out, []
        for ev in evs:
            try:
                self._post_event(ev)
            except Exception:
                log.exception("discord: cannot post %s", ev.type)

    def _post_event(self, ev: Event) -> None:
        if ev.type == "ticket.created" and ev.ticket_id:
            t = self.u.store.get(Ticket, ev.ticket_id)
            msg = self.send(self.channel, f"🆕 **{t.title if t else ev.summary}**\nJe suis ce ticket dans le fil ci-dessous.")
            if msg and msg.get("id"):
                th = self.call(
                    "POST",
                    f"/channels/{self.channel}/messages/{msg['id']}/threads",
                    {"name": (t.title if t else "ticket")[:90], "auto_archive_duration": 10080},
                )
                if th and th.get("id"):
                    self._bind(ev.ticket_id, th["id"])
            return
        target = self._thread_of(ev.ticket_id) if ev.ticket_id else None
        target = target or self.channel
        self.send(target, self.format(ev))

    def format(self, ev: Event) -> str:
        d = ev.data
        if ev.type == "decision.opened":
            opts = "\n".join(f"**{i + 1}.** {o}" + (" ⭐" if d.get("recommended") == i else "") for i, o in enumerate(d.get("options", [])))
            return f"❓ {ev.summary}\n{opts}\nRéponds par le numéro de ton choix."
        if ev.type == "decision.answered":
            return f"✅ Décision : {ev.summary}"
        if ev.type == "ticket.status":
            icon = {"done": "🎉", "failed": "🛑", "waiting_decision": "⏸️", "paused": "⏸️", "cancelled": "✖️", "active": "▶️"}.get(
                d.get("to"), "•"
            )
            return f"{icon} Ticket : {d.get('from')} → **{d.get('to')}** ({d.get('reason', '')})"
        if ev.type == "run.failed":
            return f"⚠️ **{d.get('title', '')}** a échoué sur `{d.get('component')}` : {str(d.get('error', ''))[:300]}"
        if ev.type == "task.waiting":
            return f"⏳ {ev.summary}"
        if ev.type == "ticket.revised":
            t = self.u.store.get(Ticket, ev.ticket_id) if ev.ticket_id else None
            if t and t.spec:
                unk = "\n".join(f"• {x}" for x in t.unknowns)
                return f"📝 **Spécification (révision {t.revision})**\n{t.spec[:1200]}" + (f"\n**Inconnues**\n{unk}" if unk else "")
        return ev.summary

    # ------------------------------------------------------------------ incoming

    def poll(self) -> None:
        for chan in [self.channel, *self.u.store.meta_get("discord.threads", [])]:
            key = f"discord.last.{chan}"
            last = self.u.store.meta_get(key)
            if last is None:  # first time: start from now, never replay history
                msgs = self.call("GET", f"/channels/{chan}/messages?limit=1") or []
                self.u.store.meta_set(key, msgs[0]["id"] if msgs else "0")
                continue
            try:
                msgs = self.call("GET", f"/channels/{chan}/messages?after={last}&limit=50") or []
            except urllib.error.HTTPError as e:
                log.warning("discord: cannot read %s: %s", chan, e)
                continue
            for m in sorted(msgs, key=lambda x: int(x["id"])):
                self.u.store.meta_set(key, m["id"])
                if m.get("author", {}).get("bot") or str(m.get("author", {}).get("id")) not in self.allowed:
                    continue
                try:
                    self.handle(chan, m)
                except Exception as e:
                    log.exception("discord: message failed")
                    self.send(chan, f"⚠️ Je n'ai pas pu traiter ce message : {e}")

    def handle(self, chan: str, m: dict) -> None:
        text = (m.get("content") or "").strip()
        author = m.get("author", {}).get("username", "discord")
        ticket_id = self._ticket_of(chan) if chan != self.channel else None
        e = self.u.engine
        if ticket_id is None:
            if not text and not m.get("attachments"):
                return
            duplicate = e.find_active_duplicate(text or "(voir fichiers joints)")
            if duplicate is not None:
                self.send(chan, f"Demande active identique : ticket {duplicate.id}. Utilise !variante pour en créer une autre.")
                return
            ids = [self._download(a) for a in m.get("attachments", [])]
            r = e.create_request(text or "(voir fichiers joints)", source="discord", author=author, attachments=[i for i in ids if i])
            e.intake(r.id)
            return
        low = text.lower()
        open_dec = self.u.store.find(Decision, ticket_id=ticket_id, status=DecisionStatus.OPEN)
        num = low.removeprefix("!choix").strip()
        if num.isdigit() and open_dec:
            e.answer_decision(open_dec[0].id, int(num) - 1, by=author, source="discord")
        elif low == "!pause":
            e.pause(ticket_id, by=author)
        elif low in ("!reprendre", "!resume"):
            e.resume(ticket_id, by=author)
        elif low in ("!annuler", "!cancel"):
            e.cancel_ticket(ticket_id, by=author)
        elif low.startswith(("!priorite", "!priorité")):
            e.set_priority(ticket_id, max(0, min(9, int(low.split()[-1]))), by=author)
        elif low == "!valider":
            t = self.u.store.require(Ticket, ticket_id)
            self.u.bus.emit("ticket.validated", f"result accepted by {author}", source="discord", ticket_id=ticket_id)
            if t.request_id:
                e.set_request_status(t.request_id, RequestStatus.CLOSED)
            self.send(chan, "👍 Résultat validé.")
        elif low.startswith("!variante"):
            t = self.u.store.require(Ticket, ticket_id)
            req = self.u.store.get(Request, t.request_id) if t.request_id else None
            extra = text[len("!variante") :].strip()
            base = req.text if req else t.goal
            r = e.create_request(
                f"{base}\n\nVariante demandée : {extra}",
                project_id=t.project_id,
                source="discord",
                author=author,
                attachments=req.attachments if req else [],
            )
            e.intake(r.id)
        else:
            e.post_message(text, author=author, source="discord", ticket_id=ticket_id)

    def _download(self, att: dict) -> str | None:
        try:
            with urllib.request.urlopen(att["url"], timeout=60) as r:
                data = r.read()
            return self.u.artifacts.put_bytes(f"inputs/{att['filename']}", data, filename=att["filename"]).id
        except Exception:
            log.exception("discord: attachment download failed")
            return None

    # ------------------------------------------------------------------ loop

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.flush()
                self.poll()
            except Exception:
                log.exception("discord bridge loop")
            self._stop.wait(self.poll_s)

    def stop(self) -> None:
        self._stop.set()


def start_in_thread(u: Usine) -> DiscordBridge:
    d = u.settings.discord
    token = read_token(u.settings)
    if not token or not d.channel_id:
        raise RuntimeError("discord enabled but token or channel_id missing")
    b = DiscordBridge(u, token, str(d.channel_id), {str(x) for x in d.allowed_user_ids})
    threading.Thread(target=b.run, daemon=True, name="discord").start()
    return b
