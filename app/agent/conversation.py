"""The single entry point for every channel: one message in, one reply out.

The terminal (cli.py) and WhatsApp both call handle_message. It only deals in plain
text; the thinking happens in the orchestrator.

A few things are handled here by code and never reach a model: choosing a language,
starting over, a YES to a price, and people's rights over their own data.
"""

import hashlib
import logging
from datetime import date

from app.agent import group, group_reply, replies
from app.agent.approval import answer_quote
from app.agent.group_tools import GroupToolbox
from app.agent.llm import LLMUnavailable
from app.agent.orchestrator import run_agent
from app.agent.tools import Toolbox
from app.language import (
    agrees, choose_language_text, is_command, named_language, phrases, read_choice, tidy,
)
from app.store import Conversation, MemoryStore, hide
from app.uploads.files import UploadProblem
from app.uploads.reader import Reading, clean, read_upload
from app.uploads.voice import is_voice, listen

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
    name: str | None = None,
) -> str:
    """Read one message and return the bot's reply.

    `upload` is a voice note, or a photo or PDF with `text` as its caption. No text and no upload
    means something we can't read, such as a video. `name` is what they call
    themselves on WhatsApp, so friends in a group can see who is who.
    """
    with store.lock(user_id):
        profile = store.get_profile(user_id)
        if clean(name) not in (None, profile.name):
            profile.name = clean(name)
            store.save(user_id, store.get(user_id), profile)
        reading = None
        if upload:
            try:
                if is_voice(upload):
                    return _handle_voice(user_id, upload, store, today)
                reading = _read(user_id, upload, store)
            except UploadProblem as problem:
                return phrases(store.get_profile(user_id).language)(problem.key)
            except LLMUnavailable as e:
                log.error("%s: %s", hide(user_id), e)
                return phrases(store.get_profile(user_id).language)("busy")
        return _handle(user_id, (text or "").strip(), store, today, reading)


def _handle_voice(user_id: str, upload: bytes, store: MemoryStore, today: date | None) -> str:
    """Write it down, then treat it like a typed message. They always see what we heard, so a
    wrong word is noticed. Neither the recording nor a copy of it is kept."""
    profile = store.get_profile(user_id)
    heard = listen(upload, phrases(profile.language) if profile.language else None)
    about_photo = store.get(user_id).guess and agrees(heard)  # harmless, so it may be spoken
    if must_be_typed(heard) and not about_photo:
        answer = phrases(profile.language)("voice_type_it", text=heard.strip(" .!?।"))
    else:
        answer = _handle(user_id, heard, store, today)
    return f"🎙️ “{heard}”\n\n{answer}"


def must_be_typed(heard: str) -> bool:
    """Spending money and deleting things need a typed word: hearing can go wrong, and anyone
    near the phone can speak."""
    return any(is_command(command, heard) for command in ("yes", "forget", "leave_group"))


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
        for g in store.groups_of(user_id):
            group.leave(store, user_id, g.code, today or date.today())
        store.forget(user_id)
        return say("forgotten")
    if profile.language is None:
        return _first_language(user_id, text, store, today, reading)

    conversation = store.get(user_id)
    joining = group.read_join(text)
    if joining:
        code, details = joining  # "JOIN GOA7K2M, 20 ko nahi aa sakta"
        reply = group.join(store, user_id, conversation, profile, code, today or date.today())
        store.save(user_id, conversation)
        in_group = group.current_group(store, user_id, conversation)
        return f"{reply}\n\n{_ask_agent(user_id, details, store, today)}" if details and in_group else reply
    if conversation.group_code and not group.current_group(store, user_id, conversation):
        conversation.group_code = None  # everyone left, or it is long over
        store.save(user_id, conversation)
    if reading and conversation.group_code:
        return say("group_no_files")
    if reading:  # its caption is about the file, so it is never read as a command
        return _ask_agent(user_id, text, store, today, reading)
    if not text:
        return say("cant_read")
    if is_command("reset", text):
        store.reset(user_id)
        return say("welcome")

    if is_command("show_data", text):
        return replies.show_details(say, profile, store.past_trips(user_id), conversation.trip,
                                    list(store.readings(user_id).values()), store.groups_of(user_id))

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

    if conversation.group_code:
        answer = _group_command(user_id, text, store, conversation, today or date.today())
        return answer or _ask_agent(user_id, text, store, today)
    if is_command("group", text):
        g = group.start(store, user_id, conversation, profile)
        store.save(user_id, conversation)
        return group_reply.show_created(say, g, user_id)

    if is_command("show_plan", text) and conversation.trip.destination:
        toolbox = Toolbox(conversation, profile, text, today or date.today(), store, user_id)
        toolbox.run("show_plan", "{}")  # we tell people to type this, so it must always work
        conversation.remember(text, "", toolbox.shown)
        store.save(user_id, conversation)
        return toolbox.card

    answer = answer_quote(say, conversation, text)  # a yes to a price is never left to the model
    if answer:
        conversation.remember(text, "", "the booking" if conversation.booking else "the final price")
        store.save(user_id, conversation)
        return answer

    if conversation.guess and agrees(text):  # "Is this Palolem Beach?" "Haan, Delhi se jaana hai"
        sure = conversation.guess.model_copy(update={"confidence": 1.0})
        more = text if len(text.split()) > 2 else ""
        return _ask_agent(user_id, more, store, today, Reading(kind="place", place=sure))
    return _ask_agent(user_id, text, store, today)


def _group_command(user_id: str, text: str, store: MemoryStore, conversation: Conversation,
                   today: date) -> str | None:
    """A vote, leaving, or asking for the options: clear words that code reads itself.
    None = ask the agent."""
    g = group.current_group(store, user_id, conversation)
    if is_command("leave_group", text):
        group.leave(store, user_id, g.code, today)
        conversation.group_code = None
        store.save(user_id, conversation)
        return phrases(store.get_profile(user_id).language)("group_left")
    if is_command("plan_group", text):  # works even when the model is down
        toolbox = GroupToolbox(conversation, store.get_profile(user_id), text, today, store, user_id)
        toolbox.run("suggest_options", "{}")
        return toolbox.card
    number = group.read_vote(g, text)
    return group.vote(store, user_id, g.code, number) if number else None


def _ask_agent(
    user_id: str, text: str, store: MemoryStore, today: date | None, reading: Reading | None = None
) -> str:
    conversation, profile = store.get(user_id), store.get_profile(user_id)
    asked = conversation.guess
    conversation.choosing_language = False
    try:
        reply = run_agent(conversation, text, today, profile, store.past_trips(user_id), reading,
                          store, user_id)
    except LLMUnavailable as e:
        log.error("%s: %s", hide(user_id), e)  # our problem: don't tell them to rephrase
        return phrases(profile.language)("busy")  # their own trip is as it was. What a
        # tool already wrote to a group stays, and saying it again does no harm

    if conversation.guess is asked:
        conversation.guess = None  # only the very next message can answer "is this Palolem?"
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
