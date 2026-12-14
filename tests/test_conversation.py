"""Tests for the conversation logic and replies.

All offline: a fake extractor returns preset trips, so these test the bot's
DECISIONS (ask, search, reset, recover) without calling the LLM.
Run: python -m pytest tests/test_conversation.py -v
"""

import pytest

from app.agent import conversation
from app.agent.conversation import handle_message
from app.agent.extractor import ExtractionError
from app.agent.replies import WELCOME, inr
from app.models import TripRequest
from app.store import ConversationStore

COMPLETE = dict(origin="DEL", destination="DXB", trip_type="one_way",
                depart_date="2027-01-20", travellers=2)


@pytest.fixture
def store():
    return ConversationStore()


def fake_extractor(monkeypatch, *results):
    """Make extract_trip return these in order (a TripRequest, or an exception to raise)."""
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
    fake_extractor(monkeypatch, TripRequest())
    assert handle_message("u1", "hi", store) == WELCOME


def test_missing_details_are_asked_together(monkeypatch, store):
    fake_extractor(monkeypatch, TripRequest(origin="DEL", destination="DXB"))
    reply = handle_message("u1", "Delhi se Dubai", store)
    assert "Delhi → Dubai" in reply
    assert "One-way or return?" in reply
    assert "Which date do you want to leave?" in reply
    assert "How many people are travelling?" in reply


def test_second_message_builds_on_the_first(monkeypatch, store):
    partial = TripRequest(origin="DEL", destination="DXB")
    seen = fake_extractor(monkeypatch, partial, TripRequest(**COMPLETE))
    handle_message("u1", "Delhi se Dubai", store)
    handle_message("u1", "20 Jan, one way, 2 log", store)
    assert seen[1] == partial  # the extractor was given what we knew


def test_complete_trip_shows_flights(monkeypatch, store):
    fake_extractor(monkeypatch, TripRequest(**COMPLETE))
    reply = handle_message("u1", "...", store)
    assert "Top 3 options" in reply
    assert "SpiceJet SG 11" in reply
    assert "₹23,600" in reply  # 11,800 x 2 travellers


def test_over_budget_says_so(monkeypatch, store):
    fake_extractor(monkeypatch, TripRequest(**COMPLETE, budget_inr=5000))
    assert "Nothing fits your ₹5,000 budget" in handle_message("u1", "...", store)


def test_unserved_route_suggests_destinations_from_origin(monkeypatch, store):
    fake_extractor(monkeypatch, TripRequest(**{**COMPLETE, "destination": "JFK"}))
    reply = handle_message("u1", "...", store)
    assert "don't have flights from Delhi to JFK" in reply
    assert "From Delhi I can search: Bangkok, Dubai, London" in reply


def test_cheapest_is_labelled_when_not_first(monkeypatch, store):
    # Air Arabia (1 stop) is cheapest but ranks 2nd because of the stop penalty
    fake_extractor(monkeypatch, TripRequest(**COMPLETE))
    reply = handle_message("u1", "...", store)
    assert "*2. ₹19,800* total for 2 · 💰 cheapest" in reply


def test_extraction_error_keeps_state(monkeypatch, store):
    partial = TripRequest(origin="DEL", destination="DXB")
    fake_extractor(monkeypatch, partial, ExtractionError("LLM down"))
    handle_message("u1", "Delhi se Dubai", store)
    reply = handle_message("u1", "???", store)
    assert "Sorry" in reply
    assert store.get("u1") == partial  # nothing lost


def test_new_trip_resets(monkeypatch, store):
    fake_extractor(monkeypatch, TripRequest(origin="DEL"))
    handle_message("u1", "Delhi se", store)
    assert handle_message("u1", "new trip", store) == WELCOME
    assert store.get("u1") == TripRequest()


def test_users_do_not_share_state(monkeypatch, store):
    fake_extractor(monkeypatch, TripRequest(origin="DEL"), TripRequest(origin="BOM"))
    handle_message("alice", "Delhi se", store)
    handle_message("bob", "Mumbai se", store)
    assert store.get("alice").origin == "DEL"
    assert store.get("bob").origin == "BOM"


@pytest.mark.parametrize("amount, text", [
    (999, "₹999"), (23600, "₹23,600"), (150000, "₹1,50,000"), (12500000, "₹1,25,00,000"),
])
def test_indian_number_format(amount, text):
    assert inr(amount) == text
