"""The single entry point for every channel: one message in, one reply out.

The terminal (cli.py) and WhatsApp both call handle_message. It only deals in plain
text; the thinking happens in the orchestrator.
"""

import logging
from datetime import date

from app.agent import replies
from app.agent.approval import answer_quote
from app.agent.llm import LLMUnavailable
from app.agent.orchestrator import run_agent
from app.store import ConversationStore

log = logging.getLogger(__name__)

RESET_WORDS = {"new trip", "reset", "restart", "start over", "naya trip"}


def handle_message(
    user_id: str,
    text: str,
    store: ConversationStore,
    today: date | None = None,
) -> str:
    """Read one message from a user and return the bot's reply."""
    text = text.strip()

    if text.lower() in RESET_WORDS:
        store.reset(user_id)
        return replies.WELCOME

    conversation = store.get(user_id)

    answer = answer_quote(conversation, text)  # a yes to a price is never left to the model
    if answer:
        conversation.remember(text, "", "the booking" if conversation.booking else "the final price")
        store.save(user_id, conversation)
        return answer

    try:
        reply = run_agent(conversation, text, today)
    except LLMUnavailable as e:
        log.error("%s", e)  # our problem: don't tell them to rephrase
        return replies.BUSY  # nothing saved, so the trip is as it was

    store.save(user_id, conversation)
    return reply
