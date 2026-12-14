"""Checkpoint 1: facts. Plain code that decides whether something may be sent.

Both checks return a list of problems; an empty list means it passed.
- check_plan: does the plan add up, and fit together in time and place?
- check_reply: did the model write a number, or claim an action, it can't back up?
"""

import re
import unicodedata
from datetime import timedelta

from app.language import Phrases, letter_scripts
from app.models import Group, GroupPlan, Itinerary
from app.travel.airports import find_airport
from app.travel.flights import load_schedule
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
        own = {f.flight_id for f in (trip.own_outbound, trip.own_inbound) if f}
        for flight in filter(None, (plan.flights.outbound, plan.flights.inbound)):
            if flight.own_ticket:
                if flight.flight_id not in own:
                    problems.append(f"{flight.flight_number} isn't on their ticket")
            elif listed.get(flight.flight_number) != flight.price_inr:
                problems.append(f"{flight.flight_number} has a price that isn't in our data")
            total += flight.price_inr * trip.travellers
        if find_airport(plan.flights.outbound.origin).city != trip.origin:
            problems.append("the flight doesn't leave from the traveller's city")
        if find_airport(plan.flights.outbound.destination).city != trip.destination:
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


def check_group_plan(group: Group, plan: GroupPlan) -> list[str]:
    """The same checks for every piece, and nobody forgotten or overcharged."""
    problems = check_plan(plan.stay)
    for part in plan.parts:
        problems += check_plan(part.plan)
    if sum(plan.shares.values()) != plan.total_price_inr:
        problems.append("the shares don't add up to the total")
    if set(plan.shares) != set(group.members):
        problems.append("someone is missing from the cost split")
    if plan.stay.trip.travellers != group.headcount():
        problems.append("the stay is for a different number of people")
    travelling = sorted(uid for part in plan.parts for uid in part.members)
    if travelling != sorted(uid for uid in group.members if group.city_of(uid) != group.destination):
        problems.append("someone has no way to get there, or is counted twice")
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

def pattern(*parts: str) -> re.Pattern:
    """Any of these. NFC, because the same Hindi letter can be stored in two ways."""
    return re.compile(unicodedata.normalize("NFC", "|".join(parts)), re.IGNORECASE)


# A time like 18:15, or a number like 81,300 / 1.5 lakh / 18k / 81 हज़ार
TIME = re.compile(r"(?<!\d)\d{1,2}:\d{2}")
THOUSAND = ["k", "हज़ार", "हजार", "હજાર", "ਹਜ਼ਾਰ", "ਹਜਾਰ", "ஆயிரம்"]
LAKH = ["lakhs", "lakh", "लाख", "લાખ", "ਲੱਖ", "லட்சம்"]
UNITS = {unicodedata.normalize("NFC", word): size
         for size, words in ((1_000, THOUSAND), (100_000, LAKH)) for word in words}
NUMBER = re.compile(rf"(\d[\d,]*(?:\.\d+)?)\s*((?:{'|'.join(UNITS)})(?![a-z]))?", re.IGNORECASE)

# False claims in the model's own words. A safety net for each language, not real understanding:
# a wrong match costs one retry, but a missed one could mislead someone.

# The model can't book: only the traveller's yes does. So this is false unless a booking exists.
BOOKING_CLAIM = pattern(
    r"\b(booked|confirmed|reserved|book (kar|ho) (di|ga)\w*)\b",
    r"(बुक|कन्फर्म|कंफर्म)\s*(कर दि|कर दी|हो ग|हो चु|झाल|केल)",
    r"(બુક|કન્ફર્મ)\s*(કરી દીધ|થઈ ગ)",
    r"(ਬੁੱਕ|ਕਨਫਰਮ)\s*(ਕਰ ਦਿੱਤ|ਹੋ ਗ)",
    r"(புக்|முன்பதிவு|உறுதி)\s*(செய்யப்பட்ட|செய்துவிட்ட|செய்துள்ள|ஆகிவிட்ட|ஆயிடுச்சு)",
)

# "I've updated it"
CHANGE_CLAIM = pattern(
    r"\b(updated|changed|added|switched|(update|change|add|badal) (kar )?(di|diya|diye|liya|gaya))\b",
    r"(अपडेट|बदल|जोड़|चेंज|ऐड)\s*(कर\s*)?(दिय|दी|दिए|लिय|गय)",
    r"(अपडेट|बदल|बदली|जोड)\s*(केल|दिल|झाल)",
    r"(અપડેટ|બદલી|ઉમેરી|ચેન્જ)\s*(કરી\s*)?(દીધ|લીધ|ગય)",
    r"(ਅੱਪਡੇਟ|ਅਪਡੇਟ|ਬਦਲ|ਜੋੜ)\s*(ਕਰ\s*)?(ਦਿੱਤ|ਲਿਆ|ਗਿਆ)",
    r"(மாற்றப்பட்ட|மாற்றிவிட்ட|மாற்றியுள்ள|புதுப்பிக்கப்பட்ட|புதுப்பித்த|அப்டேட் செய்|சேர்த்துவிட்ட)",
)


MAX_MESSAGE = 400  # longer means it is rewriting the plan card, which we already send


def check_reply(
    message: str, facts: str, changed: bool = True, booked: bool = False,
    language: Phrases | None = None,
) -> list[str]:
    """Every number the model wrote must appear in `facts`: the chat, the trip or a tool result.

    Numbers below 10 are skipped ("2 options"). It can't catch an invented hotel
    NAME, which is why names belong in the card, not in the model's message.

    `changed` says whether our data really changed while handling this message, and `booked`
    whether the traveller has really approved a booking. `language` is the one they chose.
    """
    message, facts = unicodedata.normalize("NFC", message), unicodedata.normalize("NFC", facts)
    problems = []
    if language and not in_script(message, language.script):
        problems.append(f"write it in {language.for_model}")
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


def in_script(message: str, script: str) -> bool:
    """Is it written in the right letters? Hotel and airline names may stay in English ones.

    It can't tell Hindi from Marathi, or Hinglish from English: they share their letters.
    """
    letters = letter_scripts(message)
    enough = 0.7 if script == "LATIN" else 0.3
    return not letters or letters.count(script) / len(letters) >= enough


def find_times(text: str) -> set[str]:
    """As '09:05', even if it was written '9:05' or '९:०५'."""
    pairs = (t.split(":") for t in TIME.findall(text))
    return {f"{int(hours):02d}:{int(minutes):02d}" for hours, minutes in pairs}


def find_numbers(text: str) -> set[float]:
    """Numbers as plain values, so '₹81,300', '81300' and '81.3k' all match."""
    found = set()
    for digits, unit in NUMBER.findall(TIME.sub(" ", text)):
        value = float(digits.replace(",", ""))
        found.add(round(value * UNITS.get(unit.lower(), 1), 2))
    return found
