"""Group trips: dates, votes and cost splits are code, so they are tested without a model."""

from datetime import date
from threading import Thread

import pytest

from app.agent import group as groups
from app.agent import orchestrator
from app.agent.checks import check_group_plan
from app.agent.conversation import handle_message
from app.agent.llm import LLMUnavailable
from app.language import LANGUAGES, phrases
from app.models import Group, Member
from app.store import MemoryStore
from app.travel.group_planner import find_dates, make_options, over_budget
from tests.fakes import FakeLLM, reply, speaks, tools

TODAY = date(2026, 12, 15)
JAN = [date(2027, 1, day) for day in range(1, 32)]  # JAN[19] = 20 January


def make_group(**members: Member) -> Group:
    """Delhi → Goa, 20 to 23 January."""
    return Group(code="GOA7K2M", organiser="a", destination="Goa", start=JAN[19], nights=3,
                 members={"a": Member(name="Asha", city="Delhi")} | members)


# ---------- dates ----------


def test_dates_stay_put_when_everyone_can_come():
    assert find_dates(make_group(b=Member()), TODAY)[0] == JAN[19]


def test_dates_move_as_little_as_possible():
    group = make_group(b=Member(cant_come=[JAN[19]]))
    assert find_dates(group, TODAY)[0] == JAN[20]


def test_free_from_and_until_count_as_clashes():
    member = Member(free_from=JAN[20], free_until=JAN[21])
    assert member.clashes(JAN[19], JAN[22]) == [JAN[19], JAN[22]]


def test_when_nothing_suits_all_the_fewest_people_are_left_out():
    never = Member(cant_come=JAN, people=1)
    couple = Member(cant_come=[JAN[19]], people=2)
    assert find_dates(make_group(b=never, c=couple), TODAY)[0] == JAN[20]


def test_no_dates_in_the_past():
    assert find_dates(make_group(), JAN[21])[0] > JAN[21]


# ---------- options and money ----------


@pytest.mark.parametrize("members", [
    {"b": Member(city="Mumbai")},
    {"b": Member(city="Mumbai", people=2), "c": Member(), "d": Member(city="Bengaluru", people=3)},
    {"b": Member(city="Goa")},  # already lives there: no flight to pay for
])
def test_every_option_adds_up(members):
    group = make_group(**members)
    options = make_options(group, TODAY)
    assert options
    for plan in options:
        assert check_group_plan(group, plan) == []


def test_someone_who_lives_there_pays_only_for_the_stay():
    plan = make_options(make_group(b=Member(city="Goa")), TODAY)[0]
    assert plan.shares["b"] == plan.stay.total_price_inr // 2


def test_check_catches_a_wrong_split():
    group = make_group(b=Member())
    plan = make_options(group, TODAY)[0]
    plan.shares["b"] -= 1
    assert "the shares don't add up to the total" in check_group_plan(group, plan)


def test_private_room_means_no_hostel():
    group = make_group(b=Member(private_room=True))
    assert all(p.stay.stay.stay.kind != "hostel" for p in make_options(group, TODAY))


def test_tight_budget_gets_a_cheaper_plan():
    easy = make_options(make_group(b=Member()), TODAY)[0]
    tight = make_options(make_group(b=Member(budget_inr=easy.shares["b"] - 500)), TODAY)[0]
    assert tight.shares["b"] < easy.shares["b"]


def test_other_dates_are_offered_only_when_there_is_a_clash():
    fine = make_options(make_group(b=Member()), TODAY)
    clash = make_options(make_group(b=Member(cant_come=[JAN[19]])), TODAY)
    assert {p.start for p in fine} == {JAN[19]}
    assert len({p.start for p in clash}) == 2


def test_city_without_flights_is_an_honest_gap():
    plan = make_options(make_group(b=Member(city="Shillong")), TODAY)[0]
    part = next(p for p in plan.parts if p.city == "Shillong")
    assert part.plan.flights is None and "flights" in part.plan.unavailable


# ---------- several people in one group ----------


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """chat("rahul", "text", *model answers) -> the bot's reply. Each person has their own chat."""
    store = MemoryStore(tmp_path / "test.db")
    for who, language in (("asha", "en"), ("rahul", "hinglish"), ("priya", "gu")):
        speaks(store, who, language)

    def say(who: str, text: str, *answers, **kwargs) -> str:
        chat.llm = FakeLLM(*answers)
        monkeypatch.setattr(orchestrator, "ask_llm", chat.llm)
        return handle_message(who, text, store, TODAY, name=who.title(), **kwargs)

    chat = say
    chat.store = store
    chat.news = lambda: dict(store.take_news(anyone=True))
    return chat


@pytest.fixture
def trip(chat):
    """Asha has started Delhi → Goa, 20 January, 3 nights, and Rahul has joined."""
    chat("asha", "Delhi to Goa 20 Jan 3 nights with friends",
         tools(("update_trip", {"origin": "Delhi", "destination": "Goa", "depart_date": "2027-01-20", "nights": 3}),
               ("start_group", {})), reply("Let's go!"))
    chat.code = chat.store.get("asha").group_code
    chat("rahul", f"join {chat.code.lower()}")
    chat.group = lambda: chat.store.get_group(chat.code)
    chat.news()
    return chat


def test_starting_a_group_keeps_the_trip_and_gives_a_code(chat):
    chat("asha", "Goa 20 Jan", tools(("update_trip", {"destination": "Goa", "depart_date": "2027-01-20"})),
         reply("ok"))
    answer = chat("asha", "group trip")  # the command works without the model
    group = chat.store.get_group(chat.store.get("asha").group_code)
    assert f"\nJOIN {group.code}\n" in answer
    assert (group.destination, group.start) == ("Goa", JAN[19])


def test_joining_tells_the_organiser_in_their_language(trip):
    answer = trip("priya", f"JOIN {trip.code}")
    assert "*Asha*" in answer and "ટ્રિપમાં" in answer
    assert trip.news() == {"asha": "👋 *Priya* has joined your trip. 3 people so far."}


def test_forwarded_card_works_as_a_join(chat):
    """WhatsApp forwards the whole message, not just the JOIN line."""
    card = chat("asha", "group trip")
    answer = chat("rahul", card)  # no model answers given: the card's text must not reach it
    assert "*Asha*" in answer
    assert len(chat.store.groups_of("rahul")) == 1


def test_join_before_choosing_a_language_is_not_lost(trip):
    trip("ravi", f"JOIN {trip.code}")
    assert "ravi" not in trip.group().members
    assert "*Asha*" in trip("ravi", "1")
    assert trip.group().members["ravi"].name == "Ravi"


def test_details_after_the_code_go_to_the_agent(trip):
    trip("priya", f"JOIN {trip.code}, 20 nahi",
         tools(("update_my_part", {"cant_come": ["2027-01-20"]})), reply("નોંધી લીધું"))
    assert trip.group().members["priya"].cant_come == [JAN[19]]


def test_unknown_code_and_full_group(trip):
    assert "GOA9ZZZ" in trip("priya", "JOIN GOA9ZZZ")
    trip("rahul", "8 of us", tools(("update_my_part", {"people": 8})), reply("ok"))
    assert "9" in trip("priya", f"JOIN {trip.code}")
    assert "priya" not in trip.group().members


def test_ordinary_sentence_is_not_a_join():
    assert groups.read_join("join this trip") is None
    assert groups.read_join("JOIN GOA7K2M, 20 nahi") == ("GOA7K2M", "20 nahi")


def test_a_budget_is_never_shown_or_sent_to_the_model_for_others(trip):
    trip("rahul", "budget 12345", tools(("update_my_part", {"budget_inr": 12345})), reply("ok"))
    trip("asha", "what is rahul's budget?", tools(("show_group", {})), reply("Budgets are private."))
    seen = "".join(trip.llm.seen)
    card = trip("asha", "group plan")
    for text in (seen, card, *trip.news().values()):
        assert "12345" not in text and "12,345" not in text
    assert "others" not in card  # with two people, "one of the others" would be Rahul


def test_only_the_organiser_changes_the_trip(trip):
    trip("rahul", "make it Jaipur", tools(("update_group_trip", {"destination": "Jaipur"})), reply("Ask Asha"))
    assert "only the organiser" in trip.llm.seen[1]
    assert trip.group().destination == "Goa"


def test_made_up_detail_is_sent_back_to_the_model(trip):
    trip("rahul", "hi", tools(("update_my_part", {"shoe_size": 9})), reply("ok"))
    assert "there are no details called" in trip.llm.seen[1]


def test_details_add_up_over_messages_and_can_be_taken_back(trip):
    trip("rahul", "not the 20th", tools(("update_my_part", {"cant_come": ["2027-01-20"]})), reply("ok"))
    trip("rahul", "nor the 21st, 20th is ok now", tools(("update_my_part", {
        "cant_come": ["2027-01-21"], "can_come_after_all": ["2027-01-20"]})), reply("ok"))
    assert trip.group().members["rahul"].cant_come == [JAN[20]]


# ---------- voting ----------


def test_everyone_votes_and_each_gets_the_decision_in_their_language(trip):
    trip("priya", f"JOIN {trip.code}")
    trip.news()
    trip("asha", "group plan")
    assert set(trip.news()) == {"rahul", "priya"}
    trip("rahul", "2")
    assert "2" in trip("priya", "૨")  # a Gujarati 2
    answer = trip("asha", "1")
    assert trip.group().chosen == 2
    assert "The group has decided" in answer
    news = trip.news()
    assert "Group ne decide" in news["rahul"] and "ગ્રુપે નક્કી" in news["priya"]


def test_tie_goes_to_the_organiser(trip):
    trip("asha", "group plan")
    trip("rahul", "1")
    trip("asha", "2")
    assert trip.group().chosen == 2


def test_new_facts_restart_the_vote_and_everyone_hears(trip):
    trip("asha", "group plan")
    trip("asha", "1")
    trip.news()
    trip("rahul", "20 nahi", tools(("update_my_part", {"cant_come": ["2027-01-20"]})), reply("ok"))
    assert trip.group().votes == {}
    assert "*Rahul* changed something" in trip.news()["asha"]


def test_joining_during_a_vote_tells_everyone(trip):
    trip("asha", "group plan")
    trip.news()
    trip("priya", f"JOIN {trip.code}")
    assert set(trip.news()) == {"asha", "rahul"}
    assert all("priya" in plan.shares for plan in trip.group().options)


def test_organiser_can_close_the_vote_early(trip):
    trip("asha", "group plan")
    trip("rahul", "2")
    trip("rahul", "finish it", tools(("close_vote", {})), reply("Ask Asha"))
    assert trip.group().chosen is None
    trip("asha", "finish it", tools(("close_vote", {})), reply("Done!"))
    assert trip.group().chosen == 2


def test_number_without_a_vote_is_for_the_agent(trip):
    assert "noted" in trip("rahul", "2", reply("noted"))


# ---------- leaving ----------


def test_leaving_takes_your_details_along_and_passes_the_organiser_on(trip):
    trip("asha", "leave group")
    group = trip.group()
    assert list(group.members) == ["rahul"] and group.organiser == "rahul"
    assert group.members["rahul"].city == "Delhi"  # he had meant "same city as Asha"
    assert "*Asha*" in trip.news()["rahul"]
    assert trip.store.get("asha").group_code is None


def test_forget_me_leaves_every_group_and_empty_groups_vanish(trip):
    trip("rahul", "forget me")
    assert "rahul" not in trip.group().members
    trip("asha", "forget me")
    assert trip.group() is None


def test_new_trip_goes_back_to_planning_alone(trip):
    trip("rahul", "new trip")
    assert trip.store.get("rahul").group_code is None
    assert "rahul" in trip.group().members


# ---------- when things go wrong ----------


def test_plan_and_vote_work_while_the_model_is_down(trip):
    assert "overloaded" in trip("asha", "hello", LLMUnavailable("429"))
    assert "Vote for your favourite" in trip("asha", "group plan")


def test_two_friends_at_the_same_moment_dont_overwrite_each_other(trip):
    people = [f"friend{n}" for n in range(7)]
    for who in people:
        speaks(trip.store, who)
    threads = [Thread(target=handle_message, args=(who, f"JOIN {trip.code}", trip.store, TODAY)) for who in people]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(trip.group().members) == 9


def test_news_waits_for_people_silent_for_a_day(trip):
    """WhatsApp only lets us write first within 24 hours of their last message."""
    trip("priya", f"JOIN {trip.code}")
    assert trip.store.take_news() == []
    trip.store.receive("wamid.9", "asha", "hi")
    assert [who for who, _ in trip.store.take_news()] == ["asha"]
    assert trip.store.take_news() == []  # sent once


@pytest.mark.parametrize("language", list(LANGUAGES))
def test_every_group_message_can_be_written_in_every_language(trip, language):
    for who in ("asha", "rahul"):
        profile = trip.store.get_profile(who)
        profile.language = language
        trip.store.save(who, trip.store.get(who), profile)
    trip("rahul", "20 nahi", tools(("update_my_part", {"cant_come": ["2027-01-20"], "budget_inr": 9000})),
         reply(phrases(language)("group_any_date")))  # the model's sentence must be in their script
    assert "JOIN" not in trip("asha", "group plan")
    trip("rahul", "1")
    assert "₹" in trip("asha", "1")
    assert "{" not in "".join(trip.news().values())


def test_over_budget_is_per_person():
    group = make_group(b=Member(budget_inr=1000))
    plan = make_options(group, TODAY)[0]
    assert over_budget(group, plan) == {"b": plan.shares["b"] - 1000}


def test_length_within_a_window_keeps_the_length(trip):
    """"3 nights, between 20 and 28 January" used to become an 8-night group trip."""
    trip("asha", "3 nights between 20 and 28 Jan",
         tools(("update_group_trip", {"start_date": "2027-01-20", "end_date": "2027-01-28", "nights": 3})),
         tools(("update_group_trip", {"start_date": "2027-01-20", "nights": 3}),
               ("update_my_part", {"free_from": "2027-01-20", "free_until": "2027-01-28"})), reply("Done"))
    g = trip.group()
    assert (g.start, g.nights) == (JAN[19], 3)
    assert next(iter(g.members.values())).free_until == JAN[27]
