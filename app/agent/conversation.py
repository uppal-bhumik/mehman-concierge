"""Decides what to do next: ask a follow-up or run the flight search.

One call = one incoming message = one reply. The same function will serve the
terminal (cli.py) and WhatsApp: it only deals in plain text.
"""

from datetime import date

from app.agent import replies
from app.agent.extractor import ExtractionError, extract_trip
from app.travel.flights import search_flights, served_routes
from app.models import TripRequest
from app.store import ConversationStore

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
    except ExtractionError:
        return replies.CANT_UNDERSTAND  # keep the old state, let them retry
    store.save(user_id, trip)

    # 2. Nothing travel-related yet (e.g. "hi"): introduce ourselves
    if trip == TripRequest():
        return replies.WELCOME

    # 3. Missing details: ask for them
    missing = trip.missing_fields()
    if missing:
        return replies.ask_for_missing(trip, missing)

    # 4. Complete: search and show the best options
    options = search_flights(trip)
    if not options:
        return replies.no_flights(trip, served_routes())
    return replies.show_options(trip, options)
