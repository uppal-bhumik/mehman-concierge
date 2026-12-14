"""Filters and ranks mock flights for a TripRequest.

mock_flights.json is a DAILY SCHEDULE (like a real airline timetable): each entry
flies every day. The search turns schedule entries into dated Flight objects for
the requested date, pairs outbound + return flights, then filters and ranks.

This module knows nothing about WhatsApp or the LLM: TripRequest in, TripOption out.
"""

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from itertools import product
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from app.models import Flight, TripOption, TripRequest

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
    source: Literal["online_agent", "offline_agent"]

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
            source=self.source,
        )


@lru_cache  # read the file once
def load_schedule() -> list[ScheduledFlight]:
    raw = SCHEDULE_FILE.read_text(encoding="utf-8")
    return TypeAdapter(list[ScheduledFlight]).validate_json(raw)


def flights_on(origin: str, destination: str, day: date) -> list[Flight]:
    """All flights on a route on a given day."""
    return [
        s.on(day)
        for s in load_schedule()
        if s.origin == origin and s.destination == destination
    ]


def served_routes() -> list[tuple[str, str]]:
    """Every (origin, destination) pair in the schedule, e.g. ('DEL', 'DXB')."""
    return sorted({(s.origin, s.destination) for s in load_schedule()})


def search_flights(trip: TripRequest, limit: int = 3) -> list[TripOption]:
    """Best options for a complete trip, best first.

    If some options fit the budget, only those are returned. If none do, the
    closest ones are returned with within_budget=False, so the bot can still help.
    Returns [] if the route isn't served.
    """
    if not trip.is_complete():
        raise ValueError(f"Trip is missing: {trip.missing_fields()}")

    outbounds = flights_on(trip.origin, trip.destination, trip.depart_date)

    if trip.trip_type == "round_trip":
        returns = flights_on(trip.destination, trip.origin, trip.return_date)
        options = [
            TripOption(outbound=out, inbound=back, travellers=trip.travellers)
            for out, back in product(outbounds, returns)
            if back.depart_time >= out.arrive_time + MIN_GAP_AT_DESTINATION
        ]
    else:
        options = [TripOption(outbound=out, travellers=trip.travellers) for out in outbounds]

    options.sort(key=score)

    if trip.budget_inr is not None:
        affordable = [o for o in options if o.total_price_inr <= trip.budget_inr]
        if affordable:
            options = affordable
        else:
            for o in options:
                o.within_budget = False

    return options[:limit]


def score(option: TripOption) -> int:
    """Lower is better: total price plus a penalty for every stop, per traveller."""
    stops = option.outbound.stops + (option.inbound.stops if option.inbound else 0)
    return option.total_price_inr + stops * STOP_PENALTY_INR * option.travellers
