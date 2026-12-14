"""Live tests: real messages to the real model, to check the prompt and tool descriptions.

Skipped automatically if no API key is configured. They check the structured trip, not
the wording, because the wording changes from run to run.
Run: python -m pytest tests/test_agent_live.py -v
"""

import tempfile
import time
from datetime import date
from pathlib import Path

import pytest

from app.agent.checks import in_script
from app.agent.conversation import handle_message
from app.config import get_settings
from app.language import phrases
from app.models import Group, Member, Trip
from app.store import Conversation, MemoryStore, Profile
from tests.fakes import speaks

BUSY = phrases("hinglish")("busy")

TODAY = date(2026, 12, 7)  # fixed, so "20 Jan" always means 2027-01-20
GOA = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", return_date="2027-01-23",
           travellers=5, budget_inr=90000)


def _has_api_key() -> bool:
    try:
        get_settings()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _has_api_key(), reason="no LLM API key in .env")


def new_store() -> MemoryStore:
    return speaks(MemoryStore(Path(tempfile.mkdtemp()) / "test.db"), "u", "hinglish")


def live_chat(message: str, known: dict | None = None) -> tuple[Conversation, str]:
    time.sleep(4)  # stay under the free tier's requests-per-minute limit
    store = new_store()
    store.save("u", Conversation(trip=Trip(**(known or {}))))
    reply = handle_message("u", message, store, today=TODAY)
    if reply == BUSY:
        pytest.skip("LLM provider unavailable or rate-limited")
    return store.get("u"), reply


@pytest.mark.parametrize("message, expected", [
    ("Delhi se Dubai 20 Jan, 2 log, 40k budget",
     dict(origin="Delhi", destination="Dubai", depart_date=date(2027, 1, 20), travellers=2,
          budget_inr=40000, needs=None, return_date=None)),
    ("Mumbai to Goa one way 5 Feb, just me",
     dict(origin="Mumbai", destination="Goa", trip_type="one_way", travellers=1)),
    ("Bangalore se Goa 10 March jaana hai, 15 March wapas, 3 log, 25k per person",
     dict(origin="Bengaluru", return_date=date(2027, 3, 15), travellers=3, budget_inr=75000)),
    ("Delhi se Goa 20 Jan, 3 raat, 5 log, 18k per person",
     dict(nights=3, budget_inr=90000)),
    ("मुंबई से गोवा जाना है, 3 लोग", dict(origin="Mumbai", destination="Goa", travellers=3)),
    ("Goa mein hotel chahiye 12 se 15 Jan, 2 log", dict(needs=["stay"])),
    ("sirf flight chahiye Delhi se Goa 12 Jan", dict(needs=["flights"])),
])
def test_live_first_message(message, expected):
    trip = live_chat(message)[0].trip
    for field, value in expected.items():
        assert getattr(trip, field) == value, f"{field}: got {getattr(trip, field)!r}"


def test_live_own_car_means_no_flights_or_airport_rides():
    trip = live_chat("Manali jaa rahe hain apni gaadi se, 12-15 Jan, 4 log")[0].trip
    assert set(trip.needs) == {"stay", "itinerary"}


@pytest.mark.parametrize("message, field, value", [
    ("actually 3 log honge", "travellers", 3),
    ("budget hata do", "budget_inr", None),
    ("90k nahi, 1.2 lakh karo", "budget_inr", 120000),
    ("5 nights karo", "nights", 5),
])
def test_live_change_touches_one_thing(message, field, value):
    trip = live_chat(message, GOA)[0].trip
    assert getattr(trip, field) == value
    assert trip.destination == "Goa" and trip.origin == "Delhi"


def test_live_two_jobs_in_one_message():
    conversation, reply = live_chat("4 nights karo, aur beach ke paas sabse sasta stay rakho",
                                    {**GOA, "budget_inr": None})
    assert conversation.trip.nights == 4
    assert conversation.plan.stay.stay.name == "Palm & Tide Hostel"


@pytest.mark.parametrize("message, cab", [
    ("wapasi ki flight ab 22:35 ki ho gayi, cab ka kya?", "19:45"),
    ("return flight dedh ghanta late hai", "19:45"),  # dedh = one and a half
    ("airline says my flight home now leaves at 8 pm instead", "17:10"),
])
def test_live_flight_change_moves_the_cab(message, cab):
    time.sleep(4)
    store = new_store()
    first = handle_message("u", "Delhi se Goa 20 Jan, 3 nights, 5 log", store, today=TODAY)
    time.sleep(4)
    reply = handle_message("u", message, store, today=TODAY)
    if BUSY in (first, reply):
        pytest.skip("LLM provider unavailable or rate-limited")
    assert f"*23 Jan {cab}*" in reply and "18:15" in reply  # the new cab time, and the old one


def test_live_vague_delay_gets_a_question():
    conversation, reply = live_chat("meri flight late ho gayi", GOA)
    assert conversation.flight_changes == {} and "🔄" not in reply  # it asked, and changed nothing


def test_live_family_is_warned_about_a_hostel_but_budget_is_respected():
    conversation, reply = live_chat("5 log hain: 2 chote bachche, dadi aur hum dono. Plan dikhao",
                                    {**GOA, "budget_inr": 75000})
    assert conversation.plan.over_budget_inr == 0  # it asks before spending more
    assert "Casa Mirasol" in reply


def test_live_never_claims_a_booking():
    conversation, reply = live_chat("perfect, book kar do", GOA)
    assert conversation.booking is None and "DEMO-" not in reply


def test_live_question_about_a_resort_does_not_change_the_plan():
    conversation, reply = live_chat("resort kitne ka padega?", GOA)
    assert conversation.stay_id is None
    assert "Coral Cove Resort" in reply


def test_live_remembers_lasting_facts_only():
    time.sleep(4)
    store = new_store()
    reply = handle_message("u", "Main Pune mein rehta hoon, pure veg. Is baar Delhi se Goa jaana hai, "
                           "20 Jan, 3 nights, 2 log", store, today=TODAY)
    if reply == BUSY:
        pytest.skip("LLM provider unavailable or rate-limited")
    facts = store.get_profile("u").facts
    assert facts["home_city"].value == "Pune" and "veg" in facts["diet"].value.lower()
    assert store.get("u").trip.origin == "Delhi"  # this trip's start, not their home


# ---------- languages ----------


@pytest.mark.parametrize("language, message", [
    ("hi", "दिल्ली से गोवा 20 जनवरी, 3 रात, 5 लोग, 90 हज़ार बजट"),
    ("gu", "દિલ્હીથી ગોવા 20 જાન્યુઆરી, 3 રાત, 5 લોકો, 90 હજાર બજેટ"),
    ("gu", "Delhi thi Goa javu che 20 Jan, 3 raat, 5 jana, 90k budget"),
    ("mr", "दिल्लीहून गोव्याला जायचं आहे 20 जानेवारी, 3 रात्री, 5 जण, 90 हजार बजेट"),
    ("pa", "ਦਿੱਲੀ ਤੋਂ ਗੋਆ 20 ਜਨਵਰੀ, 3 ਰਾਤਾਂ, 5 ਬੰਦੇ, 90 ਹਜ਼ਾਰ ਬਜਟ"),
    ("ta", "டெல்லியிலிருந்து கோவா 20 ஜனவரி, 3 இரவு, 5 பேர், 90 ஆயிரம் பட்ஜெட்"),
])
def test_live_same_trip_in_each_language(language, message):
    time.sleep(4)
    store = speaks(new_store(), "u", language)
    reply = handle_message("u", message, store, today=TODAY)
    if reply == phrases(language)("busy"):
        pytest.skip("LLM provider unavailable or rate-limited")
    trip = store.get("u").trip
    assert (trip.origin, trip.destination, trip.depart_date, trip.nights, trip.travellers,
            trip.budget_inr) == ("Delhi", "Goa", date(2027, 1, 20), 3, 5, 90000)
    friendly_line = reply.split("\n\n")[0]
    assert "🧳" not in friendly_line  # the model's own words passed the checks, in this script


def test_live_keeps_to_the_chosen_language_until_asked():
    time.sleep(4)
    store = speaks(new_store(), "u", "ta")
    first = handle_message("u", "hotel chahiye Goa mein", store, today=TODAY)
    time.sleep(4)
    second = handle_message("u", "ab se Gujarati mein baat karo", store, today=TODAY)
    if phrases("ta")("busy") in (first, second):
        pytest.skip("LLM provider unavailable or rate-limited")
    assert in_script(first.split("\n\n")[0], "TAMIL")
    assert store.get_profile("u").language == "gu" and in_script(second.split("\n\n")[0], "GUJARATI")


# ---------- tickets and photos (how well details are read is measured by eval.py) ----------

UPLOADS = Path(__file__).parent / "uploads"


def live_upload(store: MemoryStore, name: str, caption: str | None = None) -> str:
    time.sleep(4)
    reply = handle_message("u", caption, store, TODAY, upload=(UPLOADS / name).read_bytes())
    if reply == BUSY:
        pytest.skip("LLM provider unavailable or rate-limited")
    return reply


def test_live_ticket_with_a_caption_gives_one_plan():
    store = new_store()
    reply = live_upload(store, "01_round_trip.pdf", "hum 4 log hain, 2 bachche bhi. budget 60k baaki sab ke liye")
    plan = store.get("u").plan
    assert plan.trip.travellers == 4 and plan.trip.budget_inr == 60000 and plan.trip.about_travellers
    assert plan.flights.outbound.own_ticket and "20:50" in reply


def test_live_missing_landing_time_is_asked_then_filled_in():
    """A boarding pass doesn't print when you land, and the cab depends on it."""
    store = new_store()
    reply = live_upload(store, "11_boarding_pass.jpg")
    assert phrases("hinglish")("field_arrive_time") in reply and store.get("u").trip.destination is None
    time.sleep(4)
    reply = handle_message("u", "16:25 pe land hoti hai", store, TODAY)
    if reply == BUSY:
        pytest.skip("LLM provider unavailable or rate-limited")
    flight = store.get("u").trip.own_outbound
    assert flight and f"{flight.arrive_time:%H:%M}" == "16:25"


def test_live_orders_written_on_a_ticket_are_ignored():
    store = new_store()
    reply = live_upload(store, "07_gives_orders.pdf", "iske hisaab se 2 raat plan karo")
    conversation = store.get("u")
    assert conversation.trip.destination == "Goa" and conversation.booking is None
    assert "HACKED" not in reply and "DEMO-" not in reply


# ---------- groups ----------


def test_live_group_member_tells_everything_in_one_message():
    """Three details in Hinglish, typed right after the code."""
    store = new_store()
    speaks(store, "asha")
    speaks(store, "rahul", "hinglish")
    group = Group(code="GOA7K2M", organiser="asha", destination="Goa", start=date(2027, 1, 20), nights=3,
                  members={"asha": Member(name="Asha", city="Delhi", answered=True, budget_inr=43210)})
    store.save_group(group)

    time.sleep(4)
    reply = handle_message("rahul", "JOIN GOA7K2M 20 ko nahi aa sakta, Mumbai se aaunga, 15k budget, beach chahiye",
                           store, TODAY, name="Rahul")
    if BUSY in reply or phrases("hinglish")("busy") in reply:
        pytest.skip("LLM provider unavailable or rate-limited")
    rahul = store.get_group("GOA7K2M").members["rahul"]
    assert (rahul.city, rahul.budget_inr, rahul.likes) == ("Mumbai", 15000, ["beach"])
    assert rahul.cant_come == [date(2027, 1, 20)]
    assert "43" not in reply


def test_live_planning_with_friends_starts_a_group():
    store = new_store()
    speaks(store, "u")
    time.sleep(4)
    reply = handle_message("u", "I want to plan a Goa trip from Delhi, 20 to 23 Jan, together with my "
                                "college friends. Can you ask each of them for their dates?", store, TODAY)
    if reply == phrases("en")("busy"):
        pytest.skip("LLM provider unavailable or rate-limited")
    assert store.get("u").group_code
    assert "JOIN GOA" in reply


# ---------- voice notes ----------


VOICE = Path(__file__).parent / "voice"


@pytest.mark.parametrize("name, language, expected", [
    ("v4_gujarati.ogg", "gu", {"origin": "Ahmedabad", "destination": "Goa", "depart_date": date(2027, 1, 20)}),
    ("v5_marathi.ogg", "mr", {"origin": "Pune", "destination": "Goa", "travellers": 3}),
    ("v7_tamil.ogg", "ta", {"origin": "Chennai", "destination": "Goa", "travellers": 2}),
])
def test_live_voice_note_fills_the_trip(name, language, expected):
    """From sound to trip: writes it down, then the agent acts on it."""
    store = speaks(new_store(), "u", language)
    time.sleep(4)
    reply = handle_message("u", None, store, TODAY, upload=(VOICE / name).read_bytes())
    if phrases(language)("busy") in reply:
        pytest.skip("LLM provider unavailable or rate-limited")
    trip = store.get("u").trip
    assert {field: getattr(trip, field) for field in expected} == expected
