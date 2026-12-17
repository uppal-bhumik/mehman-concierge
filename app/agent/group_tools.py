"""What the orchestrator may do while someone is talking about their group's trip.

The same agent loop and the same exit checks as a normal chat, with a different set of tools.
"""

import json
from datetime import date

from app.agent import group, group_reply
from app.agent.replies import inr
from app.agent.tools import STAY_TAGS, TOOLS, ToolError, Toolbox, _tool
from app.models import Group, Member
from app.store import Conversation, MemoryStore, Profile
from app.travel.group_planner import MOST_PEOPLE
from app.travel.places import find_place
from app.travel.planner import plannable_places
from app.uploads.reader import clean

DATE = {"type": "string", "description": "YYYY-MM-DD"}
DATES = {"type": "array", "items": DATE}

GROUP_TOOLS = [
    _tool("update_my_part",
          "Record what THIS person said about themselves for the group trip. Pass only what this "
          "message says.",
          {
              "name": {"type": "string", "description": "Their first name, if they say it"},
              "city": {"type": "string", "description": "City they start from, in English"},
              "people": {"type": "integer", "description": "How many they speak for, themselves "
                         "included: 'me and my wife' = 2, 'with my small child' = 2. People with their own chat don't count"},
              "cant_come": DATES | {"description": "Days they can't make: '20 ko nahi aa sakta'"},
              "can_come_after_all": DATES | {"description": "Days they said no to before, now fine"},
              "free_from": DATE | {"description": "First day they can travel: '22 ke baad' = the 23rd"},
              "free_until": DATE | {"description": "Last day they can travel"},
              "budget_inr": {"type": "integer", "description": "The most they can pay, in rupees, for "
                             "themselves and the people they speak for"},
              "likes": {"type": "array", "items": {"type": "string", "enum": STAY_TAGS}},
              "private_room": {"type": "boolean", "description": "true if they come with a child or an "
                               "elderly person, or don't want a shared dorm"},
              "clear": {"type": "array", "description": "Details they took back", "items": {
                  "type": "string", "enum": ["cant_come", "free_from", "free_until", "budget_inr", "likes"]}},
          }),
    _tool("update_group_trip",
          "Change where, when or how long the GROUP goes. Only the organiser may do this.",
          {"destination": {"type": "string", "description": "In English"},
           "start_date": DATE,
           "end_date": DATE | {"description": "Only if they gave no length"},
           "nights": {"type": "integer", "description": "The length, if they gave one"}}),
    _tool("suggest_options",
          "Work out dates and stays that suit everyone, and open a vote. Only when they ask for the "
          "plan or the options.", {}),
    _tool("close_vote", "Stop waiting for more votes and take the option that leads. Only the organiser.", {}),
    _tool("show_group", "Show who is in, when they can come, and the vote if there is one.", {}),
    *(t for t in TOOLS if t["function"]["name"] in ("remember_fact", "change_language", "reply")),
]


class GroupToolbox(Toolbox):
    """Runs the group tools for one incoming message."""

    def __init__(self, conversation: Conversation, profile: Profile, text: str, today: date,
                 store: MemoryStore, user_id: str) -> None:
        self.code = conversation.group_code
        super().__init__(conversation, profile, text, today, store, user_id)

    def _tools(self) -> dict:
        return {"update_my_part": self.update_my_part, "update_group_trip": self.update_group_trip,
                "suggest_options": self.suggest_options, "close_vote": self.close_vote,
                "show_group": self.show_group, "remember_fact": self.remember_fact,
                "change_language": self.change_language}

    def _state(self) -> tuple:
        return self.store.get_group(self.code), dict(self.profile.facts), self.profile.language

    # ---------- the tools ----------

    def update_my_part(self, can_come_after_all: list[str] = [], clear: list[str] = [], **said) -> dict:
        unknown = set(said) - set(Member.model_fields)
        if unknown:
            raise ToolError(f"there are no details called {sorted(unknown)}")
        with group.edit(self.store, self.code) as (g, news):
            old = g.members[self.user_id]
            known = old.model_dump()
            for field in clear:
                known[field] = [] if field in ("cant_come", "likes") else None
            new = Member.model_validate(said)  # checks the types, e.g. that dates are real dates
            changes = {field: getattr(new, field) for field in said}
            if said.get("name"):
                changes["name"] = clean(said["name"])
            self._refuse_past(*new.cant_come, new.free_from, new.free_until)
            back = {date.fromisoformat(day) for day in can_come_after_all}
            changes["cant_come"] = sorted(({*known["cant_come"], *new.cant_come}) - back)
            changes["likes"] = sorted({*known["likes"], *(tag for tag in new.likes if tag in STAY_TAGS)})
            member = Member.model_validate(known | changes | {"answered": True})
            others = g.headcount() - old.people
            if others + member.people > MOST_PEOPLE:
                raise ToolError(f"the group can have at most {MOST_PEOPLE} people, and {others} others are in")

            first_answer = not old.answered
            g.members[self.user_id] = member
            self._after_change(g, news)
            everyone = len(g.members) > 1 and all(m.answered for m in g.members.values())
            if first_answer and everyone and not g.options:
                group.tell_others(self.store, g, self.user_id, news,
                                  lambda say, _: say("group_all_answered"), only=g.organiser)
        self._show_group()
        return describe_group(g, self.user_id)

    def update_group_trip(self, destination: str | None = None, start_date: str | None = None,
                          end_date: str | None = None, nights: int | None = None) -> dict:
        with group.edit(self.store, self.code) as (g, news):
            self._only_organiser(g)
            changes = {}
            if destination:
                place = find_place(destination)
                if place is None or place.name not in plannable_places():
                    raise ToolError(f"we can't plan {destination} yet, only {plannable_places()}. Tell them")
                changes["destination"] = place.name
            if start_date:
                changes["start"] = date.fromisoformat(start_date)
                self._refuse_past(changes["start"])
            if end_date:
                begins = changes.get("start", g.start)
                if begins is None:
                    raise ToolError("need the start date too: ask them")
                apart = (date.fromisoformat(end_date) - begins).days
                if nights not in (None, apart):  # "3 nights, between 20 and 28 January"
                    raise ToolError(
                        f"those dates are {apart} nights apart, not {nights}. If they want {nights} nights "
                        "somewhere between those days, leave out end_date here and give the two days to "
                        "update_my_part as free_from and free_until. Otherwise leave out nights")
                nights = apart
            if nights is not None:
                changes["nights"] = nights
            checked = Group.model_validate(g.model_dump() | changes)
            g.destination, g.start, g.nights = checked.destination, checked.start, checked.nights
            self._after_change(g, news)
        self._show_group()
        return describe_group(g, self.user_id)

    def suggest_options(self) -> dict:
        with group.edit(self.store, self.code) as (g, news):
            missing = g.missing_fields()
            if missing or len(g.members) < 2:
                self._show_group()
                return {"not_yet": f"still missing: {missing}" if missing else "nobody else has joined yet"}
            if not group.open_vote(self.store, g, self.user_id, news, self.today):
                self._show(lambda say: say("group_no_dates", name=group_reply.label(say, g, g.organiser)),
                           "no dates found")
                return {"no_dates_found": "the organiser can try other dates"}
        self._show_group()
        return describe_group(g, self.user_id)

    def close_vote(self) -> dict:
        with group.edit(self.store, self.code) as (g, news):
            self._only_organiser(g)
            if not g.options or g.chosen:
                raise ToolError("there is no open vote")
            if not g.votes:
                raise ToolError("nobody has voted yet. They can vote first by sending the option's number")
            group.decide(self.store, g, self.user_id, news)
        self._show(lambda say: group_reply.show_decision(say, g, self.user_id), "the group's decision")
        return describe_group(g, self.user_id)

    def show_group(self) -> dict:
        self._show_group()
        return describe_group(self.store.get_group(self.code), self.user_id)

    # ---------- shared steps ----------

    def _show_group(self) -> None:
        self._show(lambda say: group_reply.show_group(say, self.store.get_group(self.code), self.user_id),
                   "the group")

    def _after_change(self, g: Group, news: dict[str, str]) -> None:
        """Keep an open vote honest: new facts mean new options, and everyone hears why."""
        if group.refresh_vote(g, self.today):
            group.tell_others(self.store, g, self.user_id, news, lambda say, uid: (
                say("group_updated", name=group_reply.label(say, g, self.user_id))
                + group.vote_again(say, g, uid)))

    def _only_organiser(self, g: Group) -> None:
        if g.organiser != self.user_id:
            raise ToolError("only the organiser can do that. Tell them to ask "
                            f"{g.members[g.organiser].name or 'the person who shared the code'}")

    def _refuse_past(self, *days: date | None) -> None:
        for day in filter(None, days):
            if day < self.today:
                raise ToolError(f"{day} is in the past (today is {self.today}). If they gave no year, use "
                                "the next time that date comes")


def describe_group(g: Group, me: str) -> dict:
    """What the model may know. Never anyone else's budget: what it can't see, it can't leak."""
    def about(user_id: str) -> dict:
        fields = {"name", "city", "people", "cant_come", "free_from", "free_until", "answered"}
        if user_id == me:
            fields |= {"budget_inr", "likes", "private_room"}
        return g.members[user_id].model_dump(mode="json", include=fields, exclude_none=True)

    options = [{"option": n, "dates": f"{p.start} to {p.end}", "stay": p.stay.stay.stay.name,
                "their_share": inr(p.shares[me])} for n, p in enumerate(g.options, start=1)]
    return {
        "destination": g.destination, "start": g.start and g.start.isoformat(), "nights": g.nights,
        "still_missing_from_organiser": g.missing_fields(),
        "this_person": about(me) | {"is_organiser": me == g.organiser},
        "others": [about(uid) for uid in g.members if uid != me],
        "vote": {"options": options, "their_vote": g.votes.get(me), "votes_so_far": len(g.votes),
                 "decided_option": g.chosen} if options else "not started",
    }


def group_context(g: Group, me: str) -> str:
    return json.dumps(describe_group(g, me), ensure_ascii=False)
