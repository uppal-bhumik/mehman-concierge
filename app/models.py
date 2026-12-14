"""Pydantic shapes shared by every part of the app.

These models are the *contract* between the pieces:
- the LLM extractor must produce a valid TripUpdate
- the searches must return valid flights, stays and transfers
If any part breaks the contract, Pydantic raises a clear error at the boundary.

Two kinds of shape below:
- Flight, Stay, Transfer: one thing on sale, with its own unit price
- FlightOption, StayOption, TransferOption: that thing priced for THIS trip
"""

from datetime import date, datetime
from math import ceil
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, Field, StringConstraints, computed_field, model_validator,
)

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


# ---------- the trip ----------


class Trip(BaseModel):
    """What the traveller wants. Built up over one or more chat messages.

    Every field is optional on purpose: the first message is often incomplete
    ("Dubai jaana hai"), and the bot asks follow-up questions for the gaps.
    """

    origin: PlaceName | None = None
    destination: PlaceName | None = None
    trip_type: Literal["one_way", "round_trip"] | None = None
    depart_date: date | None = None
    return_date: date | None = None
    travellers: int | None = Field(default=None, ge=1, le=9)
    budget_inr: int | None = Field(
        default=None, gt=0, description="Total budget for all travellers, in INR."
    )

    @model_validator(mode="after")
    def check_consistency(self) -> "Trip":
        """Rules that involve more than one field."""
        if self.origin and self.destination and self.origin == self.destination:
            raise ValueError("origin and destination must be different")
        if self.depart_date and self.return_date and self.return_date < self.depart_date:
            raise ValueError("return_date cannot be before depart_date")
        if self.return_date and self.trip_type == "one_way":
            raise ValueError("a one_way trip cannot have a return_date")
        return self

    def missing_fields(self) -> list[str]:
        """Fields we still need before searching. Budget is nice-to-have, so not listed."""
        missing = [
            name
            for name in ("origin", "destination", "trip_type", "depart_date", "travellers")
            if getattr(self, name) is None
        ]
        if self.trip_type == "round_trip" and self.return_date is None:
            missing.append("return_date")
        return missing

    def is_complete(self) -> bool:
        return not self.missing_fields()

    def nights(self) -> int | None:
        """Nights away, or None while a date is unknown (or the trip is one-way)."""
        if self.depart_date and self.return_date:
            return (self.return_date - self.depart_date).days
        return None


class TripUpdate(Trip):
    """What the LLM returns for one message: a trip, plus fields the user took back.

    null is ambiguous: it could mean "not mentioned" or "remove it". `clear` makes
    removal explicit, so "budget hata do" works and silence never erases anything.
    """

    clear: list[
        Literal["origin", "destination", "trip_type", "depart_date",
                "return_date", "travellers", "budget_inr"]
    ] = []


# ---------- flights ----------


class Flight(BaseModel):
    """One one-way flight quote, per person, in INR."""

    flight_id: str
    airline: str
    flight_number: str
    origin: IataCode
    destination: IataCode
    depart_time: datetime  # local time at origin
    arrive_time: datetime  # local time at destination
    duration_minutes: int = Field(gt=0)  # stored, because local times cross time zones
    stops: int = Field(ge=0)
    price_inr: int = Field(gt=0)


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


# ---------- itinerary (filled in by the itinerary builder, step 2) ----------


class ItineraryDay(BaseModel):
    day: date
    title: str  # "Arrive and unwind"
    activities: list[str] = []


class Itinerary(BaseModel):
    """The whole plan for one trip."""

    trip: Trip
    flights: FlightOption | None = None
    stay: StayOption | None = None
    arrival_transfer: TransferOption | None = None
    days: list[ItineraryDay] = []


# ---------- people and groups (used by group planning, step 5) ----------


class Traveller(BaseModel):
    """One person. Everything but the name may be unknown."""

    name: str = Field(min_length=1)
    diet: Literal["veg", "non-veg", "jain"] | None = None
    language: str | None = None  # "Gujarati"


class GroupMember(Traveller):
    """A traveller's constraints for one group trip."""

    unavailable_dates: list[date] = []  # "Rahul can't do the 20th"
    budget_inr: int | None = Field(default=None, gt=0)  # this person's share, not the group's
    preferences: list[str] = []


class Group(BaseModel):
    """Friends or family planning one trip together."""

    code: str = Field(pattern=r"^[A-Z0-9]{4,10}$")  # what members send: JOIN GOA24
    trip: Trip = Trip()
    members: list[GroupMember] = []
