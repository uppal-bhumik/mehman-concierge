"""Decides what to do next: ask a follow-up, or reply with a plan.

One call = one incoming message = one reply. The same function will serve the
terminal (cli.py) and WhatsApp: it only deals in plain text.
"""

import logging
from datetime import date

from app.agent import plan_reply, replies
from app.agent.extractor import ExtractionError, LLMUnavailable, extract_trip
from app.models import Trip
from app.store import ConversationStore
from app.travel.flights import search_flights, served_routes
from app.travel.places import find_place
from app.travel.planner import build_plan, plannable_places
from app.travel.stays import search_stays

log = logging.getLogger(__name__)

RESET_WORDS = {"new trip", "reset", "restart", "start over", "naya trip"}


def handle_message(
    user_id: str,
    text: str,
    store: ConversationStore,
    today: date | None = None,
) -> str:
    """Read one message from a user and return the bot's reply."""
    text = text.strip()

    if text.lower() in RESET_WORDS:
        store.reset(user_id)
        return replies.WELCOME

    # 1. Understand: update what we know about this user's trip
    try:
        trip = extract_trip(text, known=store.get(user_id), today=today)
    except LLMUnavailable as e:
        log.error("%s", e)  # our problem: don't tell them to rephrase
        return replies.BUSY
    except ExtractionError as e:
        log.warning("%s", e)
        return replies.CANT_UNDERSTAND  # keep the old state, let them retry
    store.save(user_id, trip)

    # 2. Nothing travel-related yet (e.g. "hi"): introduce ourselves
    if trip == Trip():
        return replies.WELCOME

    # 3. A place we don't know: say so now, not after five questions
    if trip.destination and not find_place(trip.destination):
        return plan_reply.not_covered(trip.destination, plannable_places())

    # 4. Missing details: ask for them
    missing = trip.missing_fields()
    if missing:
        return replies.ask_for_missing(trip, missing)

    # 5. Complete. One thing wanted: offer a choice. Otherwise: one whole plan.
    if trip.needs == ["flights"]:
        return offer_flights(trip)
    if trip.needs == ["stay"]:
        return offer_stays(trip)
    plan = build_plan(trip)
    if not plan.total_price_inr and not plan.days:  # nothing at all to offer
        return plan_reply.not_covered(f"{trip.origin} → {trip.destination}", plannable_places())
    return plan_reply.show_plan(plan)


def offer_flights(trip: Trip) -> str:
    options = search_flights(trip)
    if not options:
        return replies.no_flights(trip, served_routes())
    return replies.show_options(trip, options)


def offer_stays(trip: Trip) -> str:
    nights = max(1, (trip.end_date() - trip.depart_date).days)  # a hotel sells at least one
    options = search_stays(trip.destination, trip.travellers, nights, trip.budget_inr)
    if not options:
        return plan_reply.not_covered(f"stays in {trip.destination}", plannable_places())
    return plan_reply.show_stays(trip, options)
