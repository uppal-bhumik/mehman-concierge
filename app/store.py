"""Remembers each user's conversation so far, keyed by phone number.

Every message arrives on its own, so the bot needs memory (state) to connect
"27 Jan" to the Delhi -> Goa trip from the previous message.

This version keeps everything in a Python dict: simple and fast, but it is
forgotten when the program restarts. SQLite will replace it behind the same
three methods, and nothing else will need to change.
"""

from pydantic import BaseModel

from app.models import Booking, FlightChange, Itinerary, Quote, Trip

MAX_HISTORY = 6  # recent messages kept, so short replies make sense


class Conversation(BaseModel):
    """Everything we know about one chat. The structured trip is the source of truth."""

    trip: Trip = Trip()
    stay_id: str | None = None  # the stay they picked; None = the planner chooses
    flight_changes: dict[str, FlightChange] = {}  # flight_id (includes the date) -> new times
    plan: Itinerary | None = None  # the last plan that passed the checks
    reviewed: str | None = None  # what the reviewer last saw, so it isn't asked twice
    quote: Quote | None = None  # waiting for a yes
    booking: Booking | None = None
    last_shown: str = "nothing"  # "stays: Coral Cove Resort, ...", so "the first one" makes sense
    history: list[dict[str, str]] = []  # [{"role": "user", "content": "..."}, ...]

    def remember(self, user_text: str, message: str, shown: str | None) -> None:
        """Keep the model's own words, not the plan card: shown a whole card in its
        history, it starts writing cards itself instead of calling tools."""
        turn = [{"role": "user", "content": user_text},
                {"role": "assistant", "content": message or "(sent the details)"}]
        self.history = (self.history + turn)[-MAX_HISTORY:]
        if shown:
            self.last_shown = shown


class ConversationStore:
    def __init__(self) -> None:
        self._conversations: dict[str, Conversation] = {}

    def get(self, user_id: str) -> Conversation:
        """A copy, so a message that fails halfway leaves the saved state untouched."""
        saved = self._conversations.get(user_id, Conversation())
        return saved.model_copy(deep=True)

    def save(self, user_id: str, conversation: Conversation) -> None:
        self._conversations[user_id] = conversation

    def reset(self, user_id: str) -> None:
        self._conversations.pop(user_id, None)
