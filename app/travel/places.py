"""Knows the places we serve: their standard name, country and airports.

Travellers say "Goa"; airlines say "GOI" or "GOX". Trips store the place, and this
table turns a place into airports (and back) when we need to search flights.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

PLACES_FILE = Path(__file__).parent / "places.json"


class Place(BaseModel):
    name: str  # the one spelling used everywhere in the app
    country: str
    airports: list[str]  # nearest airports; may be in another town (Manali -> Kullu)
    aliases: list[str]  # other things people call it


@lru_cache  # read the file once
def load_places() -> list[Place]:
    return TypeAdapter(list[Place]).validate_json(PLACES_FILE.read_text(encoding="utf-8"))


@lru_cache
def _lookup_table() -> dict[str, Place]:
    """Every name, alias and airport code -> its place, in lowercase."""
    return {
        key.casefold(): place
        for place in load_places()
        for key in (place.name, *place.aliases, *place.airports)
    }


def find_place(text: str) -> Place | None:
    """'Bombay', 'mumbai' and 'BOM' all find Mumbai. None if we don't know the place."""
    return _lookup_table().get(text.strip().casefold())


def standard_name(text: str) -> str:
    """Our spelling of a place. Unknown places are kept as typed, so the bot can
    say "I don't cover Leh yet" instead of failing."""
    place = find_place(text)
    return place.name if place else text
