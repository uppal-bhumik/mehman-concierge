"""The single entry point for every channel: one message in, one reply out.

The terminal (cli.py) and WhatsApp both call handle_message. It only deals in plain
text; the thinking happens in the orchestrator.

A few things are handled here by code and never reach a model: choosing a language,
starting over, a YES to a price, and people's rights over their own data.
"""

import hashlib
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
from app.uploads.files import UploadProblem
from app.uploads.reader import Reading, read_upload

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
    upload: bytes | None = None,
) -> str:
    """Read one message and return the bot's reply.

    `upload` is a photo or PDF, and then `text` is its caption. No text and no upload means
    something we can't read, such as a voice note or a sticker.
    """
    with store.lock(user_id):
        reading = None
        if upload:
            try:
                reading = _read(user_id, upload, store)
            except UploadProblem as problem:
                return phrases(store.get_profile(user_id).language)(problem.key)
            except LLMUnavailable as e:
                log.error("%s: %s", hide(user_id), e)
                return phrases(store.get_profile(user_id).language)("busy")
        return _handle(user_id, (text or "").strip(), store, today, reading)


def _read(user_id: str, upload: bytes, store: MemoryStore) -> Reading:
    file_hash = hashlib.sha256(upload).hexdigest()
    known = store.readings(user_id).get(file_hash)
    if known:
        return known
    reading = read_upload(upload)
    store.save_reading(user_id, file_hash, reading)
    return reading


def opening(user_id: str, store: MemoryStore) -> str:
    """What to show before they have typed anything (only the terminal can do this)."""
    language = store.get_profile(user_id).language
    return phrases(language)("welcome") if language else choose_language_text()


def _handle(
    user_id: str, text: str, store: MemoryStore, today: date | None, reading: Reading | None = None
) -> str:
    profile = store.get_profile(user_id)
    say = phrases(profile.language)
    if is_command("forget", text):  # must work for everyone, language or not
        store.forget(user_id)
        return say("forgotten")
    if profile.language is None:
        return _first_language(user_id, text, store, today, reading)
    if reading:  # its caption is about the file, so it is never read as a command
        return _ask_agent(user_id, text, store, today, reading)
    if not text:
        return say("only_text")
    if is_command("reset", text):
        store.reset(user_id)
        return say("welcome")

    conversation = store.get(user_id)
    if is_command("show_data", text):
        return replies.show_details(say, profile, store.past_trips(user_id), conversation.trip,
                                    list(store.readings(user_id).values()))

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

    if conversation.guess and is_command("yes", text):  # "Is this Palolem Beach?" "Yes"
        sure = conversation.guess.model_copy(update={"confidence": 1.0})
        return _ask_agent(user_id, "", store, today, Reading(kind="place", place=sure))
    return _ask_agent(user_id, text, store, today)


def _ask_agent(
    user_id: str, text: str, store: MemoryStore, today: date | None, reading: Reading | None = None
) -> str:
    conversation, profile = store.get(user_id), store.get_profile(user_id)
    conversation.guess = None  # only the very next "yes" can mean the photo
    conversation.choosing_language = False
    try:
        reply = run_agent(conversation, text, today, profile, store.past_trips(user_id), reading)
    except LLMUnavailable as e:
        log.error("%s: %s", hide(user_id), e)  # our problem: don't tell them to rephrase
        return phrases(profile.language)("busy")  # nothing saved, so the trip is as it was

    store.save(user_id, conversation, profile)
    return reply


def _first_language(
    user_id: str, text: str, store: MemoryStore, today: date | None, reading: Reading | None
) -> str:
    """Nobody is answered before they pick a language, but what they asked isn't lost:
    it is kept, and answered as soon as they choose."""
    conversation = store.get(user_id)
    choice = None if reading else read_choice(text)
    if choice is None:
        if reading:
            earlier = conversation.waiting_upload
            if earlier and earlier.kind == reading.kind == "flight_ticket":
                reading.flights = earlier.flights + reading.flights  # the way there, then the way back
            conversation.waiting_upload = reading
            store.save(user_id, conversation)
        if text and tidy(text) not in GREETINGS:
            waiting = f"{conversation.waiting}\n{text}" if conversation.waiting else text
            conversation.waiting = waiting[-MAX_WAITING:]
            store.save(user_id, conversation)
        return choose_language_text()

    waiting, conversation.waiting = conversation.waiting, None
    reading, conversation.waiting_upload = conversation.waiting_upload, None
    profile = store.get_profile(user_id)
    profile.language = choice
    store.save(user_id, conversation, profile)
    if waiting or reading:
        return _handle(user_id, waiting or "", store, today, reading)
    say = phrases(choice)
    return f"{say('language_set')}\n\n{say('welcome')}"
