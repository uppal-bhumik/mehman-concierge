"""Checkpoint 3: nothing is booked without the traveller's own yes.

The model can only ASK for a yes (the ask_to_book tool). Reading the yes and booking
happen here, in code, without calling any model. So no prompt, confusion or trick
message can make the model book something.

The booking is simulated: no airline, hotel or payment is contacted.
"""

import secrets
from datetime import datetime, timedelta

from app.agent import plan_reply
from app.models import Booking, Itinerary, Quote
from app.store import Conversation
from app.travel.planner import build_plan

QUOTE_LASTS = timedelta(minutes=30)

# Only clear answers. "ok" or "nice" is not permission to spend money.
YES = {"yes", "yes please", "yes book it", "book it", "confirm", "haan", "han", "haa", "ha", "haan ji",
       "ji haan", "हाँ", "हां", "जी हाँ", "जी हां", "हो", "હા", "ਹਾਂ", "ஆம்"}
NO = {"no", "no thanks", "nahi", "nahin", "nahi ji", "cancel", "नहीं", "नको", "ના", "ਨਹੀਂ", "இல்லை"}


def make_quote(plan: Itinerary) -> Quote:
    return Quote(plan=plan.model_copy(deep=True), expires_at=datetime.now() + QUOTE_LASTS)


def answer_quote(conversation: Conversation, text: str) -> str | None:
    """Handle a yes or no to the final price. None = it was something else, ask the agent."""
    if conversation.quote is None:
        return None
    answer = " ".join(text.casefold().strip(" .!👍🙏✅").split())

    if answer in NO:
        conversation.quote = None
        return "Okay, nothing is booked. Tell me what you'd like to change."
    if answer not in YES:
        return None

    # Look again before booking: prices may have moved since we showed them
    quoted = conversation.quote
    fresh = build_plan(conversation.trip, conversation.stay_id, conversation.flight_changes)
    expired = datetime.now() > quoted.expires_at
    if expired or fresh.total_price_inr != quoted.plan.total_price_inr:
        conversation.plan, conversation.quote = fresh, make_quote(fresh)
        reason = "That price was shown a while ago" if expired else "The price has changed"
        return f"{reason}, so please check it once more.\n\n{plan_reply.show_quote(fresh)}"

    conversation.quote = None
    conversation.booking = Booking(
        reference=f"DEMO-{secrets.token_hex(3).upper()}",
        booked_at=datetime.now(),
        total_price_inr=quoted.plan.total_price_inr,
    )
    return plan_reply.show_booking(quoted.plan, conversation.booking)
