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
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from app.agent.conversation import handle_message
from app.config import get_settings
from app.store import ConversationStore
from app.whatsapp.client import WhatsAppError, send_text

log = logging.getLogger(__name__)
router = APIRouter()
store = ConversationStore()  # one memory for all WhatsApp users, keyed by phone number

NOT_TEXT_REPLY = "I can only read text messages for now 🙏 Please type your trip details."


@dataclass
class IncomingMessage:
    id: str
    sender: str  # phone number, e.g. "919812345678"
    text: str | None  # None for photos, voice notes, stickers...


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
        if already_seen(message.id):
            log.info("Skipping duplicate message %s", message.id)
            continue
        background.add_task(process, message)

    return {"status": "ok"}  # fast 200, before any LLM work


def process(message: IncomingMessage) -> None:
    """Runs after the 200 has been sent: think, then reply."""
    log.info("From %s: %r", message.sender, message.text)
    if message.text is None:
        reply = NOT_TEXT_REPLY
    else:
        reply = handle_message(message.sender, message.text, store)
    try:
        send_text(message.sender, reply)
    except WhatsAppError as e:
        log.error("Could not send reply to %s: %s", message.sender, e)


def parse_messages(payload: dict) -> list[IncomingMessage]:
    """Dig the messages out of Meta's nested JSON.

    Shape: entry[] -> changes[] -> value -> messages[]. Delivery and read receipts
    arrive on the same URL under value.statuses, and we ignore those.
    """
    found = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                text = msg.get("text", {}).get("body") if msg.get("type") == "text" else None
                found.append(IncomingMessage(id=msg["id"], sender=msg["from"], text=text))
    return found


# ---------- safety: signatures and duplicates ----------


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


_seen_ids: OrderedDict[str, None] = OrderedDict()
MAX_SEEN = 1000  # remember the last 1000 message IDs, forget older ones


def already_seen(message_id: str) -> bool:
    if message_id in _seen_ids:
        return True
    _seen_ids[message_id] = None
    if len(_seen_ids) > MAX_SEEN:
        _seen_ids.popitem(last=False)  # drop the oldest
    return False
