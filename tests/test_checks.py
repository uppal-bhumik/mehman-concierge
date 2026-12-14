"""Tests for the facts checkpoint. All offline. Run: python -m pytest tests/test_checks.py -v

Each plan test breaks a good plan in one way and expects the check to notice.
"""

from datetime import timedelta

import pytest

from app.agent.checks import check_plan, check_reply
from app.models import Trip
from app.travel.planner import build_plan

FACTS = '{"total_inr": 81300, "per_person_inr": 16260, "rides": ["pickup at 20 Jan 20:50"]}'


@pytest.fixture
def plan():
    return build_plan(Trip(origin="Delhi", destination="Goa", depart_date="2027-01-20",
                           nights=3, travellers=5)).model_copy(deep=True)


def test_good_plan_passes(plan):
    assert check_plan(plan) == []


def test_changed_price_is_caught(plan):
    plan.flights.outbound.price_inr -= 1000
    assert "isn't in our data" in check_plan(plan)[0]


def test_pickup_before_landing_is_caught(plan):
    plan.flights.outbound.arrive_time += timedelta(hours=2)  # delayed, but nobody moved the cab
    assert "the pickup is before the flight lands" in check_plan(plan)


def test_late_drop_off_is_caught(plan):
    plan.rides[1].pickup_time += timedelta(hours=2)
    assert "the drop-off reaches the airport too late for the flight" in check_plan(plan)


def test_wrong_airport_is_caught(plan):
    plan.rides[0].option.transfer.airport = "GOI"
    assert "the pickup is at the wrong airport" in check_plan(plan)


def test_too_few_seats_and_beds_are_caught(plan):
    plan.trip.travellers = 9
    problems = check_plan(plan)
    assert "not everyone has a bed" in problems and "not everyone has a seat in the cab" in problems


@pytest.mark.parametrize("message", [
    "Total ₹81,300, that's 16260 each.",
    "It comes to 81.3k for everyone.",
    "Your cab comes at 20:50.",
    "I found 3 options for you!",  # small counts are fine
    "आपका प्लान तैयार है।",
])
def test_true_replies_pass(message):
    assert check_reply(message, FACTS) == []


@pytest.mark.parametrize("message", [
    "Total ₹79,000.",
    "Sirf 15k each!",
    "Your cab comes at 21:00.",
    "Your hotel is booked!",
    "Hotel book kar diya hai.",
])
def test_false_replies_are_caught(message):
    assert check_reply(message, FACTS) != []


@pytest.mark.parametrize("message", [
    "Maine aapka flight timing update kar diya hai!",
    "I've updated your return flight.",
    "Naya stay add kar diya hai",
])
def test_claiming_a_change_that_never_happened_is_caught(message):
    assert check_reply(message, FACTS, changed=False) != []
    assert check_reply(message, FACTS, changed=True) == []
