"""Tests for languages: choosing one, remembering it, and the translation files.

All offline. They prove the files are complete and safe (no lost price, no broken command).
They can't prove a sentence sounds natural: that needs someone who speaks the language.
Run: python -m pytest tests/test_language.py -v
"""

import re
import unicodedata
from datetime import date

import pytest

from app.agent import orchestrator, plan_reply, replies
from app.agent.checks import check_reply, find_numbers, find_times
from app.agent.conversation import handle_message, opening
from app.language import (
    LANGUAGES, choose_language_text, command_words, is_command, load, phrases, read_choice, tidy,
)
from app.models import Trip
from app.store import MemoryStore
from app.travel.planner import build_plan
from scripts.translate_phrases import problems, travel_words
from tests.fakes import FakeLLM, reply, tools

GOA = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=5)
OTHERS = [code for code in LANGUAGES if code != "en"]
GUJARATI_HELLO = "તમારો પ્લાન તૈયાર છે!"


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "test.db")


@pytest.fixture
def script(monkeypatch):
    def _script(*answers):
        llm = FakeLLM(*answers)
        monkeypatch.setattr(orchestrator, "ask_llm", llm)
        return llm
    return _script


# ---------- choosing ----------


def test_language_is_asked_first_and_no_model_is_called(store, script):
    model = script()  # any LLM call would fail
    assert handle_message("u1", "hi", store) == choose_language_text()
    assert phrases("gu")("welcome") in handle_message("u1", "4", store)
    assert store.get_profile("u1").language == "gu" and model.seen == []


def test_what_they_asked_first_is_answered_after_choosing(store, script):
    """Nobody should have to type their trip twice."""
    model = script(tools(("update_trip", GOA)), reply(GUJARATI_HELLO))
    assert handle_message("u1", "Delhi se Goa 20 Jan", store) == choose_language_text()
    assert handle_message("u1", "3 nights, 5 log", store) == choose_language_text()
    answer = handle_message("u1", "Gujarati", store)
    assert GUJARATI_HELLO in answer and "₹81,300" in answer and "ગોવા" in answer
    assert "Delhi se Goa 20 Jan\\n3 nights, 5 log" in model.seen[0]
    assert "Reply language: Gujarati" in model.seen[0]
    assert store.get("u1").waiting is None


@pytest.mark.parametrize("text, code", [
    ("4", "gu"), ("4.", "gu"), ("४", "gu"), ("Gujarati", "gu"), ("ગુજરાતી", "gu"),
    ("Marathi please", "mr"), ("Tamil la pesu", "ta"), ("हिन्दी", "hi"), ("hinglish", "hinglish"),
    ("8", None), ("0", None), ("Hindi ya English", None), ("3 log", None), ("", None),
    ("we want a guide who speaks English in Dubai", None),
])
def test_reading_the_choice(text, code):
    assert read_choice(text) == code


def test_photo_before_choosing_gets_the_menu_then_a_clear_no(store):
    assert handle_message("u1", None, store) == choose_language_text()
    handle_message("u1", "2", store)
    assert handle_message("u1", None, store) == phrases("hi")("cant_read")


# ---------- remembering and switching ----------


def test_language_survives_new_trip_and_restart_but_not_forget_me(store, tmp_path):
    handle_message("u1", "6", store)
    again = MemoryStore(tmp_path / "test.db")
    assert handle_message("u1", "new trip", again) == phrases("pa")("welcome")
    assert opening("u1", again) == phrases("pa")("welcome")  # the terminal doesn't ask again
    assert handle_message("u1", "forget me", again) == phrases("pa")("forgotten")
    assert handle_message("u1", "hi", again) == choose_language_text()


def test_switching_from_the_menu(store, script):
    handle_message("u1", "1", store)
    assert handle_message("u1", "language", store) == choose_language_text()
    assert handle_message("u1", "7", store) == phrases("ta")("language_set")
    model = script(reply("எத்தனை பேர்?"))
    handle_message("u1", "4", store)  # an ordinary 4 again, not "Gujarati"
    assert store.get_profile("u1").language == "ta" and len(model.seen) == 1


def test_menu_can_be_ignored(store, script):
    handle_message("u1", "1", store)
    handle_message("u1", "language", store)
    script(tools(("update_trip", GOA)), reply("Ready!"))
    assert "₹81,300 total" in handle_message("u1", "Delhi to Goa...", store)


def test_switching_in_a_sentence_also_changes_the_card(store, script):
    """The plan was made before the switch: the card must still come out in Gujarati."""
    handle_message("u1", "1", store)
    script(tools(("update_trip", GOA), ("change_language", {"language": "Gujarati"})), reply(GUJARATI_HELLO))
    answer = handle_message("u1", "Goa trip, ane Gujarati ma vaat karo", store)
    assert phrases("gu")("days_title") in answer and "Day by day" not in answer


def test_model_is_told_their_own_word_for_yes(store, script):
    handle_message("u1", "4", store)
    script(tools(("update_trip", GOA)), reply(GUJARATI_HELLO))
    handle_message("u1", "...", store)
    model = script(tools(("ask_to_book", {})), reply("બુક કરવા માટે હા લખો."))
    assert "*હા*" in handle_message("u1", "book kari do", store) and "હા" in model.seen[1]
    assert "DEMO-" in handle_message("u1", "હા", store)


def test_language_we_do_not_speak(store, script):
    handle_message("u1", "1", store)
    model = script(tools(("change_language", {"language": "French"})), reply("Sorry, not French."))
    handle_message("u1", "parlez français", store)
    assert "we only speak English, Hindi" in model.seen[1]
    assert store.get_profile("u1").language == "en"


def test_same_trip_in_every_language(store, script):
    """The trip is stored without any language, so switching never replans it."""
    handle_message("u1", "1", store)
    script(tools(("update_trip", GOA)), reply("Ready!"))
    handle_message("u1", "...", store)
    trip = store.get("u1").trip
    for number in "234567":
        handle_message("u1", "language", store)
        handle_message("u1", number, store)
        assert store.get("u1").trip == trip


# ---------- the model must keep to the language ----------


@pytest.mark.parametrize("code, message", [
    ("gu", "Your plan is ready!"),
    ("gu", "आपका प्लान तैयार है!"),  # Hindi letters
    ("ta", "Aapka plan ready hai"),
    ("hinglish", "आपका प्लान तैयार है"),
    ("en", "તમારો પ્લાન તૈયાર છે"),
])
def test_wrong_script_is_caught(code, message):
    assert check_reply(message, "", language=phrases(code)) != []


@pytest.mark.parametrize("code, message", [
    ("gu", "Casa Mirasol Homestay તમારા પરિવાર માટે સારું રહેશે."),
    ("ta", "உங்கள் திட்டம் தயார்!"), ("hinglish", "Aapka plan ready hai!"), ("hi", "🙏"), ("en", ""),
])
def test_right_script_passes_even_with_hotel_names(code, message):
    assert check_reply(message, "", language=phrases(code)) == []


def test_wrong_language_is_sent_back_then_only_the_card_goes_out(store, script):
    handle_message("u1", "4", store)
    model = script(tools(("update_trip", GOA)), *[reply("Your plan is ready!")] * 3)
    answer = handle_message("u1", "...", store)
    assert "write it in Gujarati" in model.seen[2]
    assert "Your plan is ready" not in answer and "₹81,300" in answer


@pytest.mark.parametrize("message", [
    "आपका होटल बुक हो गया है!", "તમારી હોટેલ બુક થઈ ગઈ છે!", "तुमचं हॉटेल बुक झालं आहे!",
    "ਤੁਹਾਡਾ ਹੋਟਲ ਬੁੱਕ ਹੋ ਗਿਆ ਹੈ!", "உங்கள் ஹோட்டல் புக் செய்யப்பட்டது!",
])
def test_false_booking_claims_are_caught_in_every_language(message):
    assert "nothing has been booked" in " ".join(check_reply(message, ""))


@pytest.mark.parametrize("message", [
    "मैंने आपका प्लान अपडेट कर दिया है", "મેં તમારો પ્લાન અપડેટ કરી દીધો છે", "मी तुमचा प्लॅन अपडेट केला आहे",
    "ਮੈਂ ਤੁਹਾਡਾ ਪਲਾਨ ਅੱਪਡੇਟ ਕਰ ਦਿੱਤਾ ਹੈ", "உங்கள் திட்டம் மாற்றப்பட்டது",
])
def test_false_change_claims_are_caught_in_every_language(message):
    assert check_reply(message, "", changed=False) != []
    assert check_reply(message, "", changed=True) == []


def test_numbers_are_read_in_indian_digits_and_units():
    assert find_numbers("₹८१,३००") == {81300} and find_times("१८:१५ ਵਜੇ, 9:05") == {"18:15", "09:05"}
    for text in ("81 हज़ार", "81 હજાર", "81 ਹਜ਼ਾਰ", "81 ஆயிரம்", "81k"):
        assert find_numbers(unicodedata.normalize("NFC", text)) == {81000}


# ---------- the files ----------


@pytest.mark.parametrize("code", OTHERS)
def test_every_text_is_translated_and_nothing_is_lost(code):
    data, english = load(code), load("en")["phrases"]
    assert set(data["phrases"]) == set(english)
    assert set(data["travel"]) == set(travel_words())
    pairs = [(english[key], text) for key, text in data["phrases"].items()] + list(data["travel"].items())
    wrong = {text: found for source, text in pairs if (found := problems(source, text, data["script"]))}
    assert wrong == {}


def test_no_word_means_two_things():
    """'ना' must never be a yes in one language and a no in another."""
    commands = list(load("en")["commands"])
    for code in LANGUAGES:
        assert list(load(code)["commands"]) == commands
    acts = ["yes", "no", "reset", "show_data", "forget", "language", "show_plan", "plan_group"]
    for one in acts:
        for other in acts:
            assert one == other or not command_words(one) & command_words(other)


@pytest.mark.parametrize("code", LANGUAGES)
def test_words_we_tell_people_to_type_really_work(code):
    say = phrases(code)
    for key, command in [("quote_footer", "yes"), ("quote_footer", "no"), ("plan_footer", "reset"),
                         ("details_footer", "forget"), ("booked_footer", "show_plan"),
                         ("rest_same", "show_plan"), ("language_set", "language")]:
        in_stars = re.findall(r"\*([^*]+)\*", say(key))
        assert any(is_command(command, word) for word in in_stars), f"{code} {key}: {in_stars}"


@pytest.mark.parametrize("code", LANGUAGES)
def test_every_card_shows_the_same_facts(code):
    """Whatever the language, the prices and times are those of the English card."""
    say, english = phrases(code), phrases("en")
    trip = Trip(**GOA, budget_inr=60000)
    plan = build_plan(trip)
    for card in (lambda s: plan_reply.show_plan(s, plan), lambda s: plan_reply.show_quote(s, plan),
                 lambda s: replies.trip_summary(s, trip)):
        text = card(say)
        assert find_times(text) == find_times(card(english))
        assert re.findall(r"₹[\d,]+", text).sort() == re.findall(r"₹[\d,]+", card(english)).sort()
        assert "{" not in text


def test_dates_and_counts():
    assert phrases("ta").date(date(2027, 1, 20)) == "20 ஜன"
    assert phrases("en").count("night", 1) == "1 night" and phrases("en").count("night", 2) == "2 nights"


def test_two_ways_of_storing_the_same_word_are_equal():
    assert tidy(unicodedata.normalize("NFD", "ਜੋੜ")) == tidy("ਜੋੜ")


def test_asking_for_the_plan_in_another_language_shows_it(store, script):
    """"Nani ko Gujarati mein plan bhejna hai" got "here is the plan", and no plan."""
    handle_message("u1", "1", store)
    script(tools(("update_trip", GOA)), reply("Ready!"))
    handle_message("u1", "...", store)
    script(tools(("change_language", {"language": "Gujarati"})), reply(GUJARATI_HELLO))
    assert phrases("gu")("days_title") in handle_message("u1", "Nani needs it in Gujarati", store)


def test_changing_language_does_not_lose_a_final_price(store, script):
    handle_message("u1", "1", store)
    script(tools(("update_trip", GOA)), reply("Ready!"), tools(("ask_to_book", {})), reply("Type YES"),
           tools(("change_language", {"language": "Gujarati"})), reply(GUJARATI_HELLO))
    for text in ("...", "book it", "Gujarati please, for nani"):
        handle_message("u1", text, store)
    assert store.get("u1").quote
