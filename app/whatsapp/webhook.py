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
from app.language import (
    LANGUAGE_BUTTON, LANGUAGE_QUESTION, choose_language_text, language_rows, phrases,
)
from app.store import get_store, hide
from app.uploads.files import UploadProblem
from app.whatsapp.channel import download, send_list, send_text, show_typing
from app.whatsapp.client import WhatsAppError

log = logging.getLogger(__name__)
router = APIRouter()

# A 👍 under a message isn't a question, and certainly not a yes to a price
NO_ANSWER_NEEDED = {"reaction", "system"}


@dataclass
class IncomingMessage:
    id: str
    sender: str  # phone number, e.g. "919812345678"
    text: str | None  # what they wrote, tapped, or put under a photo
    media_id: str | None = None  # a photo, PDF or voice note, still at WhatsApp (an address at Vonage)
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
        accept(message, background)
    return {"status": "ok"}  # fast 200, before any LLM work


def accept(message: IncomingMessage, background: BackgroundTasks) -> None:
    """Saved before we say "200, got it": if we crash now, we can still answer later."""
    if not get_store().receive(message.id, message.sender, message.text, message.media_id):
        log.info("Skipping duplicate message %s", message.id)
        return
    background.add_task(process, message)


def process(message: IncomingMessage) -> None:
    """Runs after the 200 has been sent: think, then reply."""
    log.info("Message from %s", hide(message.sender))  # no text or full number in the logs
    try:
        # One at a time per person, so "this is my ticket" doesn't overtake the ticket itself
        with get_store().lock(message.sender):
            show_typing(message.id)
            send_reply(message.sender, think(message))
    except WhatsAppError as e:
        log.error("Could not send reply to %s: %s", hide(message.sender), e)
    except Exception:
        log.exception("Failed on a message from %s", hide(message.sender))
        try_to_apologise(message.sender)
    finally:
        # Even after an error: a message that breaks us must not be retried forever
        get_store().finish(message.id)
    send_news()


def think(message: IncomingMessage) -> str:
    say = phrases(get_store().get_profile(message.sender).language)
    upload = None
    if message.media_id:
        try:
            upload = download(message.media_id)
        except UploadProblem as problem:
            return say(problem.key)
        except WhatsAppError as e:
            log.error("Could not get a file from %s: %s", hide(message.sender), e)
            return say("busy")  # asks them to send it again
    return handle_message(message.sender, message.text, get_store(), upload=upload, name=message.name)


def send_reply(to: str, reply: str) -> None:
    """Plain text, except the language question: tapping is easier than typing a number."""
    menu = choose_language_text()
    if reply.endswith(menu):
        try:
            question = reply.removesuffix(menu) + LANGUAGE_QUESTION  # keeps "🎙️ what we heard"
            if send_list(to, question, LANGUAGE_BUTTON, language_rows()):
                return
        except WhatsAppError as e:
            log.warning("Could not send the list, sending text: %s", e)
    send_text(to, reply)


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
        process(IncomingMessage(id=row["message_id"], sender=row["user_id"], text=row["text"],
                                media_id=row["media_id"]))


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
                if msg.get("type") in NO_ANSWER_NEEDED:
                    continue
                if not msg.get("from"):
                    # People with a WhatsApp username can hide their number. We can't answer them yet
                    log.warning("Skipping message %s: no phone number", msg.get("id"))
                    continue
                text, media_id = read_content(msg)
                found.append(IncomingMessage(id=msg["id"], sender=msg["from"], text=text, media_id=media_id,
                                             name=names.get(msg["from"])))
    return found


def read_content(msg: dict) -> tuple[str | None, str | None]:
    """(text, id of a file). Both None for what we can't use: a video, a sticker, a location."""
    kind = msg.get("type")
    content = msg.get(kind) or {}
    if kind == "text":
        return content.get("body"), None
    if kind in ("image", "document", "audio"):
        return content.get("caption"), content.get("id")
    if kind == "interactive":  # they tapped a row of our list. Its id is a language's name
        return content.get("list_reply", {}).get("id"), None
    return None, None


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
