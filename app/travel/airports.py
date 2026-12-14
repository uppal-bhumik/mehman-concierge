"""Airports a real ticket can mention: far more than the places we plan trips to.

Someone can fly in from Lucknow even though we sell no flights from there. The time
zone matters too: a ticket shows local times, so Delhi 08:10 -> Dubai 10:30 is not
a 2h 20m flight.
"""

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, TypeAdapter

AIRPORTS_FILE = Path(__file__).parent / "airports.json"


class Airport(BaseModel):
    code: str
    city: str  # spelled as in places.json where we cover it: GOX is "Goa", KUU is "Manali"
    country: str
    timezone: str


@lru_cache  # read the file once
def load_airports() -> dict[str, Airport]:
    airports = TypeAdapter(list[Airport]).validate_json(AIRPORTS_FILE.read_text(encoding="utf-8"))
    return {a.code: a for a in airports}


def find_airport(code: str | None) -> Airport | None:
    return load_airports().get((code or "").strip().upper())


def minutes_in_air(origin: str, leaves: datetime, destination: str, lands: datetime) -> int:
    """Real flight time between two local times. Negative = it lands before it leaves."""
    start = leaves.replace(tzinfo=ZoneInfo(find_airport(origin).timezone))
    end = lands.replace(tzinfo=ZoneInfo(find_airport(destination).timezone))
    return round((end.timestamp() - start.timestamp()) / 60)
