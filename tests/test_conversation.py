"""Tests for the agent loop and its replies. All offline, with a scripted model.

They test what OUR code does around the model: run tools, catch mistakes, check facts.
Run: python -m pytest tests/test_conversation.py -v
"""

import pytest

from app.agent import orchestrator
from app.agent.conversation import handle_message
from app.agent.llm import LLMUnavailable
from app.agent.replies import BUSY, CANT_UNDERSTAND, WELCOME, inr
from app.agent.tools import TOOLS
from app.models import Trip, TripUpdate
from app.store import ConversationStore
from tests.fakes import FakeLLM, reply, tools

GOA = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=5)
FLIGHTS_ONLY = dict(needs=["flights"], origin="Delhi", destination="Dubai", trip_type="one_way",
                    depart_date="2027-01-20", travellers=2)


@pytest.fixture
def store():
    return ConversationStore()


@pytest.fixture
def script(monkeypatch):
    """script(answer, answer, ...) sets what the model will say, in order."""
    def _script(*answers):
        llm = FakeLLM(*answers)
        monkeypatch.setattr(orchestrator, "ask_llm", llm)
        return llm
    return _script


def after(store, script, trip: dict):
    """Put a planned trip in place before the message under test."""
    script(tools(("update_trip", trip), ("reply", {"message": "Here you go"})))
    handle_message("u1", "...", store)


# ---------- one message, one plan ----------


def test_whole_trip_gets_one_plan(store, script):
    script(tools(("update_trip", GOA)), reply("Your Goa trip is ready!"))
    answer = handle_message("u1", "...", store)
    assert answer.startswith("Your Goa trip is ready!")
    for part in ("₹81,300 total", "₹16,260 each", "*Flights*", "*Stay*", "*Airport rides*", "*Day by day*"):
        assert part in answer


def test_tools_and_reply_together_take_one_llm_call(store, script):
    llm = script(tools(("update_trip", GOA), ("reply", {"message": "Ready!"})))
    assert "₹81,300 total" in handle_message("u1", "...", store)
    assert len(llm.seen) == 1


def test_over_budget_plan_says_by_how_much(store, script):
    script(tools(("update_trip", {**GOA, "budget_inr": 60000})), reply("Thoda over hai"))
    assert "₹11,400 over your budget" in handle_message("u1", "...", store)


def test_several_tools_for_one_message(store, script):
    """'4 nights, and something cheap near the beach'"""
    after(store, script, GOA)
    script(tools(("update_trip", {"nights": 4})),
           tools(("search_stays", {"tag": "beach", "cheapest_first": True})),
           tools(("choose_stay", {"name": "palm & tide hostel"})),
           reply("Done!"))
    answer = handle_message("u1", "...", store)
    assert "Palm & Tide Hostel" in answer and "5 beds × 4 nights" in answer
    assert "Top" not in answer  # the final plan, not the list it looked at on the way


def test_chosen_stay_survives_other_changes_but_not_a_new_budget(store, script):
    after(store, script, GOA)
    script(tools(("choose_stay", {"name": "Coral Cove Resort"}), ("reply", {"message": "ok"})))
    handle_message("u1", "...", store)
    script(tools(("update_trip", {"travellers": 4}), ("reply", {"message": "ok"})))
    assert "Coral Cove Resort" in handle_message("u1", "4 log", store)
    script(tools(("update_trip", {"budget_inr": 60000}), ("reply", {"message": "ok"})))
    assert "Coral Cove Resort" not in handle_message("u1", "budget 60k", store)


# ---------- asking, and saying no ----------


def test_missing_details_are_asked_together(store, script):
    script(tools(("update_trip", {"origin": "Delhi", "destination": "Dubai"})), reply("Sure!"))
    answer = handle_message("u1", "Delhi se Dubai", store)
    for part in ("Delhi → Dubai", "Which date does it start?", "How many people", "how many nights?"):
        assert part in answer


def test_hotel_request_never_asks_about_flights(store, script):
    script(tools(("update_trip", {"needs": ["stay"], "destination": "Goa"})), reply("Sure!"))
    answer = handle_message("u1", "Goa mein hotel chahiye", store)
    assert "starting from" not in answer and "One-way" not in answer
    assert "How many people" in answer


def test_hotel_request_gets_a_choice_of_stays(store, script):
    trip = {**GOA, "needs": ["stay"]}
    script(tools(("update_trip", trip)), reply("Here are some stays"))
    assert "Top 3 stays" in handle_message("u1", "...", store)


def test_unknown_place_is_refused_before_asking_questions(store, script):
    script(tools(("update_trip", {"destination": "Leh"})), reply("Sorry!"))
    answer = handle_message("u1", "Leh jaana hai", store)
    assert "I don't cover Leh yet" in answer and "How many" not in answer


def test_route_with_nothing_to_offer_is_honest(store, script):
    script(tools(("update_trip", {**GOA, "origin": "Mumbai", "destination": "London"})), reply("Sorry!"))
    assert "I don't cover Mumbai → London yet" in handle_message("u1", "...", store)


def test_flights_only_shows_options(store, script):
    script(tools(("update_trip", FLIGHTS_ONLY)), reply("Flights:"))
    answer = handle_message("u1", "...", store)
    assert "Top 3 options" in answer and "₹23,600" in answer  # 11,800 x 2 travellers
    assert "*2. ₹19,800* total for 2 · 💰 cheapest" in answer  # ranked below: it has a stop


# ---------- plans change: flight delays ----------


def test_later_flight_home_moves_the_cab(store, script):
    after(store, script, GOA)
    script(tools(("report_flight_change", {"flight": "return", "new_departure": "22:35"})),
           reply("Cab ka time update kar diya hai"))
    answer = handle_message("u1", "wapasi ki flight 22:35 ho gayi, cab ka kya?", store)
    assert "Leaves *23 Jan 22:35* (was 21:05)" in answer
    assert "Cab at *23 Jan 19:45* (was 18:15)" in answer
    assert "The rest of your plan is the same" in answer


def test_landing_after_midnight_warns_about_the_stay_and_the_lost_day(store, script):
    after(store, script, GOA)
    script(tools(("report_flight_change", {"flight": "going", "delay_minutes": 240})), reply("Ok"))
    answer = handle_message("u1", "4 ghante late", store)
    assert "Cab at *21 Jan 00:50* (was 20 Jan 20:50)" in answer
    assert "around 01:40" in answer
    assert "no time for *Old Goa and Panjim*" in answer


def test_delay_is_remembered_when_something_else_changes(store, script):
    after(store, script, GOA)
    script(tools(("report_flight_change", {"flight": "return", "new_departure": "22:35"})), reply("Ok"))
    handle_message("u1", "...", store)
    script(tools(("update_trip", {"travellers": 3})), reply("Ok"))
    assert "Drop 23 Jan 19:45 to GOX" in handle_message("u1", "3 log", store)


def test_back_on_time_undoes_the_delay(store, script):
    after(store, script, GOA)
    for delay in (90, 0):
        script(tools(("report_flight_change", {"flight": "return", "delay_minutes": delay})), reply("Ok"))
        answer = handle_message("u1", "...", store)
    assert "Cab at *23 Jan 18:15* (was 19:45)" in answer
    assert store.get("u1").flight_changes == {}


def test_impossible_change_is_undone(store, script):
    """So late that it lands after the flight home: refuse, and keep the working plan."""
    after(store, script, {**GOA, "destination": "Jaipur", "nights": 0})
    llm = script(tools(("report_flight_change", {"flight": "going", "delay_minutes": 720})),
                 reply("That won't work."))
    handle_message("u1", "12 ghante late", store)
    assert "the flight home leaves before they arrive" in llm.seen[1]
    assert store.get("u1").flight_changes == {} and store.get("u1").plan is not None


@pytest.mark.parametrize("change, error", [
    ({"flight": "return"}, "ask the traveller"),
    ({"flight": "return", "new_departure": "half past"}, "Invalid isoformat"),
])
def test_unclear_change_is_sent_back_to_the_model(store, script, change, error):
    after(store, script, GOA)
    llm = script(tools(("report_flight_change", change)), reply("Kitne baje?"))
    handle_message("u1", "flight late hai", store)
    assert error in llm.seen[1]


def test_delay_without_a_flight_in_the_plan(store, script):
    after(store, script, {**GOA, "needs": ["stay", "itinerary"]})
    llm = script(tools(("report_flight_change", {"flight": "return", "delay_minutes": 60})), reply("Hm"))
    handle_message("u1", "flight late hai", store)
    assert "no return flight in the plan" in llm.seen[1]


# ---------- the model makes mistakes ----------


def test_invented_price_is_sent_back_and_fixed(store, script):
    llm = script(tools(("update_trip", GOA)), reply("Only ₹49,999!"), reply("Your plan is below."))
    answer = handle_message("u1", "...", store)
    assert "49,999" not in answer and "Your plan is below." in answer
    assert "49999 didn't come from any tool" in llm.seen[-1]  # it was told why


def test_model_that_keeps_lying_is_silenced(store, script):
    lie = reply("Booked for ₹49,999!")
    script(tools(("update_trip", GOA)), lie, lie, lie)
    answer = handle_message("u1", "...", store)
    assert answer.startswith("🧳 *Your Goa plan*")  # our facts, without its words


def test_false_claim_of_a_change_is_sent_back(store, script):
    after(store, script, GOA)
    script(tools(("show_plan", {})), reply("Flight update kar diya hai!"), reply("I can't do that yet."))
    answer = handle_message("u1", "flight ab 22:35 ki hai", store)
    assert "update kar diya" not in answer and "I can't do that yet." in answer


def test_bad_tool_input_is_explained_to_the_model(store, script):
    llm = script(tools(("update_trip", {"travellers": "two"})),
                 tools(("update_trip", {**GOA, "travellers": 2})), reply("Ready"))
    assert "2 travellers" in handle_message("u1", "...", store)
    assert "travellers: Input should be a valid integer" in llm.seen[1]


def test_unknown_stay_gets_the_real_names(store, script):
    after(store, script, GOA)
    llm = script(tools(("choose_stay", {"name": "Taj Goa"})), reply("I don't have that one."))
    handle_message("u1", "Taj Goa mein", store)
    assert "Casa Mirasol Homestay" in llm.seen[1]


def test_endless_tool_calls_are_stopped(store, script):
    llm = script(*[tools(("show_plan", {}))] * 50)
    handle_message("u1", "...", store)
    assert len(llm.seen) == orchestrator.MAX_ROUNDS


def test_empty_answer_still_gets_a_reply(store, script):
    script(reply(""))
    assert handle_message("u1", "...", store) == CANT_UNDERSTAND


# ---------- memory ----------


def test_second_message_builds_on_the_first(store, script):
    after(store, script, {"origin": "Delhi", "destination": "Goa"})
    llm = script(tools(("update_trip", {"depart_date": "2027-01-20", "nights": 3, "travellers": 5})),
                 reply("Ready"))
    assert "₹81,300 total" in handle_message("u1", "20 Jan, 3 nights, 5 log", store)
    assert '\\"destination\\":\\"Goa\\"' in llm.seen[0]  # the model was given what we knew


def test_llm_outage_is_not_blamed_on_the_user_and_loses_nothing(store, script):
    after(store, script, GOA)
    # It fails halfway: the trip was already changed in this message's copy
    script(tools(("update_trip", {"travellers": 2})), LLMUnavailable("429"))
    assert handle_message("u1", "2 log", store) == BUSY
    assert store.get("u1").trip.travellers == 5


def test_history_keeps_words_not_cards(store, script):
    """With whole cards in its history, the real model wrote its own instead of using tools."""
    after(store, script, GOA)
    script(tools(("search_stays", {"kind": "resort"})), reply("Here it is"))
    handle_message("u1", "resort?", store)
    conversation = store.get("u1")
    assert all("₹" not in turn["content"] for turn in conversation.history)
    assert conversation.last_shown == "stays: Coral Cove Resort"


def test_rewriting_the_plan_is_rejected(store, script):
    script(tools(("update_trip", GOA)), reply("Go: a flight. " * 50), reply("Ready!"))
    assert handle_message("u1", "...", store).startswith("Ready!")


def test_new_trip_resets(store, script):
    after(store, script, GOA)
    assert handle_message("u1", "new trip", store) == WELCOME
    assert store.get("u1").trip == Trip()


def test_users_do_not_share_state(store, script):
    script(tools(("update_trip", {"origin": "Delhi"}), ("reply", {"message": "ok"})),
           tools(("update_trip", {"origin": "Mumbai"}), ("reply", {"message": "ok"})))
    handle_message("alice", "Delhi se", store)
    handle_message("bob", "Mumbai se", store)
    assert store.get("alice").trip.origin == "Delhi" and store.get("bob").trip.origin == "Mumbai"


# ---------- small things ----------


def test_tool_description_matches_the_model_it_fills():
    """If a trip field is added, the model must be told about it (and the other way round)."""
    described = next(t for t in TOOLS if t["function"]["name"] == "update_trip")
    assert set(described["function"]["parameters"]["properties"]) == set(TripUpdate.model_fields)


@pytest.mark.parametrize("amount, text", [
    (999, "₹999"), (23600, "₹23,600"), (150000, "₹1,50,000"), (12500000, "₹1,25,00,000"),
])
def test_indian_number_format(amount, text):
    assert inr(amount) == text
