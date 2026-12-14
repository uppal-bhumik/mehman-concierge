"""Tests for the data contract in app/models.py. Run: python -m pytest tests/test_models.py -v"""

import pytest
from pydantic import ValidationError

from app.models import Flight, TripRequest


def test_complete_round_trip():
    trip = TripRequest(
        origin="del",  # lowercase on purpose: should become "DEL"
        destination="DXB",
        trip_type="round_trip",
        depart_date="2027-01-20",  # strings are parsed into real dates
        return_date="2027-01-27",
        travellers=2,
        budget_inr=40000,
    )
    assert trip.origin == "DEL"
    assert trip.depart_date.day == 20
    assert trip.is_complete()


def test_partial_message_lists_what_is_missing():
    # "Delhi se Dubai jaana hai" -> we only know the cities
    trip = TripRequest(origin="DEL", destination="DXB")
    assert trip.missing_fields() == ["trip_type", "depart_date", "travellers"]


def test_round_trip_needs_return_date():
    trip = TripRequest(
        origin="DEL", destination="DXB", trip_type="round_trip",
        depart_date="2027-01-20", travellers=2,
    )
    assert trip.missing_fields() == ["return_date"]


@pytest.mark.parametrize(
    "bad_input",
    [
        {"origin": "Delhi"},  # city name, not an airport code
        {"travellers": 0},
        {"travellers": "two"},
        {"origin": "DEL", "destination": "DEL"},
        {"depart_date": "2027-01-20", "return_date": "2027-01-10"},
        {"trip_type": "one_way", "depart_date": "2027-01-20", "return_date": "2027-01-27"},
    ],
)
def test_bad_input_is_rejected(bad_input):
    with pytest.raises(ValidationError):
        TripRequest(**bad_input)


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
        source="online_agent",
    )
    assert flight.price_inr == 18500
    assert flight.depart_time.hour == 21
