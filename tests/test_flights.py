"""Tests for the flight search. All offline. Run: python -m pytest tests/test_flights.py -v"""

from datetime import date

import pytest

from app.travel.flights import load_schedule, score, search_flights
from app.models import TripRequest


def trip(**overrides) -> TripRequest:
    """A complete one-way DEL->DXB trip; override any field per test."""
    base = dict(origin="DEL", destination="DXB", trip_type="one_way",
                depart_date="2027-01-20", travellers=1)
    return TripRequest(**{**base, **overrides})


def test_schedule_file_is_valid():
    # Catches typos in mock_flights.json (bad times, missing prices, ...)
    schedule = load_schedule()
    assert len(schedule) >= 30
    assert all(f.origin != f.destination for f in schedule)


def test_one_way_returns_top_3_on_route_and_date():
    options = search_flights(trip())
    assert len(options) == 3
    for o in options:
        assert (o.outbound.origin, o.outbound.destination) == ("DEL", "DXB")
        assert o.outbound.depart_time.date() == date(2027, 1, 20)
        assert o.inbound is None


def test_results_are_ranked_best_first():
    options = search_flights(trip(), limit=10)
    scores = [score(o) for o in options]
    assert scores == sorted(scores)


def test_direct_flight_beats_slightly_cheaper_one_stop():
    # G9 464 is cheapest (9,900) but has a stop; SG 11 (11,800) is direct.
    best = search_flights(trip())[0]
    assert best.outbound.flight_number == "SG 11"


def test_round_trip_pairs_outbound_and_return():
    options = search_flights(trip(trip_type="round_trip", return_date="2027-01-27", travellers=2))
    assert options
    for o in options:
        assert o.inbound.origin == "DXB" and o.inbound.destination == "DEL"
        assert o.inbound.depart_time.date() == date(2027, 1, 27)
        assert o.total_price_inr == (o.outbound.price_inr + o.inbound.price_inr) * 2


def test_same_day_return_leaves_after_landing():
    options = search_flights(
        trip(trip_type="round_trip", return_date="2027-01-20"), limit=50
    )
    for o in options:
        assert o.inbound.depart_time > o.outbound.arrive_time


def test_overnight_flight_lands_next_day():
    # EK 510 leaves Dubai 22:20 and lands in Delhi 03:20 the next morning.
    back = trip(origin="DXB", destination="DEL")
    ek = next(o for o in search_flights(back, limit=10) if o.outbound.flight_number == "EK 510")
    assert ek.outbound.arrive_time.date() == date(2027, 1, 21)


def test_budget_filters_options():
    options = search_flights(trip(travellers=2, budget_inr=26000), limit=10)
    assert options
    assert all(o.total_price_inr <= 26000 and o.within_budget for o in options)


def test_over_budget_still_returns_closest_options():
    options = search_flights(trip(travellers=2, budget_inr=5000))
    assert len(options) == 3
    assert not any(o.within_budget for o in options)


def test_unknown_route_returns_empty_list():
    assert search_flights(trip(destination="JFK")) == []


def test_incomplete_trip_is_refused():
    with pytest.raises(ValueError):
        search_flights(TripRequest(origin="DEL", destination="DXB"))
