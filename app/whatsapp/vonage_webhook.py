"""WhatsApp via the Vonage Messages API Sandbox: a third adapter for the same bot.

Vonage calls two URLs (set on the dashboard's Sandbox page):
- POST /vonage/inbound  every message the traveller sends, as JSON
- POST /vonage/status   what happened to OUR messages (delivered, read, rejected...)

Same pattern as the Meta adapter: answer 200 at once (Vonage retries anything else),
think in a background task, then send the reply with an API call.

    Vonage JSON  ->  plain text  ->  handle_message()  ->  plain text  ->  API call
"""

import logging

from fastapi import APIRouter, BackgroundTasks, Request

from app.agent.conversation import handle_message
from app.store import ConversationStore
from app.whatsapp.vonage_client import VonageError, send_whatsapp
from app.whatsapp.webhook import NOT_TEXT_REPLY, already_seen

log = logging.getLogger(__name__)
router = APIRouter()
store = ConversationStore()


@router.post("/vonage/inbound")
async def inbound(request: Request, background: BackgroundTasks) -> dict:
    payload = await request.json()

    sender = payload.get("from")  # traveller, digits only: "919812345678"
    bot_number = payload.get("to")  # the sandbox number: "14157386102"
    if not (sender and bot_number):
        log.warning("Unexpected Vonage payload, ignoring: %s", payload)
        return {"status": "ignored"}

    message_id = payload.get("message_uuid", "")
    if message_id and already_seen(message_id):
        log.info("Skipping duplicate Vonage message %s", message_id)
        return {"status": "duplicate"}

    text = payload.get("text") if payload.get("message_type") == "text" else None
    log.info("Vonage from %s: %r", sender, text)
    background.add_task(reply, sender, bot_number, text)
    return {"status": "ok"}  # fast 200, before any LLM work


def reply(sender: str, bot_number: str, text: str | None) -> None:
    """Runs after the 200 has been sent: think, then send the reply."""
    answer = NOT_TEXT_REPLY if not text else handle_message(sender, text.strip(), store)
    try:
        send_whatsapp(from_=bot_number, to=sender, text=answer)
    except VonageError as e:
        log.error("Could not send Vonage reply to %s: %s", sender, e)


@router.post("/vonage/status")
async def status(request: Request) -> dict:
    """Delivery reports for our replies. Failures are logged with Vonage's reason."""
    payload = await request.json()
    state = payload.get("status")
    if state in ("rejected", "undeliverable", "failed"):
        log.error("Vonage could not deliver to %s: %s", payload.get("to"), payload.get("error", payload))
    else:
        log.info("Vonage status for %s: %s", payload.get("to"), state)
    return {"status": "ok"}
