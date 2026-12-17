"""Receives messages from Vonage's WhatsApp sandbox.

Vonage calls two addresses, both set on its dashboard's Sandbox page:
- POST /vonage/inbound  for every message a traveller sends
- POST /vonage/status   what happened to ours: delivered, read, rejected...

Only their JSON is different from Meta's. Everything after that is shared with webhook.py.
"""

import base64
import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request

from app.config import get_settings
from app.store import hide
from app.whatsapp.webhook import NO_ANSWER_NEEDED, IncomingMessage, accept

log = logging.getLogger(__name__)
router = APIRouter()


@router.post("/vonage/inbound")
async def inbound(request: Request, background: BackgroundTasks) -> dict:
    raw = await request.body()
    check_signature(raw, request.headers.get("Authorization"))
    message = parse_message(json.loads(raw))
    if message:
        accept(message, background)
    return {"status": "ok"}  # fast 200, before any LLM work


@router.post("/vonage/status")
async def status(request: Request) -> dict:
    """Without this we'd never know that a reply was refused: sending it only says "accepted"."""
    raw = await request.body()
    check_signature(raw, request.headers.get("Authorization"))
    report = json.loads(raw)
    if report.get("status") in ("rejected", "undeliverable", "failed"):
        log.error("Vonage could not deliver to %s: %s", hide(str(report.get("to"))), report.get("error"))
    return {"status": "ok"}


def parse_message(payload: dict) -> IncomingMessage | None:
    """None if it isn't a message, or is one that needs no answer."""
    kind, sender, message_id = (payload.get(key) for key in ("message_type", "from", "message_uuid"))
    if not (kind and sender and message_id) or kind in NO_ANSWER_NEEDED:
        return None
    content = payload.get(kind)
    text = media = None  # both None: something we can't use, such as a video
    if kind == "text":
        text = content
    elif kind in ("image", "file", "audio") and content:
        text, media = content.get("caption"), content.get("url")
    return IncomingMessage(id=message_id, sender=sender, text=text, media_id=media,
                           name=(payload.get("profile") or {}).get("name"))


def check_signature(raw: bytes, header: str | None) -> None:
    """Reject requests Vonage didn't sign. Skipped if VONAGE_SIGNATURE_SECRET isn't set.

    The header holds a JWT: three parts joined by dots. The last one signs the first two with our
    shared secret, and the middle one holds a fingerprint of the message.
    """
    secret = get_settings().vonage_signature_secret
    if not secret:
        return
    try:
        signed, signature = (header or "").removeprefix("Bearer ").rsplit(".", 1)
        expected = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest()
        claims = json.loads(from_base64(signed.split(".")[1]))
        valid = (hmac.compare_digest(from_base64(signature), expected)
                 and hmac.compare_digest(claims["payload_hash"], hashlib.sha256(raw).hexdigest()))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise HTTPException(status_code=401, detail="Bad signature")


def from_base64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
