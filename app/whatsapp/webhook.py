"""Receives incoming messages from the WhatsApp Cloud API.

Meta calls us (a webhook):
- GET  /webhook  once, to check we own the URL (echo back hub.challenge)
- POST /webhook  for every new message, as JSON

We answer 200 straight away and do the slow work (LLM + reply) in a background
task: if Meta doesn't get a quick 200, it sends the same message again.
"""

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from app.agent.conversation import handle_message
from app.config import get_settings
from app.language import phrases
from app.store import get_store, hide
from app.whatsapp.client import WhatsAppError, send_text

log = logging.getLogger(__name__)
router = APIRouter()


@dataclass
class IncomingMessage:
    id: str
    sender: str  # phone number, e.g. "919812345678"
    text: str | None  # None for photos, voice notes, stickers...
    name: str | None = None  # what they call themselves on WhatsApp


# ---------- 1. verification handshake ----------


@router.get("/webhook")
def verify(request: Request) -> Response:
    params = request.query_params
    expected = get_settings().whatsapp_verify_token
    if (
        expected
        and params.get("hub.mode") == "subscribe"
        and params.get("hub.verify_token") == expected
    ):
        return Response(content=params.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(status_code=403, detail="Verification failed")


# ---------- 2. incoming messages ----------


@router.post("/webhook")
async def receive(request: Request, background: BackgroundTasks) -> dict:
    raw = await request.body()
    check_signature(raw, request.headers.get("X-Hub-Signature-256"))

    for message in parse_messages(json.loads(raw)):
        # Saved before we say "200, got it": if we crash now, we can still answer later
        if not get_store().receive(message.id, message.sender, message.text):
            log.info("Skipping duplicate message %s", message.id)
            continue
        background.add_task(process, message)

    return {"status": "ok"}  # fast 200, before any LLM work


def process(message: IncomingMessage) -> None:
    """Runs after the 200 has been sent: think, then reply."""
    log.info("Message from %s", hide(message.sender))  # no text or full number in the logs
    try:
        send_text(message.sender, handle_message(message.sender, message.text, get_store(), name=message.name))
    except WhatsAppError as e:
        log.error("Could not send reply to %s: %s", hide(message.sender), e)
    except Exception:
        log.exception("Failed on a message from %s", hide(message.sender))
        try_to_apologise(message.sender)
    finally:
        # Even after an error: a message that breaks us must not be retried forever
        get_store().finish(message.id)
    send_news()


def send_news() -> None:
    """Tell the rest of a group what just happened. Each message is taken before it is sent: losing
    one is better than sending it again and again, and the next reply shows the group anyway."""
    for user_id, text in get_store().take_news():
        try:
            send_text(user_id, text)
        except WhatsAppError as e:
            log.error("Could not send group news to %s: %s", hide(user_id), e)


def try_to_apologise(to: str) -> None:
    """Our bug, but silence would be worse."""
    try:
        send_text(to, phrases(get_store().get_profile(to).language)("busy"))
    except WhatsAppError as e:
        log.error("Could not send the apology either: %s", e)


def answer_leftovers() -> None:
    """After a restart: answer messages we accepted but never replied to."""
    for row in get_store().unfinished():
        process(IncomingMessage(id=row["message_id"], sender=row["user_id"], text=row["text"]))


def parse_messages(payload: dict) -> list[IncomingMessage]:
    """Dig the messages out of Meta's nested JSON.

    Shape: entry[] -> changes[] -> value -> messages[]. Delivery and read receipts
    arrive on the same URL under value.statuses, and we ignore those.
    """
    found = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for msg in value.get("messages", []):
                text = msg.get("text", {}).get("body") if msg.get("type") == "text" else None
                found.append(IncomingMessage(id=msg["id"], sender=msg["from"], text=text,
                                             name=names.get(msg["from"])))
    return found


# ---------- safety: signatures ----------


def check_signature(raw_body: bytes, header: str | None) -> None:
    """Reject requests that weren't signed by Meta with our app secret.

    Skipped if WHATSAPP_APP_SECRET isn't set (handy for first experiments).
    """
    secret = get_settings().whatsapp_app_secret
    if not secret:
        return
    expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    # compare_digest takes the same time whether the first or last character differs,
    # so an attacker can't guess the signature one character at a time.
    if not header or not hmac.compare_digest(header, expected):
        raise HTTPException(status_code=401, detail="Bad signature")
