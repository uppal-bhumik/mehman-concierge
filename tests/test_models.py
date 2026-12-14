"""Tests for the data contract in app/models.py. Run: python -m pytest tests/test_models.py -v"""

import pytest
from pydantic import ValidationError

from app.models import Flight, Trip


def test_complete_round_trip():
    trip = Trip(
        origin=" delhi ",  # untidy on purpose: should become "Delhi"
        destination="Dubai",
        trip_type="round_trip",
        depart_date="2027-01-20",  # strings are parsed into real dates
        return_date="2027-01-27",
        travellers=2,
        budget_inr=40000,
    )
    assert trip.origin == "Delhi"
    assert trip.depart_date.day == 20
    assert trip.is_complete()


def test_partial_message_lists_what_is_missing():
    # "Delhi se Dubai jaana hai" -> we only know the cities
    trip = Trip(origin="Delhi", destination="Dubai")
    assert trip.missing_fields() == ["depart_date", "travellers", "return_date"]


@pytest.mark.parametrize("needs, missing", [
    (["stay"], ["depart_date", "travellers", "return_date"]),  # no origin for a hotel
    (["flights"], ["origin", "depart_date", "travellers", "trip_type"]),  # may be one-way
    (["itinerary"], ["depart_date", "return_date"]),  # ideas don't depend on head count
])
def test_we_only_ask_for_what_is_needed(needs, missing):
    assert Trip(needs=needs, destination="Goa").missing_fields() == missing


def test_nights_stand_in_for_a_return_date():
    trip = Trip(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=2)
    assert trip.is_complete()
    assert trip.end_date().day == 23


def test_empty_needs_means_whole_trip():
    assert Trip(needs=[]).needs is None
    assert Trip(needs=[]).wants("stay")


def test_round_trip_needs_return_date():
    trip = Trip(
        origin="Delhi", destination="Dubai", trip_type="round_trip",
        depart_date="2027-01-20", travellers=2,
    )
    assert trip.missing_fields() == ["return_date"]


@pytest.mark.parametrize(
    "bad_input",
    [
        {"origin": "D"},  # too short to be a place
        {"travellers": 0},
        {"travellers": "two"},
        {"origin": "Mumbai", "destination": "Bombay"},
        {"depart_date": "2027-01-20", "return_date": "2027-01-10"},
        {"trip_type": "one_way", "depart_date": "2027-01-20", "return_date": "2027-01-27"},
    ],
)
def test_bad_input_is_rejected(bad_input):
    with pytest.raises(ValidationError):
        Trip(**bad_input)


def test_flight_from_dict():
    # This is the shape each entry in mock_flights.json will have
    flight = Flight(
        flight_id="AI-995-0120",
        airline="Air India",
        flight_number="AI 995",
        origin="DEL",
        destination="DXB",
        depart_time="2027-01-20T21:15:00",
        arrive_time="2027-01-20T23:30:00",
        duration_minutes=225,
        stops=0,
        price_inr=18500,
    )
    assert flight.price_inr == 18500
    assert flight.depart_time.hour == 21
