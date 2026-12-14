"""Finds and ranks mock stays for a place.

Invented hotels with invented prices: a real version would call a hotel API here.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import TypeAdapter

from app.models import Stay, StayOption
from app.travel.places import standard_name

STAYS_FILE = Path(__file__).parent / "mock_stays.json"


@lru_cache  # read the file once
def load_stays() -> list[Stay]:
    return TypeAdapter(list[Stay]).validate_json(STAYS_FILE.read_text(encoding="utf-8"))


def stay_options(place: str, travellers: int, nights: int) -> list[StayOption]:
    """Every stay in a place, priced for this group. [] if we have none there."""
    return [
        StayOption(stay=s, travellers=travellers, nights=nights)
        for s in load_stays()
        if s.place == standard_name(place)
    ]


def search_stays(
    place: str,
    travellers: int,
    nights: int,
    max_total_inr: int | None = None,
    limit: int = 3,
    tag: str | None = None,
    kind: str | None = None,
    cheapest_first: bool = False,
) -> list[StayOption]:
    """Best stays first: highest rated among those that fit the money.

    If nothing fits, the cheapest ones come back with within_budget=False, so the
    bot can still help. Returns [] if we have no stays in that place.
    """
    options = [
        o for o in stay_options(place, travellers, nights)
        if (tag is None or tag in o.stay.tags) and (kind is None or kind == o.stay.kind)
    ]

    if max_total_inr is not None:
        affordable = [o for o in options if o.total_price_inr <= max_total_inr]
        if not affordable:
            for o in options:
                o.within_budget = False
            return sorted(options, key=lambda o: o.total_price_inr)[:limit]
        options = affordable

    if cheapest_first:
        return sorted(options, key=lambda o: o.total_price_inr)[:limit]

    # Minus sign = highest rating first; equal ratings go cheapest first
    return sorted(options, key=lambda o: (-o.stay.rating, o.total_price_inr))[:limit]
