"""The single entry point for every channel: one message in, one reply out.

The terminal (cli.py) and WhatsApp both call handle_message. It only deals in plain
text; the thinking happens in the orchestrator.

A few things are handled here by code and never reach a model: choosing a language,
starting over, a YES to a price, and people's rights over their own data.
"""

import logging
from datetime import date

from app.agent import replies
from app.agent.approval import answer_quote
from app.agent.llm import LLMUnavailable
from app.agent.orchestrator import run_agent
from app.language import (
    choose_language_text, is_command, named_language, phrases, read_choice, tidy,
)
from app.store import MemoryStore, hide

log = logging.getLogger(__name__)

# Not worth keeping while they choose a language: there is nothing to answer
GREETINGS = {tidy(word) for word in (
    "hi", "hii", "hello", "hey", "start", "namaste", "namaskar", "नमस्ते", "नमस्कार", "kem cho",
    "કેમ છો", "નમસ્તે", "sat sri akal", "ਸਤ ਸ੍ਰੀ ਅਕਾਲ", "vanakkam", "வணக்கம்")}
MAX_WAITING = 1000  # characters kept while someone is still choosing


def handle_message(
    user_id: str,
    text: str | None,
    store: MemoryStore,
    today: date | None = None,
) -> str:
    """Read one message and return the bot's reply. None = a photo, voice note, sticker..."""
    with store.lock(user_id):
        return _handle(user_id, (text or "").strip(), store, today)


def opening(user_id: str, store: MemoryStore) -> str:
    """What to show before they have typed anything (only the terminal can do this)."""
    language = store.get_profile(user_id).language
    return phrases(language)("welcome") if language else choose_language_text()


def _handle(user_id: str, text: str, store: MemoryStore, today: date | None) -> str:
    profile = store.get_profile(user_id)
    say = phrases(profile.language)
    if is_command("forget", text):  # must work for everyone, language or not
        store.forget(user_id)
        return say("forgotten")
    if profile.language is None:
        return _first_language(user_id, text, store, today)
    if not text:
        return say("only_text")
    if is_command("reset", text):
        store.reset(user_id)
        return say("welcome")

    conversation, past_trips = store.get(user_id), store.past_trips(user_id)
    if is_command("show_data", text):
        return replies.show_details(say, profile, past_trips, conversation.trip)

    # "language" shows the menu again, so right after that a bare "4" means Gujarati
    if is_command("language", text):
        conversation.choosing_language = True
        store.save(user_id, conversation)
        return choose_language_text()
    choice = read_choice(text) if conversation.choosing_language else named_language(text)
    conversation.choosing_language = False
    if choice:
        profile.language = choice
        store.save(user_id, conversation, profile)
        return phrases(choice)("language_set")

    answer = answer_quote(say, conversation, text)  # a yes to a price is never left to the model
    if answer:
        conversation.remember(text, "", "the booking" if conversation.booking else "the final price")
        store.save(user_id, conversation)
        return answer

    try:
        reply = run_agent(conversation, text, today, profile, past_trips)
    except LLMUnavailable as e:
        log.error("%s: %s", hide(user_id), e)  # our problem: don't tell them to rephrase
        return say("busy")  # nothing saved, so the trip is as it was

    store.save(user_id, conversation, profile)
    return reply


def _first_language(user_id: str, text: str, store: MemoryStore, today: date | None) -> str:
    """Nobody is answered before they pick a language, but what they asked isn't lost:
    it is kept, and answered as soon as they choose."""
    conversation = store.get(user_id)
    choice = read_choice(text)
    if choice is None:
        if text and tidy(text) not in GREETINGS:
            waiting = f"{conversation.waiting}\n{text}" if conversation.waiting else text
            conversation.waiting = waiting[-MAX_WAITING:]
            store.save(user_id, conversation)
        return choose_language_text()

    waiting, conversation.waiting = conversation.waiting, None
    profile = store.get_profile(user_id)
    profile.language = choice
    store.save(user_id, conversation, profile)
    if waiting:
        return _handle(user_id, waiting, store, today)
    say = phrases(choice)
    return f"{say('language_set')}\n\n{say('welcome')}"
