"""Pydantic shapes shared by every part: TripRequest, Flight, TripOption.

These models are the *contract* between the pieces of the app:
- the LLM extractor must produce a valid TripRequest
- the flight search must return valid Flight objects
If any part breaks the contract, Pydantic raises a clear error at the boundary.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, computed_field, model_validator

# A 3-letter airport code like "DEL" or "DXB".
# " del " is cleaned up to "DEL"; "Delhi" is rejected.
IataCode = Annotated[
    # The pattern is checked before to_upper runs, so it must accept lowercase too.
    str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")
]


class TripRequest(BaseModel):
    """What the traveller wants. Built up over one or more chat messages.

    Every field is optional on purpose: the first message is often incomplete
    ("Dubai jaana hai"), and the bot asks follow-up questions for the gaps.
    """

    origin: IataCode | None = None
    destination: IataCode | None = None
    trip_type: Literal["one_way", "round_trip"] | None = None
    depart_date: date | None = None
    return_date: date | None = None
    travellers: int | None = Field(default=None, ge=1, le=9)
    budget_inr: int | None = Field(
        default=None, gt=0, description="Total budget for all travellers, in INR."
    )

    @model_validator(mode="after")
    def check_consistency(self) -> "TripRequest":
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
    source: Literal["online_agent", "offline_agent"]  # where the quote came from


class TripOption(BaseModel):
    """One answer to a TripRequest: an outbound flight, plus a return flight for round trips."""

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
