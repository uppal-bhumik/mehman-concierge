"""Tests for the agent loop and its replies. All offline, with a scripted model.

They test what OUR code does around the model: run tools, catch mistakes, check facts.
Run: python -m pytest tests/test_conversation.py -v
"""

import json
from datetime import date, datetime, timedelta

import pytest

from app.agent import llm, orchestrator
from app.agent.conversation import handle_message
from app.agent.llm import LLMUnavailable
from app.agent.replies import inr
from app.agent.tools import TOOLS
from app.models import Trip, TripUpdate
from app.store import MemoryStore
from tests.fakes import EN, FakeLLM, reply, speaks, tools

BUSY, CANT_UNDERSTAND, WELCOME = EN("busy"), EN("cant_understand"), EN("welcome")

GOA = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", nights=3, travellers=5)
FLIGHTS_ONLY = dict(needs=["flights"], origin="Delhi", destination="Dubai", trip_type="one_way",
                    depart_date="2027-01-20", travellers=2)


@pytest.fixture
def store(tmp_path):
    return speaks(MemoryStore(tmp_path / "test.db"), "u1")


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


def test_reply_written_before_seeing_the_search_results_is_not_sent(store, script):
    after(store, script, GOA)
    model = script(tools(("search_stays", {"tag": "beach", "cheapest_first": True}),
                         ("reply", {"message": "Done!"})),
                   tools(("choose_stay", {"name": "Palm & Tide Hostel"})), reply("Hostel it is"))
    answer = handle_message("u1", "beach ke paas sabse sasta rakho", store)
    assert "Reply not sent yet" in model.seen[1]
    assert answer.startswith("Hostel it is") and "Palm & Tide Hostel" in answer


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


def test_date_in_the_past_is_sent_back_and_nothing_is_saved(store, script):
    """The real model once turned '5 Feb' into last February."""
    model = script(tools(("update_trip", {**GOA, "depart_date": "2026-01-20"})),
                   tools(("update_trip", GOA)), reply("Ready!"))
    answer = handle_message("u1", "20 Jan", store, today=date(2026, 12, 14))
    assert "is in the past" in model.seen[1] and "20 Jan → 23 Jan" in answer
    assert store.get("u1").trip.depart_date == date(2027, 1, 20)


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
    assert "*2. ₹19,800* total for 2 travellers · 💰 cheapest" in answer  # ranked below: it has a stop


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


# ---------- checkpoint 2: does the plan suit these people? ----------

FAMILY = {**GOA, "about_travellers": "2 small kids and grandmother"}


@pytest.fixture
def reviewer(monkeypatch):
    """reviewer(ok=False, problem=..., better_stay=...) sets the second model's opinion."""
    def _reviewer(answer=None, **review):
        calls = []

        def fake(messages):
            calls.append(json.dumps(messages, ensure_ascii=False))
            if isinstance(answer, Exception):
                raise answer
            return answer or json.dumps(review)
        monkeypatch.setattr(llm, "ask_reviewer", fake)
        return calls
    return _reviewer


def test_unsuitable_stay_over_budget_is_the_travellers_choice(store, script, reviewer):
    """75k only fits the hostel. The better stay costs more, so we must ask, not switch."""
    reviewer(ok=False, problem="Dorm beds don't suit small kids.", better_stay="Casa Mirasol Homestay")
    model = script(tools(("update_trip", {**FAMILY, "budget_inr": 75000})), reply("Ready!"),
                   tools(("choose_stay", {"name": "Casa Mirasol Homestay"})),  # it tries anyway
                   reply("Hostel kids ke liye theek nahi. Casa Mirasol ₹81,300 ka hoga, chalega?"))
    answer = handle_message("u1", "...", store)
    assert "Palm & Tide Hostel" in answer and "chalega?" in answer
    assert store.get("u1").stay_id is None
    assert "₹6300 over their budget" in model.seen[2] and "don't switch" in model.seen[3]


def test_unsuitable_stay_within_budget_is_switched(store, script, reviewer):
    reviewer(ok=False, problem="They asked for a quiet place.", better_stay="Casa Mirasol Homestay")
    after(store, script, {**GOA, "budget_inr": 90000})
    script(tools(("choose_stay", {"name": "Palm & Tide Hostel"}), ("reply", {"message": "ok"})))
    handle_message("u1", "hostel", store)
    script(tools(("update_trip", {"about_travellers": "want quiet"})), reply("Ok"),
           tools(("choose_stay", {"name": "Casa Mirasol Homestay"})), reply("Quieter one"))
    assert "Casa Mirasol Homestay" in handle_message("u1", "shaant jagah", store)


def test_undoing_a_swap_they_asked_for_is_explained(store, script, reviewer):
    """They asked for something cheaper, got the same hotel back, and no word about why."""
    after(store, script, {**FAMILY, "budget_inr": 90000})
    reviewer(ok=False, problem="Dorm beds don't suit small kids.", better_stay="Casa Mirasol Homestay")
    model = script(tools(("choose_stay", {"name": "Palm & Tide Hostel"})), reply("Cheaper one!"),
                   tools(("choose_stay", {"name": "Casa Mirasol Homestay"})), reply("Hostel isn't for kids"))
    assert "Casa Mirasol Homestay" in handle_message("u1", "kuch sasta", store)
    assert "why you didn't give them Palm & Tide Hostel" in model.seen[2]


def test_reviewer_is_skipped_when_it_has_nothing_to_judge(store, script, reviewer):
    calls = reviewer(ok=True)
    after(store, script, GOA)  # nobody described
    assert calls == []
    script(tools(("update_trip", {"about_travellers": "couple"})), reply("ok"))
    handle_message("u1", "...", store)
    script(tools(("show_plan", {})), reply("ok"))
    handle_message("u1", "plan dikhao", store)  # same people, same stay
    assert len(calls) == 1


@pytest.mark.parametrize("broken", [LLMUnavailable("429"), "not json"])
def test_plan_still_goes_out_if_the_reviewer_fails(store, script, reviewer, broken):
    reviewer(broken)
    script(tools(("update_trip", FAMILY)), reply("Ready!"))
    assert "₹81,300 total" in handle_message("u1", "...", store)


def test_invented_stay_from_the_reviewer_is_ignored(store, script, reviewer):
    reviewer(ok=False, problem="Too basic.", better_stay="Taj Goa")
    model = script(tools(("update_trip", FAMILY)), reply("Ready!"), reply("It's a simple homestay."))
    handle_message("u1", "...", store)
    assert "Taj Goa" not in model.seen[2]


# ---------- checkpoint 3: only the traveller can book ----------


def ready_to_book(store, script):
    after(store, script, GOA)
    script(tools(("ask_to_book", {})), reply("Reply YES"))
    return handle_message("u1", "book karo", store)


def test_yes_books_without_asking_any_model(store, script):
    assert "Final price: ₹81,300" in ready_to_book(store, script)
    assert store.get("u1").booking is None  # asking is not booking
    model = script()  # any LLM call would fail: there are no answers left
    answer = handle_message("u1", " Yes! ", store)
    assert "booked (demo)" in answer and "nothing is charged" in answer
    assert store.get("u1").booking.reference.startswith("DEMO-") and model.seen == []


def test_vague_agreement_does_not_book(store, script):
    ready_to_book(store, script)
    script(reply("Please reply YES to book."))
    handle_message("u1", "ok nice", store)
    assert store.get("u1").booking is None and store.get("u1").quote is not None


def test_no_cancels_the_quote(store, script):
    ready_to_book(store, script)
    assert "nothing is booked" in handle_message("u1", "nahi", store)
    script(reply("What next?"))
    handle_message("u1", "yes", store)  # a yes to nothing
    assert store.get("u1").booking is None


def test_changing_the_trip_cancels_the_old_price(store, script):
    ready_to_book(store, script)
    script(tools(("update_trip", {"travellers": 4})), reply("Updated"))
    handle_message("u1", "4 log", store)
    script(reply("Say book karo first"))
    handle_message("u1", "yes", store)
    assert store.get("u1").booking is None


def test_old_price_must_be_confirmed_again(store, script):
    ready_to_book(store, script)
    conversation = store.get("u1")
    conversation.quote.expires_at = datetime.now() - timedelta(minutes=1)
    store.save("u1", conversation)
    assert "check it once more" in handle_message("u1", "yes", store)
    assert store.get("u1").booking is None
    assert "booked (demo)" in handle_message("u1", "yes", store)


def test_booked_trip_is_protected_but_the_cab_still_moves(store, script):
    ready_to_book(store, script)
    handle_message("u1", "yes", store)
    script(tools(("update_trip", {"nights": 5})), reply("It's already booked."))
    handle_message("u1", "5 nights", store)
    assert store.get("u1").trip.nights == 3
    script(tools(("report_flight_change", {"flight": "return", "new_departure": "22:35"})), reply("Ok"))
    assert "Cab at *23 Jan 19:45*" in handle_message("u1", "flight late", store)


def test_nothing_to_book_without_a_plan(store, script):
    model = script(tools(("ask_to_book", {})), reply("Where to?"))
    handle_message("u1", "book karo", store)
    assert "no complete plan" in model.seen[1]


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
    speaks(store, "alice"), speaks(store, "bob")
    script(tools(("update_trip", {"origin": "Delhi"}), ("reply", {"message": "ok"})),
           tools(("update_trip", {"origin": "Mumbai"}), ("reply", {"message": "ok"})))
    handle_message("alice", "Delhi se", store)
    handle_message("bob", "Mumbai se", store)
    assert store.get("alice").trip.origin == "Delhi" and store.get("bob").trip.origin == "Mumbai"


# ---------- small things ----------


def test_tool_description_matches_the_model_it_fills():
    """If a trip field is added, the model must be told about it (and the other way round)."""
    described = next(t for t in TOOLS if t["function"]["name"] == "update_trip")
    fields = set(described["function"]["parameters"]["properties"])
    # Own flights are filled in by code from a ticket: the model must not be able to invent one
    assert fields == set(TripUpdate.model_fields) - {"own_outbound", "own_inbound", "photo_place"}


@pytest.mark.parametrize("amount, text", [
    (999, "₹999"), (23600, "₹23,600"), (150000, "₹1,50,000"), (12500000, "₹1,25,00,000"),
])
def test_indian_number_format(amount, text):
    assert inr(amount) == text


@pytest.mark.parametrize("about, place, warned", [
    ("family, pure veg", "Goa", True), ("2 Jain grandparents", "Goa", True),
    ("couple, non-veg is fine", "Goa", False), ("nonveg lovers", "Goa", False), (None, "Goa", False)])
def test_veg_travellers_are_told_when_the_kitchen_is_not_pure_veg(store, script, about, place, warned):
    """The real model wrote the wish down, but didn't tell them that no stay there has it."""
    trip = GOA | {"destination": place} | ({"about_travellers": about} if about else {})
    script(tools(("update_trip", trip)), reply("Here you go"), reply("Here you go"))
    assert ("isn't listed as pure veg" in handle_message("u1", "...", store)) is warned


@pytest.mark.parametrize("wrong", [{"start_date": "2027-03-20"}, {"own_outbound": {"origin": "DEL"}}])
def test_detail_under_a_wrong_name_is_sent_back_not_lost(store, script, wrong):
    """The real model once wrote start_date. We ignored it, then asked for the date again."""
    model = script(tools(("update_trip", {"destination": "Manali"} | wrong)),
                   tools(("update_trip", {"destination": "Manali", "depart_date": "2027-03-20"})), reply("Ok"))
    handle_message("u1", "...", store)
    assert "nothing was saved" in model.seen[1]
    assert store.get("u1").trip.depart_date == date(2027, 3, 20)


def test_length_and_dates_that_disagree_are_not_guessed(store, script):
    """"3 nights, between 20 and 28 January" used to become 8 nights."""
    model = script(tools(("update_trip", {**GOA, "nights": 3, "return_date": "2027-01-28"})),
                   tools(("update_trip", {**GOA, "nights": 3})), reply("From the 20th, ok?"))
    answer = handle_message("u1", "...", store)
    assert "8 nights apart, not 3" in model.seen[1]
    assert store.get("u1").trip.end_date() == date(2027, 1, 23) and "23 Jan" in answer


@pytest.mark.parametrize("words", ["show plan", "Plan dikhao", "plan batavo", "પ્લાન બતાવો"])
def test_showing_the_plan_never_depends_on_the_model(store, script, words):
    """It once answered "your plan is ready" without the plan."""
    after(store, script, GOA)
    script()  # no model answers: asking it would fail
    answer = handle_message("u1", words, store)
    assert "Casa Mirasol" in answer and "total" in answer


def test_show_plan_after_booking_and_before_any_trip(store, script):
    ready_to_book(store, script)
    handle_message("u1", "yes", store)
    script()
    assert "DEMO-" in handle_message("u1", "show plan", store)
    script(reply("Where would you like to go?"))
    handle_message("u1", "new trip", store)
    assert "Where would you like to go?" in handle_message("u1", "show plan", store)
