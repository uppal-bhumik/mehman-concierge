"""Tests for the conversation logic and replies.

All offline: a fake extractor returns preset trips, so these test the bot's
DECISIONS (ask, search, reset, recover) without calling the LLM.
Run: python -m pytest tests/test_conversation.py -v
"""

import pytest

from app.agent import conversation
from app.agent.conversation import handle_message
from app.agent.extractor import ExtractionError, LLMUnavailable
from app.agent.replies import BUSY, WELCOME, inr
from app.models import Trip
from app.store import ConversationStore

FLIGHTS_ONLY = dict(needs=["flights"], origin="Delhi", destination="Dubai", trip_type="one_way",
                    depart_date="2027-01-20", travellers=2)
WHOLE_TRIP = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=5)


@pytest.fixture
def store():
    return ConversationStore()


def fake_extractor(monkeypatch, *results):
    """Make extract_trip return these in order (a Trip, or an exception to raise)."""
    remaining = list(results)
    seen_known = []

    def _fake(text, known, today=None):
        seen_known.append(known)
        result = remaining.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(conversation, "extract_trip", _fake)
    return seen_known


def test_greeting_gets_welcome(monkeypatch, store):
    fake_extractor(monkeypatch, Trip())
    assert handle_message("u1", "hi", store) == WELCOME


def test_whole_trip_gets_one_plan(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(**WHOLE_TRIP))
    reply = handle_message("u1", "...", store)
    for part in ("Your Goa plan", "₹81,300 total", "₹16,260 each", "*Flights*", "*Stay*",
                 "*Airport rides*", "*Day by day*"):
        assert part in reply


def test_over_budget_plan_says_by_how_much(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(**WHOLE_TRIP, budget_inr=60000))
    assert "₹11,400 over your budget" in handle_message("u1", "...", store)


def test_hotel_request_never_asks_about_flights(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(needs=["stay"], destination="Goa"))
    reply = handle_message("u1", "Goa mein hotel chahiye", store)
    assert "starting from" not in reply and "One-way" not in reply
    assert "How many people" in reply


def test_hotel_request_gets_a_choice_of_stays(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(needs=["stay"], destination="Goa", travellers=2,
                                     depart_date="2027-01-20", return_date="2027-01-23"))
    reply = handle_message("u1", "...", store)
    assert "Top 3 stays" in reply and "✈️" not in reply


def test_unknown_place_is_refused_before_asking_questions(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(destination="Leh"))
    reply = handle_message("u1", "Leh jaana hai", store)
    assert "I don't cover Leh yet" in reply and "Goa" in reply
    assert "How many" not in reply


def test_route_with_nothing_to_offer_is_honest(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(**{**WHOLE_TRIP, "origin": "Mumbai", "destination": "London"}))
    assert "I don't cover Mumbai → London yet" in handle_message("u1", "...", store)


def test_missing_details_are_asked_together(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(origin="Delhi", destination="Dubai"))
    reply = handle_message("u1", "Delhi se Dubai", store)
    assert "Delhi → Dubai" in reply
    assert "Which date does it start?" in reply
    assert "for how many nights?" in reply
    assert "How many people are travelling?" in reply


def test_second_message_builds_on_the_first(monkeypatch, store):
    partial = Trip(origin="Delhi", destination="Dubai")
    seen = fake_extractor(monkeypatch, partial, Trip(**FLIGHTS_ONLY))
    handle_message("u1", "Delhi se Dubai", store)
    handle_message("u1", "20 Jan, one way, 2 log", store)
    assert seen[1] == partial  # the extractor was given what we knew


def test_complete_trip_shows_flights(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(**FLIGHTS_ONLY))
    reply = handle_message("u1", "...", store)
    assert "Top 3 options" in reply
    assert "SpiceJet SG 11" in reply
    assert "₹23,600" in reply  # 11,800 x 2 travellers


def test_over_budget_says_so(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(**FLIGHTS_ONLY, budget_inr=5000))
    assert "Nothing fits your ₹5,000 budget" in handle_message("u1", "...", store)


def test_unserved_route_suggests_destinations_from_origin(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(**{**FLIGHTS_ONLY, "destination": "Jaipur", "origin": "Goa"}))
    reply = handle_message("u1", "...", store)
    assert "don't have flights from Goa to Jaipur" in reply
    assert "From Goa I can search: Bengaluru, Delhi, Mumbai" in reply


def test_cheapest_is_labelled_when_not_first(monkeypatch, store):
    # Air Arabia (1 stop) is cheapest but ranks 2nd because of the stop penalty
    fake_extractor(monkeypatch, Trip(**FLIGHTS_ONLY))
    reply = handle_message("u1", "...", store)
    assert "*2. ₹19,800* total for 2 · 💰 cheapest" in reply


def test_extraction_error_keeps_state(monkeypatch, store):
    partial = Trip(origin="Delhi", destination="Dubai")
    fake_extractor(monkeypatch, partial, ExtractionError("LLM down"))
    handle_message("u1", "Delhi se Dubai", store)
    reply = handle_message("u1", "???", store)
    assert "Sorry" in reply
    assert store.get("u1") == partial  # nothing lost


def test_llm_outage_is_not_blamed_on_the_user(monkeypatch, store):
    partial = Trip(origin="Delhi", destination="Goa")
    fake_extractor(monkeypatch, partial, LLMUnavailable("429"))
    handle_message("u1", "Delhi se Goa", store)
    assert handle_message("u1", "3 nights", store) == BUSY
    assert store.get("u1") == partial


def test_new_trip_resets(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(origin="Delhi"))
    handle_message("u1", "Delhi se", store)
    assert handle_message("u1", "new trip", store) == WELCOME
    assert store.get("u1") == Trip()


def test_users_do_not_share_state(monkeypatch, store):
    fake_extractor(monkeypatch, Trip(origin="Delhi"), Trip(origin="Mumbai"))
    handle_message("alice", "Delhi se", store)
    handle_message("bob", "Mumbai se", store)
    assert store.get("alice").origin == "Delhi"
    assert store.get("bob").origin == "Mumbai"


@pytest.mark.parametrize("amount, text", [
    (999, "₹999"), (23600, "₹23,600"), (150000, "₹1,50,000"), (12500000, "₹1,25,00,000"),
])
def test_indian_number_format(amount, text):
    assert inr(amount) == text
