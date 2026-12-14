"""Turns what was read from a ticket into real flights, and puts them in the trip.

All code, no model. A ticket is the one thing everything else is built on, so anything
missing or impossible stops here and we ask, instead of planning around a guess.
"""

import re
from datetime import date, datetime, time, timedelta

from app.models import Flight, Trip
from app.travel.airports import Airport, find_airport, load_airports, minutes_in_air
from app.uploads.reader import ReadFlight, Reading

# The code on the ticket decides the airline, so a misread logo can't
AIRLINES = {"6E": "IndiGo", "AI": "Air India", "IX": "Air India Express", "SG": "SpiceJet",
            "QP": "Akasa Air", "S5": "Star Air", "9I": "Alliance Air", "EK": "Emirates",
            "FZ": "flydubai", "EY": "Etihad", "G9": "Air Arabia", "QR": "Qatar Airways",
            "SQ": "Singapore Airlines", "TR": "Scoot", "TG": "Thai Airways", "BA": "British Airways",
            "VS": "Virgin Atlantic", "MH": "Malaysia Airlines", "AK": "AirAsia", "UL": "SriLankan",
            "GA": "Garuda Indonesia"}

SHORTEST, LONGEST = 20, 20 * 60  # minutes in the air. Outside this, a time was misread
MAX_LAYOVER = timedelta(hours=12)


class TicketProblem(Exception):
    """We can't plan from this ticket. `key` is the text to show, in app/phrases/."""

    def __init__(self, key: str, fields: list[str] = [], place: str | None = None) -> None:
        super().__init__(key)
        self.key, self.fields, self.place = key, fields, place


def read_flights(reading: Reading, today: date) -> list[Flight]:
    """Every flight on the ticket, complete and checked. Connections are joined into one."""
    if not reading.flights:
        raise TicketProblem("ticket_unclear", ["airports", "depart_date", "depart_time"])
    flights = sorted((to_flight(f, today) for f in reading.flights), key=lambda f: f.depart_time)
    if all(f.depart_time.date() < today for f in flights):
        raise TicketProblem("ticket_past")
    return join_connections(flights)


def to_flight(read: ReadFlight, today: date) -> Flight:
    origin = which_airport(read.from_code, read.from_city)
    destination = which_airport(read.to_code, read.to_city)
    day, leaves, lands = to_date(read.depart_date, today), to_time(read.depart_time), to_time(read.arrive_time)

    missing = []
    if origin is None or destination is None or origin == destination:
        missing.append("airports")
    missing += [name for name, value in (("depart_date", day), ("depart_time", leaves),
                                         ("arrive_time", lands)) if value is None]
    if missing:
        raise TicketProblem("ticket_unclear", missing)

    depart = datetime.combine(day, leaves)
    arrive = landing(origin, depart, destination, lands, to_date(read.arrive_date, day))
    if arrive is None:  # no landing day gives a believable flight
        raise TicketProblem("ticket_unclear", ["depart_time", "arrive_time"])

    airline, number = airline_and_number(read)
    return Flight(
        flight_id=f"own-{origin.code}-{day:%Y%m%d}", airline=airline, flight_number=number,
        origin=origin.code, destination=destination.code, depart_time=depart, arrive_time=arrive,
        duration_minutes=minutes_in_air(origin.code, depart, destination.code, arrive),
        stops=0, price_inr=0, own_ticket=True,
    )


def landing(origin: Airport, depart: datetime, destination: Airport, lands: time,
            printed: date | None) -> datetime | None:
    """The moment it lands. Most tickets print only the time, so the day is worked out: the
    first one that makes the flight a believable length."""
    days = [printed] if printed else []
    days += [depart.date() + timedelta(days=n) for n in (0, 1, 2)]
    for day in days:
        arrive = datetime.combine(day, lands)
        if SHORTEST <= minutes_in_air(origin.code, depart, destination.code, arrive) <= LONGEST:
            return arrive
    return None


def which_airport(code: str | None, city: str | None) -> Airport | None:
    """By code, or by city if it has one airport. Goa has two, far apart: then we must ask."""
    airport = find_airport(code)
    if airport:
        return airport
    if code and re.fullmatch(r"[A-Za-z]{3}", code):
        raise TicketProblem("ticket_airport", place=f"{city or ''} {code.upper()}".strip())
    if city is None:
        return None
    here = [a for a in load_airports().values() if a.city.casefold() == city.casefold()]
    return here[0] if len(here) == 1 else None


def airline_and_number(read: ReadFlight) -> tuple[str, str]:
    match = re.fullmatch(r"([A-Z\d]{2})(\d{1,4})", re.sub(r"[\s\-]", "", read.flight_number or "").upper())
    if not match:
        return read.airline or "", ""  # nice to have: the plan works without it
    return AIRLINES.get(match[1], read.airline or ""), f"{match[1]} {match[2]}"


def to_date(text: str | None, today: date) -> date | None:
    """'2027-01-20', or '01-20' for a boarding pass without a year: the next time that comes."""
    try:
        if text and re.fullmatch(r"\d{2}-\d{2}", text):
            this_year = date.fromisoformat(f"{today.year}-{text}")
            return this_year if this_year >= today else this_year.replace(year=today.year + 1)
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def to_time(text: str | None) -> time | None:
    try:
        return time.fromisoformat(text) if text else None
    except ValueError:
        return None


def join_connections(flights: list[Flight]) -> list[Flight]:
    """Delhi -> Singapore -> Bali is one journey with a stop. Delhi -> Goa -> Delhi is two."""
    journeys = [flights[0]]
    for nxt in flights[1:]:
        last = journeys[-1]
        wait = nxt.depart_time - last.arrive_time
        if (nxt.origin == last.destination and city(nxt.destination) != city(last.origin)
                and timedelta(0) < wait <= MAX_LAYOVER):
            journeys[-1] = last.model_copy(update={
                "airline": last.airline if last.airline == nxt.airline else f"{last.airline} + {nxt.airline}",
                "flight_number": " + ".join(filter(None, (last.flight_number, nxt.flight_number))),
                "destination": nxt.destination, "arrive_time": nxt.arrive_time, "stops": last.stops + 1,
                "duration_minutes": minutes_in_air(last.origin, last.depart_time,
                                                   nxt.destination, nxt.arrive_time),
            })
        else:
            journeys.append(nxt)
    return journeys


def city(code: str) -> str:
    return find_airport(code).city


def add_to_trip(trip: Trip, journeys: list[Flight], reading: Reading, home: str | None) -> Trip:
    """The trip, rebuilt around the ticket. What they told us stays if it still fits."""
    going, coming = split(trip, journeys, home)
    place = city(going.destination) if going else city(coming.origin)

    known = trip.model_dump()
    known["needs"] = None  # a ticket is a reason to plan the rest, not only what they asked before
    if trip.destination != place:
        known |= {"own_outbound": None, "own_inbound": None, "return_date": None}
        if trip.destination:
            known["nights"] = None  # that length was for another place
    if going:
        day = going.depart_time.date()
        known |= {"own_outbound": going, "origin": city(going.origin), "destination": place,
                  "depart_date": day}
        if known["return_date"] and known["return_date"] <= day:
            known |= {"return_date": None, "nights": None, "own_inbound": None}
    if coming:
        day = coming.depart_time.date()
        known |= {"own_inbound": coming, "destination": place, "return_date": day,
                  "trip_type": "round_trip", "origin": known["origin"] or city(coming.destination)}
        if known["depart_date"] and known["depart_date"] > day:
            known |= {"depart_date": None, "own_outbound": None}
    people = reading.passengers
    if known["travellers"] is None and people and people <= 9 and not reading.boarding_pass:
        known["travellers"] = people  # a boarding pass is always for one, so it proves nothing
    return Trip.model_validate(known)


def split(trip: Trip, journeys: list[Flight], home: str | None) -> tuple[Flight | None, Flight | None]:
    """Which flight goes there, and which comes back."""
    if len(journeys) == 1:
        only = journeys[0]
        comes_back = (city(only.origin) == trip.destination if trip.destination
                      else home is not None and city(only.destination).casefold() == home.casefold())
        return (None, only) if comes_back else (only, None)
    if len(journeys) == 2 and city(journeys[0].destination) == city(journeys[1].origin):
        return journeys[0], journeys[1]
    raise TicketProblem("ticket_many_cities")
