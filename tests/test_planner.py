"""Tests for the trip planner. All offline. Run: python -m pytest tests/test_planner.py -v"""

from datetime import date, datetime

import pytest

from app.models import Trip
from app.travel.places import find_place
from app.travel.planner import build_plan, plannable_places


def trip(**overrides) -> Trip:
    """5 people, Delhi to Goa, 3 nights; override any field per test."""
    base = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=5)
    return Trip(**{**base, **overrides})


def test_total_is_the_sum_of_the_parts():
    plan = build_plan(trip())
    rides = sum(r.option.total_price_inr for r in plan.rides)
    assert plan.total_price_inr == plan.flights.total_price_inr + plan.stay.total_price_inr + rides


def test_bigger_budget_buys_a_better_stay():
    small, big = build_plan(trip(budget_inr=90000)), build_plan(trip(budget_inr=130000))
    assert small.total_price_inr <= 90000 and big.total_price_inr <= 130000
    assert big.stay.stay.rating > small.stay.stay.rating


def test_impossible_budget_gives_the_cheapest_plan_and_the_gap():
    plan = build_plan(trip(budget_inr=60000))
    assert plan.over_budget_inr == plan.total_price_inr - 60000 > 0
    assert plan.total_price_inr <= build_plan(trip()).total_price_inr


def test_rides_use_the_airports_actually_flown():
    plan = build_plan(trip())
    pickup, drop = plan.rides
    assert pickup.option.transfer.airport == plan.flights.outbound.destination
    assert drop.option.transfer.airport == plan.flights.inbound.origin


def test_rides_are_timed_around_the_flights():
    plan = build_plan(trip())
    pickup, drop = plan.rides
    assert pickup.pickup_time == datetime(2027, 1, 20, 20, 50)  # lands 20:20 + 30 min
    assert drop.pickup_time == datetime(2027, 1, 23, 18, 15)  # flies 21:05 - 2h - 50 min drive


def test_no_flights_wanted_means_no_flights_or_rides():
    plan = build_plan(trip(needs=["stay", "itinerary"], origin=None))
    assert plan.flights is None and plan.rides == []
    assert plan.stay and plan.days
    assert plan.unavailable == []  # not wanted is different from not available


def test_missing_route_is_admitted_and_the_rest_still_planned():
    plan = build_plan(trip(origin="Mumbai", destination="Manali"))
    assert "flights" in plan.unavailable
    assert plan.stay and plan.days


def test_every_day_has_a_plan():
    days = build_plan(trip(nights=8)).days
    assert [d.day for d in days] == [date(2027, 1, d) for d in range(20, 29)]
    assert all(d.activities for d in days)


def test_after_midnight_flight_home_leaves_the_evening_before():
    # Find a Dubai plan whose flight home leaves in the small hours
    plan = build_plan(trip(destination="Dubai", nights=4))
    leave = next(r.pickup_time for r in plan.rides if r.to_airport)
    assert leave < plan.flights.inbound.depart_time
    assert plan.days[-1].day == leave.date()


def test_day_trip_has_no_stay():
    plan = build_plan(trip(destination="Jaipur", nights=0))
    assert plan.stay is None and "stay" not in plan.unavailable
    assert len(plan.days) == 1


def test_one_way_trip_has_no_flight_home():
    plan = build_plan(trip(trip_type="one_way"))
    assert plan.flights.inbound is None and len(plan.rides) == 1
    assert plan.stay.nights == 3


@pytest.mark.parametrize("place", plannable_places())
@pytest.mark.parametrize("origin", ["Delhi", "Mumbai", "Bengaluru"])
def test_every_destination_can_be_planned_from_every_city(origin, place):
    plan = build_plan(trip(origin=origin, destination=place))
    assert plan.stay and plan.days
    if plan.flights:
        assert plan.flights.outbound.destination in find_place(place).airports
        assert len(plan.rides) == 2
