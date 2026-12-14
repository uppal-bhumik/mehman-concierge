"""Remembers each user's conversation so far, keyed by phone number.

Every message arrives on its own, so the bot needs memory (state) to connect
"27 Jan" to the Delhi->Dubai trip from the previous message.

This version keeps everything in a Python dict: simple and fast, but it is
forgotten when the program restarts. A real product would use Redis or a database
behind the same three methods, and nothing else would need to change.
"""

from app.models import TripRequest


class ConversationStore:
    def __init__(self) -> None:
        self._trips: dict[str, TripRequest] = {}

    def get(self, user_id: str) -> TripRequest:
        """The trip so far, or an empty one for a new user."""
        return self._trips.get(user_id, TripRequest())

    def save(self, user_id: str, trip: TripRequest) -> None:
        self._trips[user_id] = trip

    def reset(self, user_id: str) -> None:
        self._trips.pop(user_id, None)
