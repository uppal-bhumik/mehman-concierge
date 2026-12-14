"""Checkpoint 1: facts. Plain code that decides whether something may be sent.

Both checks return a list of problems; an empty list means it passed.
- check_plan: does the plan add up, and fit together in time and place?
- check_reply: did the model write a number, or claim an action, it can't back up?
"""

import re
from datetime import timedelta

from app.models import Itinerary
from app.travel.flights import load_schedule
from app.travel.places import find_place
from app.travel.stays import load_stays


def check_plan(plan: Itinerary) -> list[str]:
    """Recheck a finished plan against the trip and the source data.

    The planner should already get this right. This is a second pair of eyes for when
    plans start being changed later: a stay swapped, a flight delayed.
    """
    trip, problems = plan.trip, []

    total = 0
    if plan.flights:
        listed = {f.flight_number: f.price_inr for f in load_schedule()}
        for flight in filter(None, (plan.flights.outbound, plan.flights.inbound)):
            if listed.get(flight.flight_number) != flight.price_inr:
                problems.append(f"{flight.flight_number} has a price that isn't in our data")
            total += flight.price_inr * trip.travellers
        if plan.flights.outbound.origin not in find_place(trip.origin).airports:
            problems.append("the flight doesn't leave from the traveller's city")
        if plan.flights.outbound.destination not in find_place(trip.destination).airports:
            problems.append("the flight doesn't go to the destination")
        home = plan.flights.inbound
        if home and home.depart_time <= plan.flights.outbound.arrive_time:
            problems.append("the flight home leaves before they arrive")

    if plan.stay:
        stay = plan.stay.stay
        listed_stay = next((s for s in load_stays() if s.stay_id == stay.stay_id), None)
        if listed_stay is None or listed_stay.price_per_night_inr != stay.price_per_night_inr:
            problems.append(f"{stay.name} has a price that isn't in our data")
        if stay.place != trip.destination:
            problems.append(f"{stay.name} is not in {trip.destination}")
        if plan.stay.rooms * stay.guests_per_room < trip.travellers:
            problems.append("not everyone has a bed")
        total += stay.price_per_night_inr * plan.stay.rooms * plan.stay.nights

    for ride in plan.rides:
        problems += check_ride(plan, ride)
        total += ride.option.transfer.price_inr * ride.option.vehicles

    if total != plan.total_price_inr:
        problems.append(f"the total says {plan.total_price_inr} but the parts add up to {total}")
    return problems


def check_ride(plan: Itinerary, ride) -> list[str]:
    """Is the cab at the right airport, at a time that works, with enough seats?"""
    transfer, problems = ride.option.transfer, []
    if ride.option.vehicles * transfer.seats < plan.trip.travellers:
        problems.append("not everyone has a seat in the cab")
    if not (plan.flights and ride.pickup_time):
        return problems

    if ride.to_airport:
        flight = plan.flights.inbound
        arrives = ride.pickup_time + timedelta(minutes=transfer.duration_minutes)
        if transfer.airport != flight.origin:
            problems.append("the drop-off goes to the wrong airport")
        if arrives > flight.depart_time - timedelta(hours=1):
            problems.append("the drop-off reaches the airport too late for the flight")
    else:
        flight = plan.flights.outbound
        if transfer.airport != flight.destination:
            problems.append("the pickup is at the wrong airport")
        if ride.pickup_time < flight.arrive_time:
            problems.append("the pickup is before the flight lands")
    return problems


# ---------- the model's own words ----------

# A time like 18:15, or a number like 81,300 / 1.5 lakh / 18k
TIME = re.compile(r"\b\d{1,2}:\d{2}")
NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b|lakhs?\b|हज़ार|हजार|लाख)?", re.IGNORECASE)
MULTIPLIER = {"k": 1_000, "हज़ार": 1_000, "हजार": 1_000, "lakh": 100_000, "lakhs": 100_000, "लाख": 100_000}

# The model can't book: only the traveller's yes does. So this is false unless a booking exists.
BOOKING_CLAIM = re.compile(r"\b(booked|confirmed|reserved|book (kar|ho) (di|ga)\w*)\b", re.IGNORECASE)


# "I've updated it", in English and Hinglish. A safety net, not a full language check.
CHANGE_CLAIM = re.compile(
    r"\b(updated|changed|added|switched|(update|change|add|badal) (kar )?(di|diya|diye|liya|gaya))\b",
    re.IGNORECASE,
)


MAX_MESSAGE = 400  # longer means it is rewriting the plan card, which we already send


def check_reply(
    message: str, facts: str, changed: bool = True, booked: bool = False
) -> list[str]:
    """Every number the model wrote must appear in `facts`: the chat, the trip or a tool result.

    Numbers below 10 are skipped ("2 options"). It can't catch an invented hotel
    NAME, which is why names belong in the card, not in the model's message.

    `changed` says whether our data really changed while handling this message, and `booked`
    whether the traveller has really approved a booking.
    """
    problems = []
    known_times, known_numbers = find_times(facts), find_numbers(facts)
    for t in sorted(find_times(message) - known_times):
        problems.append(f"the time {t} didn't come from any tool")
    for n in sorted(find_numbers(message) - known_numbers):
        if n >= 10:
            problems.append(f"the number {n:g} didn't come from any tool")
    if not booked and BOOKING_CLAIM.search(message):
        problems.append("nothing has been booked, so don't say it has")
    if not changed and CHANGE_CLAIM.search(message):
        problems.append("no tool changed anything, so don't say you did. If no tool can do what "
                        "they asked, say you can't do that yet")
    if len(message) > MAX_MESSAGE:
        problems.append("too long: one or two sentences, the system adds the details")
    return problems


def find_times(text: str) -> set[str]:
    return {t.zfill(5) for t in TIME.findall(text)}  # "9:05" and "09:05" are the same


def find_numbers(text: str) -> set[float]:
    """Numbers as plain values, so '₹81,300', '81300' and '81.3k' all match."""
    found = set()
    for digits, unit in NUMBER.findall(TIME.sub(" ", text)):
        value = float(digits.replace(",", ""))
        found.add(round(value * MULTIPLIER.get(unit.lower(), 1), 2))
    return found
