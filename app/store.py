"""Everything we remember, in one SQLite file, so a restart loses nothing.

Every WhatsApp message arrives on its own, so for each one we load the state, work on
it, and save it back. SQLite is a database in a single file: no server to run.

Seven tables:
- conversations  the trip being planned now (short-term, forgotten after 14 days)
- users          stable facts about a person (long-term, until they say "forget me")
- bookings       simulated bookings, which double as past trips
- messages       which WhatsApp messages we have seen, so a resend isn't answered twice.
                 The text is kept only until the message is answered.
- uploads        what we read from a ticket or photo. Never the file itself
- groups         trips planned together, shared by everyone who joined with the code
- news           messages waiting to go to other people in a group ("Rahul has joined")
"""

import logging
import sqlite3
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Iterator, Literal

from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.language import LanguageCode
from app.models import Booking, FlightChange, Group, Itinerary, Quote, Trip
from app.uploads.reader import Reading, ReadPlace

log = logging.getLogger(__name__)

MAX_HISTORY = 6  # recent messages kept, so short replies make sense
CONVERSATION_LASTS = timedelta(days=14)
GROUPS_LAST = timedelta(days=60)
MESSAGE_IDS_LAST = timedelta(days=7)  # WhatsApp stops resending long before this

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    user_id TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY, profile TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bookings (
    reference TEXT PRIMARY KEY, user_id TEXT NOT NULL, destination TEXT NOT NULL,
    start_date TEXT NOT NULL, total_inr INTEGER NOT NULL, booked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, text TEXT,
    received_at TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, media_id TEXT);
CREATE TABLE IF NOT EXISTS uploads (
    user_id TEXT NOT NULL, file_hash TEXT NOT NULL, reading TEXT NOT NULL, read_at TEXT NOT NULL,
    PRIMARY KEY (user_id, file_hash));
CREATE TABLE IF NOT EXISTS groups (
    code TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL);
"""


class Conversation(BaseModel):
    """Everything we know about one chat. The structured trip is the source of truth."""

    trip: Trip = Trip()
    stay_id: str | None = None  # the stay they picked; None = the planner chooses
    flight_changes: dict[str, FlightChange] = {}  # flight_id (includes the date) -> new times
    plan: Itinerary | None = None  # the last plan that passed the checks
    reviewed: str | None = None  # what the reviewer last saw, so it isn't asked twice
    quote: Quote | None = None  # waiting for a yes
    booking: Booking | None = None
    choosing_language: bool = False  # we just showed the language menu again
    group_code: str | None = None  # set = this chat is now about that group's trip
    waiting: str | None = None  # what they asked before picking a language
    waiting_upload: Reading | None = None  # and what they sent
    ticket: Reading | None = None  # the latest ticket as read, so they can correct one detail
    guess: ReadPlace | None = None  # "Is this Palolem Beach?", waiting for a yes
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


# What we may remember about a person between trips. A fixed list, so the model can't
# quietly collect anything else (DPDP Act: keep only what the service needs).
FactName = Literal["home_city", "diet", "budget_style", "usual_companions"]


class Fact(BaseModel):
    value: str
    said: str  # the message it came from, so we can show people why we think it
    on: date


class Profile(BaseModel):
    language: LanguageCode | None = None  # they choose it; None = we haven't asked yet
    name: str | None = None  # as WhatsApp shows it
    facts: dict[FactName, Fact] = {}


class MemoryStore:
    """Loads and saves memory. One short connection per call, so threads never share one."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._locks: defaultdict[str, threading.RLock] = defaultdict(threading.RLock)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")  # reading doesn't block writing
            db.executescript(SCHEMA)
            if "media_id" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN media_id TEXT")  # a file made before step 7

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Everything inside one `with` is saved together, or not at all."""
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete = ON")  # overwrite deleted data, don't just unlink it
        try:
            with db:  # commits at the end, or rolls back on an error
                yield db
        finally:
            db.close()

    def lock(self, user_id: str) -> threading.RLock:
        """One message at a time per person. Two quick messages would otherwise both load
        the old trip, and the second save would wipe out the first.

        Works within one server process; several servers would need a lock in the database.
        """
        return self._locks[user_id]

    # ---------- the current conversation ----------

    def get(self, user_id: str) -> Conversation:
        with self._connect() as db:
            row = db.execute("SELECT state, updated_at FROM conversations WHERE user_id = ?",
                             (user_id,)).fetchone()
        if row is None or datetime.fromisoformat(row["updated_at"]) < datetime.now() - CONVERSATION_LASTS:
            return Conversation()
        try:
            return Conversation.model_validate_json(row["state"])
        except ValidationError as e:  # saved by an older version of the app
            log.warning("Old conversation for %s no longer fits, starting fresh: %s", hide(user_id), e)
            return Conversation()

    def save(self, user_id: str, conversation: Conversation, profile: Profile | None = None) -> None:
        """Save the chat, anything new about the person, and any booking, in one go."""
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO conversations VALUES (?, ?, ?)",
                       (user_id, conversation.model_dump_json(), datetime.now().isoformat()))
            if profile is not None:
                db.execute("INSERT OR REPLACE INTO users VALUES (?, ?)",
                           (user_id, profile.model_dump_json()))
            booking = conversation.booking
            if booking:
                db.execute("INSERT OR IGNORE INTO bookings VALUES (?, ?, ?, ?, ?, ?)",
                           (booking.reference, user_id, conversation.trip.destination,
                            conversation.trip.depart_date.isoformat(), booking.total_price_inr,
                            booking.booked_at.isoformat()))

    def reset(self, user_id: str) -> None:
        """"New trip": forget the plan, keep the person and their past trips."""
        with self._connect() as db:
            db.execute("DELETE FROM conversations WHERE user_id = ?", (user_id,))

    # ---------- the person ----------

    def get_profile(self, user_id: str) -> Profile:
        with self._connect() as db:
            row = db.execute("SELECT profile FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return Profile.model_validate_json(row["profile"]) if row else Profile()

    def past_trips(self, user_id: str) -> list[sqlite3.Row]:
        with self._connect() as db:
            return db.execute("SELECT * FROM bookings WHERE user_id = ? ORDER BY start_date DESC LIMIT 5",
                              (user_id,)).fetchall()

    def forget(self, user_id: str) -> None:
        """"Forget me": delete every row about this person, from every table. Groups are shared,
        so they are left one by one first (see agent/group.py)."""
        with self._connect() as db:
            for table in ("conversations", "users", "bookings", "messages", "uploads", "news"):
                db.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))

    # ---------- tickets and photos ----------

    def save_reading(self, user_id: str, file_hash: str, reading: Reading) -> None:
        """So the same file sent twice isn't read (and paid for) twice."""
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO uploads VALUES (?, ?, ?, ?)",
                       (user_id, file_hash, reading.model_dump_json(), datetime.now().isoformat()))

    def readings(self, user_id: str) -> dict[str, Reading]:
        """Everything we read for this person: file hash -> reading, oldest first."""
        with self._connect() as db:
            rows = db.execute("SELECT file_hash, reading FROM uploads WHERE user_id = ? ORDER BY read_at",
                              (user_id,)).fetchall()
        return {row["file_hash"]: Reading.model_validate_json(row["reading"]) for row in rows}

    # ---------- groups ----------

    def get_group(self, code: str) -> Group | None:
        with self._connect() as db:
            row = db.execute("SELECT state FROM groups WHERE code = ?", (code,)).fetchone()
        return Group.model_validate_json(row["state"]) if row else None

    def save_group(self, group: Group, news: dict[str, str] = {}) -> None:
        """Save the group and what the others should hear about it, in one go. A group nobody
        is in any more is deleted."""
        now = datetime.now().isoformat()
        with self._connect() as db:
            if not group.members:
                db.execute("DELETE FROM groups WHERE code = ?", (group.code,))
                return
            db.execute("INSERT OR REPLACE INTO groups VALUES (?, ?, ?)",
                       (group.code, group.model_dump_json(), now))
            for user_id, text in news.items():
                db.execute("INSERT INTO news (user_id, text, created_at) VALUES (?, ?, ?)",
                           (user_id, text, now))

    def groups_of(self, user_id: str) -> list[Group]:
        with self._connect() as db:
            rows = db.execute("SELECT state FROM groups ORDER BY updated_at").fetchall()
        groups = [Group.model_validate_json(row["state"]) for row in rows]
        return [g for g in groups if user_id in g.members]

    def take_news(self, anyone: bool = False) -> list[tuple[str, str]]:
        """(user, text) pairs to send now. Taking them deletes them, so nothing is sent twice.

        WhatsApp lets us write first only to people who messaged us in the last 24 hours, so the
        rest waits until they do. `anyone` skips that rule, for the terminal.
        """
        since = (datetime.now() - timedelta(hours=24)).isoformat()
        with self._connect() as db:
            rows = db.execute(
                "DELETE FROM news WHERE ? OR user_id IN (SELECT user_id FROM messages WHERE received_at > ?) "
                "RETURNING id, user_id, text", (anyone, since)).fetchall()
        return [(row["user_id"], row["text"]) for row in sorted(rows, key=lambda r: r["id"])]

    # ---------- incoming messages ----------

    def receive(self, message_id: str, user_id: str, text: str | None, media_id: str | None = None) -> bool:
        """Note a message BEFORE telling WhatsApp we have it. False = we've seen it already."""
        with self._connect() as db:
            added = db.execute("INSERT OR IGNORE INTO messages (message_id, user_id, text, media_id, received_at) "
                               "VALUES (?, ?, ?, ?, ?)",
                               (message_id, user_id, text, media_id, datetime.now().isoformat()))
            return added.rowcount == 1

    def finish(self, message_id: str) -> None:
        """Answered: drop the text, keep the ID so a resend is still recognised."""
        with self._connect() as db:
            db.execute("UPDATE messages SET done = 1, text = NULL, media_id = NULL WHERE message_id = ?",
                       (message_id,))

    def unfinished(self) -> list[sqlite3.Row]:
        """Messages we accepted but never answered, because the server died halfway.

        Only from the last day: WhatsApp doesn't let us reply freely after 24 hours.
        """
        since = (datetime.now() - timedelta(hours=24)).isoformat()
        with self._connect() as db:
            return db.execute("SELECT * FROM messages WHERE done = 0 AND received_at > ? "
                              "ORDER BY received_at", (since,)).fetchall()

    def clean_up(self) -> None:
        """Delete what we no longer need. Runs when the server starts."""
        now = datetime.now()
        with self._connect() as db:
            db.execute("DELETE FROM conversations WHERE updated_at < ?",
                       ((now - CONVERSATION_LASTS).isoformat(),))
            db.execute("DELETE FROM messages WHERE received_at < ?",
                       ((now - MESSAGE_IDS_LAST).isoformat(),))
            db.execute("DELETE FROM uploads WHERE read_at < ?",
                       ((now - CONVERSATION_LASTS).isoformat(),))
            db.execute("DELETE FROM groups WHERE updated_at < ?", ((now - GROUPS_LAST).isoformat(),))
            db.execute("DELETE FROM news WHERE created_at < ?", ((now - MESSAGE_IDS_LAST).isoformat(),))


@lru_cache
def get_store() -> MemoryStore:
    """The app's one store. Created on first use, so importing this file touches no disk."""
    return MemoryStore(get_settings().database_path)


def hide(user_id: str) -> str:
    """A phone number for the logs: '919812345678' -> '…5678'."""
    return f"…{user_id[-4:]}"
