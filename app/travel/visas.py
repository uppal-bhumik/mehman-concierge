"""A short visa note for trips abroad. Information only, never advice.

A small table checked by hand, for ordinary Indian passports and tourism. Rules change
(Thailand went from 60 to 30 days in September 2026), so every note shows the date we
checked and the official site.
"""

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from app.travel.places import find_place

VISAS_FILE = Path(__file__).parent / "visas.json"


class VisaRule(BaseModel):
    country: str
    rule: Literal["before", "on_arrival", "free"]  # apply before flying / get it there / not needed
    days: int | None  # how long it lets you stay
    link: str
    checked: date


@lru_cache  # read the file once
def load_visas() -> dict[str, VisaRule]:
    rules = TypeAdapter(list[VisaRule]).validate_json(VISAS_FILE.read_text(encoding="utf-8"))
    return {r.country: r for r in rules}


def visa_rule(destination: str) -> VisaRule | None:
    """None for India, and for any country we haven't checked."""
    place = find_place(destination)
    return load_visas().get(place.country) if place else None
