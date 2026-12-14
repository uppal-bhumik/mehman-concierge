"""Groups: one shared trip behind many private chats.

Each person messages the bot on their own, in their own language. They join with a code
(JOIN GOA7K2M), and everything they say lands in the same group. WhatsApp's own group chats
are closed to most businesses and allow 8 people, so this works for everyone today.

Everything here is code, no model. Two rules run through it:
- Change a group only inside edit(), which locks it: two friends replying at the same moment
  must not overwrite each other.
- A budget is never shown to anyone but its owner.
"""

import logging
import re
import secrets
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date

from app.agent import group_reply
from app.agent.checks import check_group_plan
from app.language import Phrases, phrases
from app.models import Group, Member
from app.store import Conversation, MemoryStore, Profile
from app.travel.group_planner import MOST_PEOPLE, make_options
from app.travel.planner import plannable_places

log = logging.getLogger(__name__)

# "JOIN GOA7K2M", or with details after it. Codes always hold a digit, so "join this trip" isn't one
JOIN = re.compile(r"^\s*join\s+(?=\w*\d)([a-z0-9]{4,10})\b[\s,.:;-]*", re.IGNORECASE | re.MULTILINE)
OUR_CARD = "👥"  # every group message of ours has it, nobody types it
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ"  # without I, L and O, which look like 1 and 0
DIGITS = "23456789"


def read_join(text: str) -> tuple[str, str] | None:
    """(code, what they said after it). WhatsApp forwards whole messages, so the JOIN line often
    arrives inside our own card: the rest of that card is not something they said."""
    found = JOIN.search(text)
    if not found:
        return None
    return found[1].upper(), "" if OUR_CARD in text else text[found.end():].strip()


@contextmanager
def edit(store: MemoryStore, code: str) -> Iterator[tuple[Group, dict[str, str]]]:
    """Load a group, change it, save it, with nobody else in between. Put messages for other
    members in `news`: they are saved together with the change, or not at all."""
    with store.lock(f"group:{code}"):
        group, news = store.get_group(code), {}
        yield group, news
        if group:
            store.save_group(group, news)


def current_group(store: MemoryStore, user_id: str, conversation: Conversation) -> Group | None:
    """The group this chat is about, if it still exists and they are still in it."""
    group = store.get_group(conversation.group_code) if conversation.group_code else None
    return group if group and user_id in group.members else None


def tell_others(store: MemoryStore, group: Group, sender: str, news: dict[str, str],
                write: Callable[[Phrases, str], str], only: str | None = None) -> None:
    """Write to the other members, each in the language they chose."""
    for user_id in group.members:
        if user_id != sender and only in (None, user_id):
            say = phrases(store.get_profile(user_id).language)
            news[user_id] = write(say, user_id)


# ---------- starting, joining, leaving ----------


def start(store: MemoryStore, user_id: str, conversation: Conversation, profile: Profile) -> Group:
    """A new group, taking over whatever trip they were already planning."""
    trip, home = conversation.trip, profile.facts.get("home_city")
    place = trip.destination if trip.destination in plannable_places() else None
    group = Group(
        code=new_code(store, place), organiser=user_id, destination=place, start=trip.depart_date,
        nights=trip.nights or None,
        members={user_id: Member(name=profile.name, city=trip.origin or (home and home.value),
                                 budget_inr=trip.budget_per_person_inr, answered=True)},
    )
    store.save_group(group)
    enter(conversation, group.code)
    return group


def new_code(store: MemoryStore, place: str | None) -> str:
    """Like GOA7K2M: easy to type, but too many to guess a stranger's group."""
    while True:
        tail = [secrets.choice(DIGITS), *(secrets.choice(LETTERS + DIGITS) for _ in range(3))]
        code = (place or "TRIP")[:3].upper() + "".join(tail)
        if store.get_group(code) is None:
            return code


def enter(conversation: Conversation, code: str) -> None:
    """From now on this chat is about the group. Nothing from before may be answered by mistake."""
    conversation.group_code = code
    conversation.quote = conversation.guess = None
    conversation.history, conversation.last_shown = [], "the group"


def join(store: MemoryStore, user_id: str, conversation: Conversation, profile: Profile, code: str,
         today: date) -> str:
    say = phrases(profile.language)
    with edit(store, code) as (group, news):
        if group is None:
            return say("group_unknown", code=code)
        if user_id not in group.members:
            if group.headcount() >= MOST_PEOPLE:
                return say("group_full", n=MOST_PEOPLE)
            home = profile.facts.get("home_city")
            group.members[user_id] = Member(name=profile.name, city=home and home.value)
            vote_changed = refresh_vote(group, today)  # then it concerns everyone, not just the organiser
            tell_others(store, group, user_id, news, lambda say, uid: say(
                "group_someone_joined", name=group_reply.label(say, group, user_id),
                n=group.headcount()) + vote_again(say, group, uid),
                only=None if vote_changed else group.organiser)
    enter(conversation, code)
    return group_reply.show_joined(say, group, user_id)


def leave(store: MemoryStore, user_id: str, code: str, today: date) -> None:
    """Take every trace of them out of the group. The others carry on."""
    with edit(store, code) as (group, news):
        for member_id, member in group.members.items():
            member.city = group.city_of(member_id)  # written down, in case the organiser is leaving
        # Their name in each reader's language ("Traveller 2"), taken while they are still listed
        names = {uid: group_reply.label(phrases(store.get_profile(uid).language), group, user_id)
                 for uid in group.members}
        del group.members[user_id]
        group.votes.pop(user_id, None)
        if not group.members:
            return
        if group.organiser == user_id:
            group.organiser = next(iter(group.members))  # whoever joined first takes over
        refresh_vote(group, today)
        tell_others(store, group, user_id, news,
                    lambda say, uid: say("group_someone_left", name=names[uid]) + vote_again(say, group, uid))


# ---------- voting ----------


def open_vote(store: MemoryStore, group: Group, sender: str, news: dict[str, str], today: date) -> bool:
    """Work out the options and send them to everyone. False = no dates are left to suggest."""
    options = checked_options(group, today)
    if options and options != group.options:
        group.options, group.votes, group.chosen = options, {}, None
        tell_others(store, group, sender, news, lambda say, uid: group_reply.show_vote(say, group, uid))
    return bool(options)


def refresh_vote(group: Group, today: date) -> bool:
    """Someone's details changed. If that changes the options, the old votes no longer count."""
    if not group.options:
        return False
    ready = len(group.members) > 1 and not group.missing_fields()
    options = checked_options(group, today) if ready else []
    if options == group.options:
        return False
    group.options, group.votes, group.chosen = options, {}, None
    return True


def checked_options(group: Group, today: date) -> list:
    """Checkpoint 1: an option that doesn't add up is never put to a vote."""
    good = []
    for plan in make_options(group, today):
        problems = check_group_plan(group, plan)
        if problems:
            log.error("Group plan failed its checks: %s", problems)
        else:
            good.append(plan)
    return good


def vote_again(say: Phrases, group: Group, user_id: str) -> str:
    return f"\n\n{group_reply.show_vote(say, group, user_id)}" if group.options else ""


def read_vote(group: Group, text: str) -> int | None:
    """'2' while a vote is open. Read by code, like every answer that decides something."""
    number = text.strip().strip("*.()")
    if group.options and group.chosen is None and number.isdecimal() and 1 <= int(number) <= len(group.options):
        return int(number)  # also reads Indian digits
    return None


def vote(store: MemoryStore, user_id: str, code: str, number: int) -> str:
    say = phrases(store.get_profile(user_id).language)
    with edit(store, code) as (group, news):
        if group.chosen is not None or number > len(group.options):
            # It changed between reading their message and getting here
            return group_reply.show_group(say, group, user_id)
        group.votes[user_id] = number
        if len(group.votes) < len(group.members):
            # Say what they picked: the options may have changed just before their "2" arrived
            picked = group_reply.option_line(say, number, group.options[number - 1])
            return f"{picked}\n{say('vote_saved', n=number, voted=len(group.votes), all=len(group.members))}"
        decide(store, group, user_id, news)
        return group_reply.show_decision(say, group, user_id)


def decide(store: MemoryStore, group: Group, sender: str, news: dict[str, str]) -> None:
    """Most votes wins. On a tie the organiser's vote decides, or else the first option: it
    is the one our planner liked best."""
    counts = Counter(group.votes.values())
    tied = [number for number, n in counts.items() if n == max(counts.values())]
    favourite = group.votes.get(group.organiser)
    group.chosen = favourite if favourite in tied else min(tied)
    tell_others(store, group, sender, news, lambda say, uid: group_reply.show_decision(say, group, uid))
