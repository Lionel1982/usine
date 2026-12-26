"""17/12 (the owner: « je veux un message spécifique quand quelque chose est livré »): a short Discord message for each
delivered request of the platform, through the same webhook « Usine locale » as the code factory's messages. No bot, no
API key: the URL stays in the file the code factory already reads (data/discord_webhook.txt of a project)."""

from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path
from typing import Any

from .contracts import Event, Ticket, TicketStatus

log = logging.getLogger(__name__)


def webhook_url(settings: Any) -> str | None:
    for p in getattr(settings, "projects", []) or []:
        root = getattr(p, "root", None)
        f = Path(root) / "data" / "discord_webhook.txt" if root else None
        if f is not None and f.is_file():
            url = f.read_text(encoding="utf-8").strip()
            if url.startswith("https://"):
                return url
    return None


def post(url: str, text: str) -> None:
    req = urllib.request.Request(
        url,
        data=json.dumps({"content": text[:1900], "username": "Usine locale"}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "studio"},
    )
    urllib.request.urlopen(req, timeout=15)


def delivery_text(ticket: Ticket, base_url: str, outputs: list[str] | None = None, result: dict[str, Any] | None = None) -> str:
    """`result` is the ticket outcome (outcome.py): only a verified success is announced as « Livré »."""
    where = f"{base_url}/#/tickets/{ticket.id}"
    if result and not result.get("success"):
        lines = [f"⚠️ **{str(result.get('label') or 'Terminé').capitalize()} (pas une réussite) : {ticket.title[:100]}**",
                 f"Pourquoi : {str(result.get('reason') or '')[:200]}", f"Où le trouver : {where}"]
    else:
        lines = [f"📦 **Livré : {ticket.title[:100]}**", f"Où le trouver : {where}"]
    if outputs:
        lines.append("Fichiers : " + ", ".join(outputs[:5]))
    return "\n".join(lines)


def subscribe(u: Any, base_url: str, sender=post) -> None:
    """Posts one message when a ticket of the platform becomes done."""
    url = webhook_url(u.settings)
    if not url:
        log.info("discord: no webhook file, deliveries are not announced")
        return
    seen: set[str] = set()

    def on_event(ev: Event) -> None:
        if ev.type != "ticket.status" or ev.data.get("to") != str(TicketStatus.DONE) or not ev.ticket_id or ev.ticket_id in seen:
            return
        t = u.store.get(Ticket, ev.ticket_id)
        if t is None or t.parent_id:
            return
        seen.add(t.id)
        try:
            try:
                from . import outcome
                result = outcome.for_ticket(u.store, t.id) if t.status == TicketStatus.DONE else None
            except Exception:  # an outcome that cannot be computed never hides the message
                result = None
            sender(url, delivery_text(t, base_url, result=result))
        except Exception as e:  # never stop the factory for a message
            log.warning("discord: delivery message not sent (%s)", type(e).__name__)

    u.bus.subscribe(on_event, "ticket.status")
