"""The single entry point for every channel: one message in, one reply out.

The terminal (cli.py) and WhatsApp both call handle_message. It only deals in plain
text; the thinking happens in the orchestrator.

A few things are handled here by code and never reach a model: starting over, a YES to
a price, and people's rights over their own data.
"""

import logging
from datetime import date

from app.agent import replies
from app.agent.approval import answer_quote
from app.agent.llm import LLMUnavailable
from app.agent.orchestrator import run_agent
from app.store import MemoryStore, hide

log = logging.getLogger(__name__)

RESET_WORDS = {"new trip", "reset", "restart", "start over", "naya trip"}
SHOW_DATA_WORDS = {"my details", "my data", "meri details", "meri details dikhao", "mera data dikhao"}
FORGET_WORDS = {"forget me", "delete my data", "mera data delete karo", "mujhe bhool jao"}


def handle_message(
    user_id: str,
    text: str,
    store: MemoryStore,
    today: date | None = None,
) -> str:
    """Read one message from a user and return the bot's reply."""
    with store.lock(user_id):
        return _handle(user_id, text.strip(), store, today)


def _handle(user_id: str, text: str, store: MemoryStore, today: date | None) -> str:
    command = text.casefold().strip(" .!")
    if command in RESET_WORDS:
        store.reset(user_id)
        return replies.WELCOME
    if command in FORGET_WORDS:
        store.forget(user_id)
        return replies.FORGOTTEN

    conversation, profile = store.get(user_id), store.get_profile(user_id)
    past_trips = store.past_trips(user_id)
    if command in SHOW_DATA_WORDS:
        return replies.show_details(profile, past_trips, conversation.trip)

    answer = answer_quote(conversation, text)  # a yes to a price is never left to the model
    if answer:
        conversation.remember(text, "", "the booking" if conversation.booking else "the final price")
        store.save(user_id, conversation)
        return answer

    try:
        reply = run_agent(conversation, text, today, profile, past_trips)
    except LLMUnavailable as e:
        log.error("%s: %s", hide(user_id), e)  # our problem: don't tell them to rephrase
        return replies.BUSY  # nothing saved, so the trip is as it was

    store.save(user_id, conversation, profile)
    return reply
