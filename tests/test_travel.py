"""Tests for places, stays and transfers. All offline. Run: python -m pytest tests/test_travel.py -v"""

import pytest

from app.models import Trip
from app.travel.places import find_place, standard_name
from app.travel.stays import load_stays, search_stays
from app.travel.transfers import load_transfers, search_transfers

DESTINATIONS = ["Goa", "Jaipur", "Manali", "Dubai", "Bali"]


# ---------- places ----------


@pytest.mark.parametrize("text", ["Mumbai", "mumbai", " Bombay ", "BOM"])
def test_different_names_are_one_place(text):
    assert standard_name(text) == "Mumbai"


def test_unknown_place_is_kept_not_rejected():
    assert find_place("Leh") is None
    assert Trip(destination="Leh").destination == "Leh"


# ---------- mock data ----------


@pytest.mark.parametrize("place", DESTINATIONS)
def test_every_destination_has_stays(place):
    assert len(search_stays(place, travellers=2, nights=3, limit=10)) >= 3


@pytest.mark.parametrize("place", DESTINATIONS)
def test_every_airport_of_a_destination_has_transfers(place):
    for airport in find_place(place).airports:
        assert search_transfers(airport, place, travellers=2), f"no ride from {airport}"


def test_ids_are_unique():
    stay_ids = [s.stay_id for s in load_stays()]
    transfer_ids = [t.transfer_id for t in load_transfers()]
    assert len(set(stay_ids)) == len(stay_ids)
    assert len(set(transfer_ids)) == len(transfer_ids)


# ---------- stays ----------


def test_rooms_are_rounded_up():
    # 5 people, 2 per room: 3 rooms, not 2.5. Then 3 rooms x 2 nights x 2,600.
    option = next(o for o in search_stays("Goa", 5, 2, limit=10) if o.stay.kind == "homestay")
    assert option.rooms == 3
    assert option.total_price_inr == 3 * 2 * 2600


def test_best_rated_stay_comes_first():
    ratings = [o.stay.rating for o in search_stays("Goa", 2, 3, limit=10)]
    assert ratings == sorted(ratings, reverse=True)


def test_stay_budget_filters():
    options = search_stays("Goa", 2, 3, max_total_inr=10000)
    assert options and all(o.total_price_inr <= 10000 and o.within_budget for o in options)


def test_stays_over_budget_show_the_cheapest():
    options = search_stays("Dubai", 2, 3, max_total_inr=100)
    prices = [o.total_price_inr for o in options]
    assert prices == sorted(prices)
    assert not any(o.within_budget for o in options)


def test_unknown_place_has_no_stays():
    assert search_stays("Leh", 2, 3) == []


# ---------- transfers ----------


def test_one_suv_beats_two_sedans_for_five():
    best = search_transfers("GOI", "Goa", travellers=5)[0]
    assert (best.transfer.vehicle, best.vehicles) == ("suv", 1)


def test_goa_ride_depends_on_the_airport():
    south = search_transfers("GOI", "Goa", 2)[0].transfer
    north = search_transfers("GOX", "Goa", 2)[0].transfer
    assert south.duration_minutes != north.duration_minutes


# ---------- trip length ----------


def test_nights():
    assert Trip(depart_date="2027-01-20", return_date="2027-01-23").nights() == 3
    assert Trip(depart_date="2027-01-20").nights() is None
