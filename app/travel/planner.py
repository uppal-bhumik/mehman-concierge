"""Turns a complete Trip into one bookable plan: flights + stay + rides + days.

Other searches answer "which flights?". This answers "what should we do?", so it
compares whole plans, not parts: a cheap flight is no use if no hotel fits after it.

No LLM here. Prices, times and sums are code, so they can be tested.
"""

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import median_low

from app.models import (
    FlightChange, FlightOption, Itinerary, ItineraryDay, Ride, StayOption, Trip,
)
from app.travel.airports import find_airport
from app.travel.changes import with_changes
from app.travel.flights import rank_flights
from app.travel.places import find_place
from app.travel.stays import load_stays, stay_options
from app.travel.transfers import search_transfers

COMMON_WORDS = set("beach fort temple palace lake falls market bazaar city old new north south east west the of "
                   "at in near to and or drive dinner sunset".split()) | {"goa", "jaipur", "manali", "dubai", "bali"}
ACTIVITIES_FILE = Path(__file__).parent / "mock_activities.json"

# Time at the airport. International takes longer: immigration and customs.
AFTER_LANDING = {"domestic": timedelta(minutes=30), "international": timedelta(minutes=60)}
BEFORE_FLIGHT = {"domestic": timedelta(hours=2), "international": timedelta(hours=3)}


# Words the planner adds itself. Each has a translation in app/phrases/.
ARRIVE, HEAD_HOME, FREE_DAY = "Arrive", "Head home", "Free day"
CHECK_IN, CHECK_IN_AT_NIGHT = "Check in", "Check in and sleep in"
DINNER, RELAX = "Dinner and rest", "Relax or revisit a favourite"
CHECK_OUT, BREAKFAST, LAST_SHOPPING = "Check out", "Breakfast and check out", "Last shopping and lunch"
PLANNER_WORDS = [ARRIVE, HEAD_HOME, FREE_DAY, CHECK_IN, CHECK_IN_AT_NIGHT, DINNER, RELAX, CHECK_OUT,
                 BREAKFAST, LAST_SHOPPING]


def plannable_places() -> list[str]:
    """Places where we can plan a whole trip, not just a flight."""
    return sorted({s.place for s in load_stays()})


def build_plan(
    trip: Trip,
    stay_id: str | None = None,
    flight_changes: dict[str, FlightChange] | None = None,
) -> Itinerary:
    """The best single plan for a complete trip.

    `stay_id` fixes the stay they picked. `flight_changes` are delays they told us about:
    rides and days are then worked out from the new times.
    """
    if not trip.is_complete():
        raise ValueError(f"Trip is missing: {trip.missing_fields()}")

    flights = rank_flights(trip) if trip.wants("flights") or trip.own_outbound else []
    flights = [with_changes(option, flight_changes or {}) for option in flights]

    # Every combination of flight and stay. `or [None]` keeps going without that part.
    plans = [
        assemble(trip, flight, stay)
        for flight in flights or [None]
        for stay in stays_for(trip, flight, stay_id) or [None]
    ]
    plan = choose(plans)
    plan.days = plan_days(plan) if trip.wants("itinerary") else []
    plan.unavailable = find_gaps(plan)
    return plan


def choose(plans: list[Itinerary]) -> Itinerary:
    """Pick one plan. They arrive best flight first."""
    if plans[0].trip.budget_inr is None:
        # No budget told: best flight with a mid-priced stay, neither hostel nor palace
        same_flight = [p for p in plans if p.flights is plans[0].flights]
        middle = median_low(p.total_price_inr for p in same_flight)
        return next(p for p in same_flight if p.total_price_inr == middle)

    fitting = [p for p in plans if p.over_budget_inr == 0]
    if not fitting:
        return min(plans, key=lambda p: p.total_price_inr)  # the closest we can get

    # Keep the best flight that leaves room for a stay, then upgrade the stay
    same_flight = [p for p in fitting if p.flights is fitting[0].flights]
    return max(same_flight, key=lambda p: (p.stay.stay.rating if p.stay else 0, -p.total_price_inr))


# ---------- putting one plan together ----------


def assemble(trip: Trip, flights: FlightOption | None, stay: StayOption | None) -> Itinerary:
    rides = rides_for(trip, flights) if trip.wants("transfers") else []
    return Itinerary(trip=trip, flights=flights, stay=stay, rides=rides)


def arrival_day(trip: Trip, flights: FlightOption | None) -> date:
    """An overnight flight lands the day after it leaves, so the hotel starts later."""
    return flights.outbound.arrive_time.date() if flights else trip.depart_date


def stays_for(
    trip: Trip, flights: FlightOption | None, stay_id: str | None = None
) -> list[StayOption]:
    if not trip.wants("stay"):
        return []
    first_night = arrival_day(trip, flights)
    if flights and flights.outbound.scheduled_arrive_time:
        # Landing after midnight because of a delay: the first night is still paid for
        first_night = flights.outbound.scheduled_arrive_time.date()
    nights = (trip.end_date() - first_night).days
    options = stay_options(trip.destination, trip.travellers, nights) if nights > 0 else []
    return [o for o in options if stay_id in (None, o.stay.stay_id)]


def rides_for(trip: Trip, flights: FlightOption | None) -> list[Ride]:
    """Cheapest pickup after landing, and drop-off in time for the flight home."""
    if flights is None:
        if trip.wants("flights"):
            return []  # wanted flights but found none: no airport to meet them at
        place = find_place(trip.destination)
        options = search_transfers(place.airports[0], place.name, trip.travellers) if place else []
        return [Ride(option=options[0], to_airport=False)] if options else []

    kind = flight_kind(flights)
    rides = []
    landing = search_transfers(flights.outbound.destination, trip.destination, trip.travellers)
    if landing:
        pickup = flights.outbound.arrive_time + AFTER_LANDING[kind]
        rides.append(Ride(option=landing[0], to_airport=False, pickup_time=pickup))

    if flights.inbound:
        leaving = search_transfers(flights.inbound.origin, trip.destination, trip.travellers)
        if leaving:
            drive = timedelta(minutes=leaving[0].transfer.duration_minutes)
            # Work backwards: flight time, minus check-in time, minus the drive
            pickup = flights.inbound.depart_time - BEFORE_FLIGHT[kind] - drive
            rides.append(Ride(option=leaving[0], to_airport=True, pickup_time=pickup))
    return rides


def flight_kind(flights: FlightOption) -> str:
    start, end = find_airport(flights.outbound.origin), find_airport(flights.outbound.destination)
    return "domestic" if start.country == end.country else "international"


def find_gaps(plan: Itinerary) -> list[str]:
    """Parts they wanted that we couldn't fill, so the bot can admit it."""
    trip = plan.trip
    has_night = trip.end_date() is not None and trip.end_date() > arrival_day(trip, plan.flights)
    gaps = []
    wants_return = trip.trip_type != "one_way" and trip.end_date() is not None
    if trip.wants("flights") and (not plan.flights or (wants_return and not plan.flights.inbound)):
        gaps.append("flights")
    if trip.wants("stay") and not plan.stay and has_night:  # a day trip needs no hotel
        gaps.append("stay")
    if trip.wants("transfers") and not plan.rides:
        gaps.append("transfers")
    if trip.wants("itinerary") and not plan.days:
        gaps.append("itinerary")
    return gaps


# ---------- day by day ----------


@lru_cache  # read the file once
def load_activities() -> dict:
    return json.loads(ACTIVITIES_FILE.read_text(encoding="utf-8"))


def plan_days(plan: Itinerary) -> list[ItineraryDay]:
    """One entry per day, from arrival to leaving for home. [] if we don't know the place."""
    ideas = load_activities().get(plan.trip.destination)
    if not ideas:
        return []

    first = arrival_day(plan.trip, plan.flights)
    leave = next((r.pickup_time for r in plan.rides if r.to_airport), None)
    # A 00:45 flight home means leaving for the airport the evening before
    last = leave.date() if leave else plan.trip.end_date()
    # The place they sent us a photo of comes first: it's why they are going
    themes = iter(sorted(ideas["days"], key=lambda d: not any(
        is_photo_place(plan.trip, a) for a in d["activities"])))

    days = []
    day = first
    while day <= last:
        if day == first:
            days.append(arrival_plan(day, plan, ideas["evening"]))
            if day == last and leave:  # there and back in a day
                days[0].leave_at = leave
        elif day == last:
            days.append(departure_plan(day, leave))
        else:
            theme = next(themes, {"title": FREE_DAY, "activities": [RELAX]})
            days.append(ItineraryDay(day=day, **theme))
        day += timedelta(days=1)
    return days


def is_photo_place(trip: Trip, activity: str) -> bool:
    """'Baga Beach' is meant by 'Baga or Candolim beach', but not by every other beach."""
    words = set((trip.photo_place or "").casefold().split()) - COMMON_WORDS
    return bool(words & set(activity.casefold().split()))


def arrival_plan(day: date, plan: Itinerary, evening: str) -> ItineraryDay:
    landed = plan.flights.outbound.arrive_time.time() if plan.flights else None
    late = landed is not None and landed >= time(18, 0)
    before_dawn = landed is not None and landed < time(5, 0)
    activities = [CHECK_IN_AT_NIGHT if before_dawn else CHECK_IN] if plan.stay else []
    activities.append(DINNER if late else evening)
    return ItineraryDay(day=day, title=ARRIVE, activities=activities)


def departure_plan(day: date, leave: datetime | None) -> ItineraryDay:
    if leave is None:
        activities = [BREAKFAST]
    elif leave.time() >= time(14, 0):
        activities = [CHECK_OUT, LAST_SHOPPING]
    else:
        activities = [CHECK_OUT]
    return ItineraryDay(day=day, title=HEAD_HOME, activities=activities, leave_at=leave)
