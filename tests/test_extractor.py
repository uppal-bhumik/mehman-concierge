"""Tests for the trip extractor.

Two kinds:
- Offline: a fake LLM replaces the real one, so the merge and retry logic is
  tested instantly, without internet or quota.
- Live: real calls to the LLM with real Hinglish messages, to check the prompt.
  Skipped automatically if no API key is configured.

Run all:      python -m pytest tests/test_extractor.py -v
Offline only: python -m pytest tests/test_extractor.py -v -k "not live"
"""

from datetime import date

import pytest

from app.agent import extractor
from app.agent.extractor import ExtractionError, extract_trip, merge_trips
from app.models import Trip, TripUpdate

TODAY = date(2026, 12, 7)  # fixed, so "20 Jan" always means 2027-01-20


# ---------- offline tests (fake LLM) ----------


def fake_llm(*replies):
    """Return a stand-in for _ask_llm that gives these replies in order."""
    remaining = list(replies)

    def _fake(messages):
        return remaining.pop(0)

    return _fake


def test_merge_keeps_known_values():
    known = Trip(origin="Delhi", destination="Dubai", travellers=2)
    update = TripUpdate(depart_date="2027-01-20")  # LLM only mentioned the date
    merged = merge_trips(known, update)
    assert merged.origin == "Delhi" and merged.travellers == 2
    assert merged.depart_date == date(2027, 1, 20)


def test_merge_switch_to_one_way_drops_return_date():
    known = Trip(trip_type="round_trip", depart_date="2027-01-20", return_date="2027-01-27")
    merged = merge_trips(known, TripUpdate(trip_type="one_way"))
    assert merged.trip_type == "one_way" and merged.return_date is None


def test_clear_removes_a_value():
    known = Trip(origin="Delhi", destination="Goa", budget_inr=40000)
    merged = merge_trips(known, TripUpdate(origin="Delhi", destination="Goa", clear=["budget_inr"]))
    assert merged.budget_inr is None
    assert merged.destination == "Goa"


def test_clear_is_respected_when_old_and_new_dates_clash():
    # New departure is after the old return, so merge falls back to the LLM's full answer
    known = Trip(depart_date="2027-01-20", return_date="2027-01-25", budget_inr=40000)
    update = TripUpdate(depart_date="2027-02-01", budget_inr=40000, clear=["budget_inr"])
    merged = merge_trips(known, update)
    assert merged.depart_date == date(2027, 2, 1)
    assert merged.return_date is None and merged.budget_inr is None


def test_new_length_replaces_the_old_return_date():
    known = Trip(depart_date="2027-01-20", return_date="2027-01-23")
    merged = merge_trips(known, TripUpdate(nights=5))  # "5 nights karo"
    assert merged.end_date() == date(2027, 1, 25)


def test_new_return_date_replaces_the_old_length():
    known = Trip(depart_date="2027-01-20", nights=3)
    merged = merge_trips(known, TripUpdate(nights=3, return_date="2027-01-27"))
    assert merged.nights == 7


def test_taking_back_the_return_date_forgets_the_length_too():
    known = Trip(depart_date="2027-01-20", return_date="2027-01-23")
    assert merge_trips(known, TripUpdate(clear=["return_date"])).end_date() is None


def test_bad_json_is_retried(monkeypatch):
    # First reply has a word for a number (invalid), second reply fixes it.
    monkeypatch.setattr(
        extractor, "_ask_llm",
        fake_llm('{"travellers": "two"}', '{"travellers": 2}'),
    )
    assert extract_trip("2 log", today=TODAY).travellers == 2


def test_code_fence_is_stripped(monkeypatch):
    monkeypatch.setattr(extractor, "_ask_llm", fake_llm('```json\n{"destination": "Dubai"}\n```'))
    assert extract_trip("Dubai", today=TODAY).destination == "Dubai"


def test_gives_up_after_max_attempts(monkeypatch):
    monkeypatch.setattr(extractor, "_ask_llm", fake_llm("not json", "still not json"))
    with pytest.raises(ExtractionError):
        extract_trip("???", today=TODAY)


# ---------- live tests (real LLM) ----------


def _has_api_key() -> bool:
    try:
        extractor.get_settings()
        return True
    except Exception:
        return False


live = pytest.mark.skipif(not _has_api_key(), reason="no LLM API key in .env")


@live
@pytest.mark.parametrize(
    "message, expected",
    [
        (
            "Delhi se Dubai 20 Jan, 2 log, 40k budget",
            dict(origin="Delhi", destination="Dubai", trip_type=None,
                 depart_date=date(2027, 1, 20), travellers=2, budget_inr=40000),
        ),
        (
            "Mumbai to Bangkok one way 5 Feb, just me",
            dict(origin="Mumbai", destination="Bangkok", trip_type="one_way",
                 depart_date=date(2027, 2, 5), travellers=1),
        ),
        (
            "Bangalore se Singapore 10 March jaana hai, 15 March wapas, 3 log, 25k per person",
            dict(origin="Bengaluru", destination="Singapore", trip_type="round_trip",
                 depart_date=date(2027, 3, 10), return_date=date(2027, 3, 15),
                 travellers=3, budget_inr=75000),
        ),
        (
            "Dubai jaana hai",
            dict(origin=None, destination="Dubai", depart_date=None, travellers=None),
        ),
    ],
)
def test_live_first_message(message, expected):
    trip = extract_trip(message, today=TODAY)
    for field, value in expected.items():
        assert getattr(trip, field) == value, f"{field}: got {getattr(trip, field)!r}"


@live
def test_live_short_reply_fills_the_gap():
    known = Trip(origin="Delhi", destination="Dubai", trip_type="round_trip",
                        depart_date="2027-01-20", travellers=2)
    trip = extract_trip("27 Jan", known=known, today=TODAY)
    assert trip.return_date == date(2027, 1, 27)
    assert trip.is_complete()


@live
def test_live_correction_changes_one_field():
    known = Trip(origin="Delhi", destination="Dubai", trip_type="one_way",
                        depart_date="2027-01-20", travellers=2, budget_inr=40000)
    trip = extract_trip("actually 3 log honge", known=known, today=TODAY)
    assert trip.travellers == 3
    assert trip.origin == "Delhi" and trip.depart_date == date(2027, 1, 20)


@live
def test_live_taking_back_the_budget():
    known = Trip(origin="Delhi", destination="Goa", trip_type="one_way",
                 depart_date="2027-01-20", travellers=2, budget_inr=40000)
    trip = extract_trip("budget hata do", known=known, today=TODAY)
    assert trip.budget_inr is None
    assert trip.destination == "Goa" and trip.travellers == 2


@live
def test_live_changing_the_budget_is_not_clearing_it():
    known = Trip(origin="Delhi", destination="Goa", trip_type="one_way",
                 depart_date="2027-01-20", travellers=2, budget_inr=40000)
    assert extract_trip("40k nahi, 60k karo", known=known, today=TODAY).budget_inr == 60000


@live
def test_live_devanagari_becomes_the_same_place():
    trip = extract_trip("मुंबई से गोवा जाना है, 3 लोग", today=TODAY)
    assert (trip.origin, trip.destination, trip.travellers) == ("Mumbai", "Goa", 3)


@live
@pytest.mark.parametrize("message, needs", [
    ("Goa mein hotel chahiye 12 se 15 Jan, 2 log", {"stay"}),
    ("sirf flight chahiye Delhi se Goa 12 Jan", {"flights"}),
    ("Manali jaa rahe hain apni gaadi se, 12-15 Jan, 4 log", {"stay", "itinerary"}),
    ("Goa trip plan karo 12-15 Jan, 4 log, Delhi se", None),  # None = everything
])
def test_live_understands_what_is_needed(message, needs):
    trip = extract_trip(message, today=TODAY)
    assert (set(trip.needs) if trip.needs else None) == needs


@live
def test_live_nights_become_dates():
    trip = extract_trip("Delhi se Goa 20 Jan, 3 raat, 5 log, 18k per person", today=TODAY)
    assert trip.end_date() == date(2027, 1, 23)
    assert trip.budget_inr == 90000
