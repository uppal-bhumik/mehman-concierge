"""Tests for combining old and new trip details. All offline. Run: python -m pytest tests/test_merge.py -v"""

from datetime import date

import pytest
from pydantic import ValidationError

from app.agent.merge import merge_trips
from app.models import Trip, TripUpdate

KNOWN = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20",
             return_date="2027-01-23", travellers=5)


def merge(known: dict, **changes) -> Trip:
    return merge_trips(Trip(**known), TripUpdate(**changes))


def test_silence_never_erases():
    merged = merge(KNOWN, travellers=3)
    assert merged.travellers == 3
    assert merged.destination == "Goa" and merged.return_date == date(2027, 1, 23)


def test_clear_removes_a_value():
    merged = merge({**KNOWN, "budget_inr": 40000}, clear=["budget_inr"])
    assert merged.budget_inr is None and merged.destination == "Goa"


def test_one_way_drops_the_return_date():
    assert merge(KNOWN, trip_type="one_way").return_date is None


def test_return_date_after_one_way_makes_it_a_round_trip():
    known = {k: v for k, v in KNOWN.items() if k != "return_date"} | {"trip_type": "one_way"}
    assert merge(known, return_date="2027-01-23").trip_type == "round_trip"


def test_new_length_replaces_the_old_return_date():
    assert merge(KNOWN, nights=5).end_date() == date(2027, 1, 25)


def test_new_return_date_replaces_the_old_length():
    known = dict(depart_date="2027-01-20", nights=3)
    assert merge(known, nights=3, return_date="2027-01-27").nights == 7


def test_moving_the_start_past_the_end_keeps_the_length():
    merged = merge(KNOWN, depart_date="2027-02-10")
    assert merged.end_date() == date(2027, 2, 13)  # still 3 nights


def test_taking_back_the_return_date_forgets_the_length_too():
    assert merge(KNOWN, clear=["return_date"]).end_date() is None


def test_per_person_budget_follows_the_number_of_people():
    for_five = merge(KNOWN, budget_per_person_inr=18000)
    assert for_five.budget_inr == 90000
    assert merge_trips(for_five, TripUpdate(travellers=3)).budget_inr == 54000


def test_total_budget_replaces_a_per_person_one():
    known = {**KNOWN, "budget_per_person_inr": 18000}
    merged = merge(known, budget_inr=60000)
    assert merged.budget_inr == 60000
    assert merge_trips(merged, TripUpdate(travellers=3)).budget_inr == 60000


def test_nonsense_is_refused():
    with pytest.raises(ValidationError):
        merge(KNOWN, origin="Goa")
