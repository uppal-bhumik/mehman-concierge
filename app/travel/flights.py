"""Filters and ranks mock flights for a Trip.

mock_flights.json is a DAILY SCHEDULE (like a real airline timetable): each entry
flies every day. The search turns schedule entries into dated Flight objects for
the requested date, pairs outbound + return flights, then filters and ranks.

This module knows nothing about WhatsApp or the LLM: Trip in, FlightOption out.
"""

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from itertools import product
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

from app.models import Flight, FlightOption, Trip
from app.travel.places import find_place

SCHEDULE_FILE = Path(__file__).parent / "mock_flights.json"

# Ranking: a stop "costs" this much per traveller, so a direct flight beats
# a slightly cheaper one-stop flight.
STOP_PENALTY_INR = 2500

# Same-day round trips: the return must leave at least this long after landing.
MIN_GAP_AT_DESTINATION = timedelta(hours=3)


class ScheduledFlight(BaseModel):
    """One entry in mock_flights.json: a flight that runs every day."""

    airline: str
    flight_number: str
    origin: str
    destination: str
    depart: time  # local time at origin
    arrive: time  # local time at destination
    arrive_day_offset: int  # 1 = lands the next day
    duration_minutes: int
    stops: int
    price_inr: int

    def on(self, day: date) -> Flight:
        """This scheduled flight as a real Flight on a given date."""
        arrive_day = day + timedelta(days=self.arrive_day_offset)
        return Flight(
            flight_id=f"{self.flight_number.replace(' ', '')}-{day:%Y%m%d}",
            airline=self.airline,
            flight_number=self.flight_number,
            origin=self.origin,
            destination=self.destination,
            depart_time=datetime.combine(day, self.depart),
            arrive_time=datetime.combine(arrive_day, self.arrive),
            duration_minutes=self.duration_minutes,
            stops=self.stops,
            price_inr=self.price_inr,
        )


@lru_cache  # read the file once
def load_schedule() -> list[ScheduledFlight]:
    raw = SCHEDULE_FILE.read_text(encoding="utf-8")
    return TypeAdapter(list[ScheduledFlight]).validate_json(raw)


def flights_on(origin: str, destination: str, day: date) -> list[Flight]:
    """All flights between two places on a given day, using any of their airports."""
    start, end = find_place(origin), find_place(destination)
    if not (start and end):
        return []  # a place we don't know yet
    return [
        s.on(day)
        for s in load_schedule()
        if s.origin in start.airports and s.destination in end.airports
    ]


def served_routes() -> list[tuple[str, str]]:
    """Every (origin, destination) pair of places we fly, e.g. ('Delhi', 'Dubai')."""
    return sorted(
        {(find_place(s.origin).name, find_place(s.destination).name) for s in load_schedule()}
    )


def rank_flights(trip: Trip) -> list[FlightOption]:
    """Every way to fly this trip, best first, ignoring the budget.

    Returns [] if the route isn't served.
    """
    if not trip.is_complete():
        raise ValueError(f"Trip is missing: {trip.missing_fields()}")

    # A flight they already have a ticket for is the only choice in that direction
    def choices(own: Flight | None, origin: str, destination: str, day: date) -> list[Flight]:
        if own:
            return [own]
        return flights_on(origin, destination, day) if trip.wants("flights") else []

    outbounds = choices(trip.own_outbound, trip.origin, trip.destination, trip.depart_date)
    one_way = [FlightOption(outbound=out, travellers=trip.travellers) for out in outbounds]

    if trip.trip_type != "one_way" and trip.end_date():
        returns = choices(trip.own_inbound, trip.destination, trip.origin, trip.end_date())
        options = [
            FlightOption(outbound=out, inbound=back, travellers=trip.travellers)
            for out, back in product(outbounds, returns)
            if (out.own_ticket and back.own_ticket)
            or back.depart_time >= out.arrive_time + MIN_GAP_AT_DESTINATION
        ]
        if not options and trip.own_outbound:
            options = one_way  # we found no way home, but their ticket is still true
    else:
        options = one_way

    return sorted(options, key=score)


def search_flights(trip: Trip, limit: int = 3) -> list[FlightOption]:
    """Flights only: the top few, with the whole budget available for them.

    If some options fit the budget, only those are returned. If none do, the
    closest ones are returned with within_budget=False, so the bot can still help.
    """
    options = rank_flights(trip)

    if trip.budget_inr is not None:
        affordable = [o for o in options if o.total_price_inr <= trip.budget_inr]
        if affordable:
            options = affordable
        else:
            for o in options:
                o.within_budget = False

    return options[:limit]


def score(option: FlightOption) -> int:
    """Lower is better: total price plus a penalty for every stop, per traveller."""
    stops = option.outbound.stops + (option.inbound.stops if option.inbound else 0)
    return option.total_price_inr + stops * STOP_PENALTY_INR * option.travellers
