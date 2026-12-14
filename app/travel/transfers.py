"""Finds mock rides between an airport and a place."""

from functools import lru_cache
from pathlib import Path

from pydantic import TypeAdapter

from app.models import Transfer, TransferOption
from app.travel.places import standard_name

TRANSFERS_FILE = Path(__file__).parent / "mock_transfers.json"


@lru_cache  # read the file once
def load_transfers() -> list[Transfer]:
    return TypeAdapter(list[Transfer]).validate_json(TRANSFERS_FILE.read_text(encoding="utf-8"))


def search_transfers(airport: str, place: str, travellers: int) -> list[TransferOption]:
    """Every way to ride between this airport and this place, cheapest for the group first.

    Takes the airport, not just the place: landing at GOI or GOX changes the ride.
    """
    options = [
        TransferOption(transfer=t, travellers=travellers)
        for t in load_transfers()
        if t.airport == airport and t.place == standard_name(place)
    ]
    return sorted(options, key=lambda o: o.total_price_inr)
