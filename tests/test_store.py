"""Tests for memory. All offline, each with its own database file. Run: python -m pytest tests/test_store.py -v"""

import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

import pytest

from app.agent import orchestrator
from app.agent.conversation import handle_message
from app.models import Trip
from app.store import Conversation, Fact, MemoryStore, Profile
from tests.fakes import EN, FakeLLM, reply, speaks, tools

GOA = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=5)


@pytest.fixture
def path(tmp_path):
    """A database in which u1 has already chosen English."""
    speaks(MemoryStore(tmp_path / "test.db"), "u1")
    return tmp_path / "test.db"


@pytest.fixture
def script(monkeypatch):
    def _script(*answers):
        llm = FakeLLM(*answers)
        monkeypatch.setattr(orchestrator, "ask_llm", llm)
        return llm
    return _script


def book_goa(path, script):
    store = MemoryStore(path)
    script(tools(("update_trip", GOA), ("remember_fact", {"name": "home_city", "value": "Delhi"})),
           reply("Ready"), tools(("ask_to_book", {})), reply("Reply YES"))
    handle_message("u1", "main Delhi mein rehta hoon, Goa jaana hai", store)
    handle_message("u1", "book karo", store)
    handle_message("u1", "yes", store)


# ---------- surviving a restart ----------


def test_price_shown_before_a_restart_can_still_be_approved(path, script):
    script(tools(("update_trip", GOA)), reply("Ready"), tools(("ask_to_book", {})), reply("YES?"))
    handle_message("u1", "...", MemoryStore(path))
    handle_message("u1", "book karo", MemoryStore(path))
    answer = handle_message("u1", "yes", MemoryStore(path))  # three separate "programs"
    assert "booked (demo)" in answer


def test_old_conversations_expire(path):
    store = MemoryStore(path)
    store.save("u1", Conversation(trip=Trip(destination="Goa")))
    long_ago = (datetime.now() - timedelta(days=15)).isoformat()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE conversations SET updated_at = ?", (long_ago,))
    assert store.get("u1").trip == Trip()
    store.clean_up()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM conversations").fetchone()[0] == 0


def test_state_from_an_older_version_starts_fresh_instead_of_crashing(path):
    store = MemoryStore(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT OR REPLACE INTO conversations VALUES ('u1', ?, ?)",
                   ('{"trip": {"travellers": "many"}}', datetime.now().isoformat()))
    assert store.get("u1") == Conversation()


# ---------- the person ----------


def test_facts_and_past_trips_are_kept_after_new_trip(path, script):
    book_goa(path, script)
    store = MemoryStore(path)
    handle_message("u1", "new trip", store)
    model = script(reply("Hello again!"))
    handle_message("u1", "hi", store)
    assert store.get("u1").trip == Trip()
    assert "home_city" in model.seen[0] and "Goa (2027-01-20)" in model.seen[0]


def test_details_show_where_each_fact_came_from(path, script):
    book_goa(path, script)
    answer = handle_message("u1", "meri details dikhao", MemoryStore(path))
    assert "Home city: Delhi" in answer and "main Delhi mein rehta hoon" in answer
    assert "DEMO-" in answer and "forget me" in answer


def test_forget_me_deletes_every_row(path, script):
    book_goa(path, script)
    store = MemoryStore(path)
    store.receive("wamid.1", "u1", "hello")
    store.save("u2", Conversation(trip=Trip(destination="Goa")))
    assert handle_message("u1", "forget me", store) == EN("forgotten")
    with sqlite3.connect(path) as db:
        for table in ("conversations", "users", "bookings", "messages"):
            assert db.execute(f"SELECT count(*) FROM {table} WHERE user_id = 'u1'").fetchone()[0] == 0
    assert store.get("u2").trip.destination == "Goa"  # nobody else is affected


def test_only_listed_facts_can_be_remembered(path, script):
    store = MemoryStore(path)
    model = script(tools(("remember_fact", {"name": "religion", "value": "x"})), reply("Ok"))
    handle_message("u1", "...", store)
    assert "error" in model.seen[1] and store.get_profile("u1").facts == {}


def test_profile_round_trip(path):
    profile = Profile(facts={"diet": Fact(value="veg", said="pure veg", on=date(2026, 12, 14))})
    MemoryStore(path).save("u1", Conversation(), profile)
    assert MemoryStore(path).get_profile("u1") == profile


# ---------- messages ----------


def test_resent_message_is_recognised_after_a_restart(path):
    assert MemoryStore(path).receive("wamid.1", "u1", "hi") is True
    assert MemoryStore(path).receive("wamid.1", "u1", "hi") is False


def test_message_text_is_dropped_once_answered(path):
    store = MemoryStore(path)
    store.receive("wamid.1", "u1", "my secret trip")
    store.finish("wamid.1")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT text, done FROM messages").fetchone() == (None, 1)


def test_two_quick_messages_do_not_overwrite_each_other(path, monkeypatch):
    """'5 log' and '3 nights' sent within a second: both must be in the saved trip."""
    store = MemoryStore(path)

    def slow_agent(conversation, text, *rest):
        time.sleep(0.2)  # the LLM thinking, while the other message arrives
        field, value = text.split("=")
        conversation.trip = conversation.trip.model_copy(update={field: int(value)})
        return "ok"

    monkeypatch.setattr("app.agent.conversation.run_agent", slow_agent)
    threads = [threading.Thread(target=handle_message, args=("u1", text, store))
               for text in ("travellers=5", "nights=3")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    trip = store.get("u1").trip
    assert (trip.travellers, trip.nights) == (5, 3)


def test_memory_file_from_before_step_7_still_works(tmp_path):
    """It has no column for files yet."""
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE messages (message_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, text TEXT, "
                "received_at TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0)")
    old.commit()
    old.close()
    store = MemoryStore(path)
    store.receive("wamid.1", "u1", None, "M1")
    assert store.unfinished()[0]["media_id"] == "M1"
