"""Pydantic shapes shared by every part of the app.

These models are the *contract* between the pieces:
- the model's trip changes must be a valid TripUpdate
- the searches must return valid flights, stays and transfers
If any part breaks the contract, Pydantic raises a clear error at the boundary.

Two kinds of shape below:
- Flight, Stay, Transfer: one thing on sale, with its own unit price
- FlightOption, StayOption, TransferOption: that thing priced for THIS trip
"""

from datetime import date, datetime, timedelta
from math import ceil
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, Field, StringConstraints, computed_field, field_validator,
    model_validator,
)

from app.travel.airports import find_airport
from app.travel.places import standard_name

# A 3-letter airport code like "DEL" or "DXB".
# " del " is cleaned up to "DEL"; "Delhi" is rejected.
IataCode = Annotated[
    # The pattern is checked before to_upper runs, so it must accept lowercase too.
    str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")
]

# A city or region like "Goa". Known places get one standard spelling ("Bombay" -> "Mumbai").
PlaceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=60),
    AfterValidator(standard_name),
]


# ---------- one flight ----------


class Flight(BaseModel):
    """One one-way flight, per person, in INR: on sale, or from a ticket they already have."""

    flight_id: str
    airline: str
    flight_number: str
    origin: IataCode
    destination: IataCode
    depart_time: datetime  # local time at origin
    arrive_time: datetime  # local time at destination
    duration_minutes: int = Field(gt=0)  # stored, because local times cross time zones
    stops: int = Field(ge=0)
    price_inr: int = Field(ge=0)
    own_ticket: bool = False  # already bought by the traveller, so it costs nothing more
    # Filled only after a delay or other change: what the times were before
    scheduled_depart_time: datetime | None = None
    scheduled_arrive_time: datetime | None = None

    @model_validator(mode="after")
    def check_price(self) -> "Flight":
        if (self.price_inr == 0) != self.own_ticket:
            raise ValueError("only the traveller's own ticket is free")
        return self


# ---------- the trip ----------

# The parts of a trip we can arrange.
Need = Literal["flights", "stay", "transfers", "itinerary"]


class Trip(BaseModel):
    """What the traveller wants. Built up over one or more chat messages.

    Every field is optional on purpose: the first message is often incomplete
    ("Goa jaana hai"), and the bot asks follow-up questions for the gaps.
    """

    needs: list[Need] | None = None  # None = the whole trip; ["stay"] = just a hotel
    origin: PlaceName | None = None
    destination: PlaceName | None = None
    trip_type: Literal["one_way", "round_trip"] | None = None
    depart_date: date | None = None
    return_date: date | None = None
    nights: int | None = Field(default=None, ge=0, le=60)  # "3 nights", if no return date given
    travellers: int | None = Field(default=None, ge=1, le=9)
    budget_inr: int | None = Field(
        default=None, gt=0, description="Total budget for all travellers, in INR."
    )
    budget_per_person_inr: int | None = Field(default=None, gt=0)  # "18k each"
    # Who is going, in a few words: "2 kids and a 70-year-old, pure veg". Free text on purpose:
    # only the reviewer reads it. No price or date ever depends on it.
    about_travellers: str | None = Field(default=None, max_length=300)
    # Flights from a ticket they sent us. Only code fills these in, never the model.
    own_outbound: Flight | None = None
    own_inbound: Flight | None = None
    # The place in a photo they sent ("Palolem Beach"). Only code fills it in too.
    photo_place: str | None = Field(default=None, max_length=100)

    @field_validator("needs")
    @classmethod
    def tidy_needs(cls, needs: list[Need] | None) -> list[Need] | None:
        """An empty list means nothing was singled out, which is the same as None."""
        return list(dict.fromkeys(needs)) if needs else None

    @model_validator(mode="after")
    def check_consistency(self) -> "Trip":
        """Rules that involve more than one field."""
        if self.origin and self.destination and self.origin == self.destination:
            raise ValueError("origin and destination must be different")
        if self.depart_date and self.return_date:
            if self.return_date < self.depart_date:
                raise ValueError("return_date cannot be before depart_date")
            self.nights = (self.return_date - self.depart_date).days  # real dates win
        if self.return_date and self.trip_type == "one_way":
            raise ValueError("a one_way trip cannot have a return_date")
        if self.budget_per_person_inr and self.travellers:
            # Kept per person, so the total follows when "5 log" becomes "3 log"
            self.budget_inr = self.budget_per_person_inr * self.travellers
        self._check_own_tickets()
        return self

    def _check_own_tickets(self) -> None:
        """A bought ticket is a fact: the trip can't quietly move away from it."""
        for field, flight, day in (("own_outbound", self.own_outbound, self.depart_date),
                                   ("own_inbound", self.own_inbound, self.end_date())):
            if flight is None:
                continue
            leaves = flight.depart_time.date()
            place = find_airport(flight.destination if field == "own_outbound" else flight.origin).city
            if day != leaves or place != self.destination:
                raise ValueError(
                    f"they already have a ticket {flight.origin} to {flight.destination} on {leaves}. "
                    f"Tell them. If they say they no longer use that ticket, put {field} in clear")
        if self.own_inbound and self.trip_type == "one_way":
            raise ValueError("they have a return ticket, so it isn't one way. If they no longer use "
                             "it, put own_inbound in clear")

    def wants(self, need: Need) -> bool:
        return self.needs is None or need in self.needs

    def end_date(self) -> date | None:
        """Last day of the trip: the return date, or departure + nights."""
        if self.return_date:
            return self.return_date
        if self.depart_date and self.nights is not None:
            return self.depart_date + timedelta(days=self.nights)
        return None

    def missing_fields(self) -> list[str]:
        """What we still need, given what they asked for. A hotel doesn't need an origin.

        Budget is nice-to-have, so it's never listed.
        """
        needed = ["destination", "depart_date"]
        if self.wants("flights"):
            needed.insert(0, "origin")
        if self.wants("flights") or self.wants("stay") or self.wants("transfers"):
            needed.append("travellers")
        missing = [name for name in needed if getattr(self, name) is None]

        knows_length = self.return_date is not None or self.nights is not None
        if not knows_length:
            if self.wants("stay") or self.wants("itinerary"):
                missing.append("nights" if self.trip_type == "one_way" else "return_date")
            elif self.wants("flights") and self.trip_type is None:
                missing.append("trip_type")  # only flights: one-way is just as likely
            elif self.wants("flights") and self.trip_type == "round_trip":
                missing.append("return_date")
        return missing

    def is_complete(self) -> bool:
        return not self.missing_fields()


class TripUpdate(Trip):
    """What one message changes: new values, plus fields the user took back.

    null is ambiguous: it could mean "not mentioned" or "remove it". `clear` makes
    removal explicit, so "budget hata do" works and silence never erases anything.
    """

    clear: list[
        Literal["needs", "origin", "destination", "trip_type", "depart_date",
                "return_date", "nights", "travellers", "budget_inr", "about_travellers",
                "own_outbound", "own_inbound"]
    ] = []


# ---------- flights ----------


class FlightChange(BaseModel):
    """New times for one flight, as reported by the traveller."""

    depart_time: datetime
    arrive_time: datetime


class FlightOption(BaseModel):
    """An outbound flight, plus a return flight for round trips, for everyone."""

    outbound: Flight
    inbound: Flight | None = None
    travellers: int = Field(ge=1)
    within_budget: bool = True  # False when nothing fit and this is the closest option

    @computed_field
    @property
    def total_price_inr(self) -> int:
        """Price for everyone, both directions."""
        per_person = self.outbound.price_inr + (self.inbound.price_inr if self.inbound else 0)
        return per_person * self.travellers


# ---------- stays ----------


class Stay(BaseModel):
    """One place to sleep. The price is per ROOM per night, as Indian hotel sites show it."""

    stay_id: str
    name: str
    place: PlaceName
    area: str  # "Candolim", "Old Manali"
    kind: Literal["hostel", "homestay", "hotel", "resort"]
    price_per_night_inr: int = Field(gt=0)
    guests_per_room: int = Field(ge=1)
    rating: float = Field(ge=0, le=5)
    tags: list[str] = []  # "beach", "family", "pure veg", ...


class StayOption(BaseModel):
    """A stay priced for this trip: enough rooms, for every night."""

    stay: Stay
    travellers: int = Field(ge=1)
    nights: int = Field(ge=1)
    within_budget: bool = True

    @computed_field
    @property
    def rooms(self) -> int:
        return ceil(self.travellers / self.stay.guests_per_room)  # 5 people, 2 per room -> 3

    @computed_field
    @property
    def total_price_inr(self) -> int:
        return self.stay.price_per_night_inr * self.rooms * self.nights


# ---------- airport transfers ----------


class Transfer(BaseModel):
    """A ride between an airport and a place. The price is per VEHICLE, one way."""

    transfer_id: str
    airport: IataCode  # matters: Goa's two airports are far apart
    place: PlaceName
    vehicle: Literal["sedan", "suv", "tempo traveller"]
    seats: int = Field(ge=1)  # passengers who fit WITH their luggage
    duration_minutes: int = Field(gt=0)
    price_inr: int = Field(gt=0)


class TransferOption(BaseModel):
    """A transfer priced for this group: enough vehicles for everyone."""

    transfer: Transfer
    travellers: int = Field(ge=1)

    @computed_field
    @property
    def vehicles(self) -> int:
        return ceil(self.travellers / self.transfer.seats)

    @computed_field
    @property
    def total_price_inr(self) -> int:
        return self.transfer.price_inr * self.vehicles


# ---------- the complete plan ----------


class Ride(BaseModel):
    """A transfer with a time: after landing, or early enough for the flight home."""

    option: TransferOption
    to_airport: bool
    pickup_time: datetime | None = None  # unknown if they didn't tell us their flight


class ItineraryDay(BaseModel):
    day: date
    title: str  # "Old Goa and Panjim"
    activities: list[str] = []
    leave_at: datetime | None = None  # when to leave for the airport, on the day they fly


class Itinerary(BaseModel):
    """One bookable plan for a trip. Parts the traveller didn't want are empty."""

    trip: Trip
    flights: FlightOption | None = None
    stay: StayOption | None = None
    rides: list[Ride] = []
    days: list[ItineraryDay] = []
    unavailable: list[Need] = []  # wanted, but we have nothing to offer: say so

    @computed_field
    @property
    def total_price_inr(self) -> int:
        parts = [self.flights, self.stay, *(ride.option for ride in self.rides)]
        return sum(part.total_price_inr for part in parts if part)

    @computed_field
    @property
    def per_person_inr(self) -> int:
        return ceil(self.total_price_inr / (self.trip.travellers or 1))

    @computed_field
    @property
    def over_budget_inr(self) -> int:
        """How far above the budget, or 0 if it fits (or no budget was given)."""
        if self.trip.budget_inr is None:
            return 0
        return max(0, self.total_price_inr - self.trip.budget_inr)


# ---------- booking (simulated) ----------


class Quote(BaseModel):
    """A final price waiting for the traveller's yes."""

    plan: Itinerary  # exactly what they are saying yes to
    expires_at: datetime  # prices don't stay true for long


class Booking(BaseModel):
    """A pretend booking: nothing is bought and nobody is paid."""

    reference: str  # always starts with DEMO-
    booked_at: datetime
    total_price_inr: int


# ---------- groups ----------


class Member(BaseModel):
    """One person in a group, with what they told us in their own private chat."""

    name: str | None = None
    city: PlaceName | None = None  # None = the same city as the organiser
    people: int = Field(default=1, ge=1, le=8)  # "me and my wife" = 2
    cant_come: list[date] = []  # "20 ko nahi aa sakta"
    free_from: date | None = None
    free_until: date | None = None
    budget_inr: int | None = Field(default=None, gt=0)  # for them and their people. Never shown to others
    likes: list[str] = []  # stay tags: "beach", "pure veg"
    private_room: bool = False  # a child, a grandparent, or they asked: no shared dorms
    answered: bool = False  # have they told us anything yet?

    @model_validator(mode="after")
    def check_window(self) -> "Member":
        if self.free_from and self.free_until and self.free_until < self.free_from:
            raise ValueError("free_until cannot be before free_from")
        return self

    def clashes(self, start: date, end: date) -> list[date]:
        """The days of this trip they can't make."""
        days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        return [day for day in days if day in self.cant_come
                or (self.free_from and day < self.free_from)
                or (self.free_until and day > self.free_until)]


class Part(BaseModel):
    """Everyone who flies in from the same city: their flights and their cab."""

    city: str
    members: list[str]  # user ids
    plan: Itinerary


class GroupPlan(BaseModel):
    """One option to vote on."""

    start: date
    end: date
    parts: list[Part]
    stay: Itinerary  # the shared stay and the days, for everyone
    shares: dict[str, int]  # user id -> what they pay, for themselves and the people they bring

    @computed_field
    @property
    def total_price_inr(self) -> int:
        return self.stay.total_price_inr + sum(part.plan.total_price_inr for part in self.parts)


class Group(BaseModel):
    """Friends or family planning one trip, each from their own chat."""

    code: str = Field(pattern=r"^[A-Z0-9]{4,10}$")  # what members send: JOIN GOA7K2M
    organiser: str  # user id
    destination: PlaceName | None = None
    start: date | None = None  # what the organiser had in mind; the plan may move it
    nights: int | None = Field(default=None, ge=1, le=30)
    members: dict[str, Member] = {}  # user id -> member, in the order they joined
    options: list[GroupPlan] = []  # the open vote
    votes: dict[str, int] = {}  # user id -> option number, from 1
    chosen: int | None = None  # the option that won

    def city_of(self, user_id: str) -> str | None:
        return self.members[user_id].city or self.members[self.organiser].city

    def headcount(self) -> int:
        return sum(m.people for m in self.members.values())

    def missing_fields(self) -> list[str]:
        needed = (("origin", self.members[self.organiser].city), ("destination", self.destination),
                  ("depart_date", self.start), ("return_date", self.nights))
        return [name for name, value in needed if value is None]
