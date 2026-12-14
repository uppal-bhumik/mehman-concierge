"""What the orchestrator is allowed to do. Each tool is plain code.

The model only ASKS for a tool by name; the Toolbox runs it. So it can't touch a
price, a date or another user's trip except through these doors.

Every tool returns a small dict for the model to read. Tools that have something to
show also set `card`: the exact text for the traveller, filled from real data.
"""

import json
import logging
from collections.abc import Callable
from datetime import date, time

from pydantic import ValidationError

from app.agent import plan_reply, replies
from app.agent.approval import make_quote
from app.language import LANGUAGES, Phrases, named_language, phrases
from app.agent.checks import check_plan
from app.agent.merge import merge_trips
from app.models import Itinerary, StayOption, Trip, TripUpdate
from app.store import Conversation, Fact, Profile
from app.travel.changes import make_change
from app.travel.flights import search_flights, served_routes
from app.travel.places import find_place
from app.travel.planner import build_plan, plannable_places
from app.travel.stays import load_stays, search_stays

log = logging.getLogger(__name__)


class ToolError(Exception):
    """The tool couldn't do it. The text goes back to the model, so say how to fix it."""


def _tool(name: str, description: str, properties: dict, required: list[str] = []) -> dict:
    """The JSON shape the LLM API wants for one tool."""
    parameters = {"type": "object", "properties": properties, "required": required}
    return {"type": "function",
            "function": {"name": name, "description": description, "parameters": parameters}}


STAY_TAGS = sorted({tag for stay in load_stays() for tag in stay.tags})
TRIP_FIELDS = ["needs", "origin", "destination", "trip_type", "depart_date", "return_date",
               "nights", "travellers", "budget_inr", "about_travellers"]

TOOLS = [
    _tool("update_trip",
          "Record what the traveller told you, then plan the trip again. Pass ONLY what this "
          "message changes. Also shows them the new plan, or asks for whatever is still missing.",
          {
              "needs": {"type": "array", "description": "Only if they narrow it down",
                        "items": {"type": "string", "enum": ["flights", "stay", "transfers", "itinerary"]}},
              "origin": {"type": "string", "description": "City they start from, in English"},
              "destination": {"type": "string", "description": "City or region they go to, in English"},
              "trip_type": {"type": "string", "enum": ["one_way", "round_trip"]},
              "depart_date": {"type": "string", "description": "YYYY-MM-DD"},
              "return_date": {"type": "string", "description": "YYYY-MM-DD, or hotel check-out"},
              "nights": {"type": "integer", "description": "Length, if no return date was given"},
              "travellers": {"type": "integer"},
              "budget_inr": {"type": "integer", "description": "TOTAL for everyone, in rupees"},
              "budget_per_person_inr": {"type": "integer", "description": "If they said it per person"},
              "about_travellers": {"type": "string", "description": "Who is going and what matters to "
                                   "them, e.g. 'couple on honeymoon', '2 kids and grandmother, pure "
                                   "veg'. Include what we already knew"},
              "clear": {"type": "array", "description": "Details they took back",
                        "items": {"type": "string", "enum": TRIP_FIELDS}},
          }),
    _tool("search_stays",
          "List stays at the destination with prices, when they ask about, want to see or want to "
          "compare hotels. Doesn't change the plan.",
          {
              "kind": {"type": "string", "enum": ["hostel", "homestay", "hotel", "resort"]},
              "tag": {"type": "string", "enum": STAY_TAGS},
              "cheapest_first": {"type": "boolean", "description": "Otherwise best rated first"},
          }),
    _tool("choose_stay",
          "Put a stay into the plan and plan again. Only when they ask to switch, not when they "
          "just ask a question. Use the exact name from search_stays or the chat.",
          {"name": {"type": "string"}}, ["name"]),
    _tool("report_flight_change",
          "The airline changed the time of a flight in the plan (delayed, earlier, or back on time). "
          "Moves the airport ride to match and shows them what changed. Not for choosing another flight "
          "or another date. If they didn't say which flight, or how late, ask them instead of calling this.",
          {
              "flight": {"type": "string", "enum": ["going", "return"]},
              "new_departure": {"type": "string", "description": "HH:MM, 24-hour, if they said it"},
              "new_arrival": {"type": "string", "description": "HH:MM, 24-hour, if they said it"},
              "delay_minutes": {"type": "integer", "description": "If they said how late instead of a "
                                "time. Total delay from the original time; 0 = back on time"},
          }, ["flight"]),
    _tool("ask_to_book",
          "They want to book. Shows the final price and asks for their YES. This does NOT book: "
          "only their own YES does, and the system handles that.", {}),
    _tool("remember_fact",
          "Remember a lasting fact they told you about themselves, for future trips. Only what they "
          "said about themselves, never a guess, and not details of this one trip.",
          {
              "name": {"type": "string", "enum": ["home_city", "diet", "budget_style", "usual_companions"]},
              "value": {"type": "string", "description": "Short, in English"},
          }, ["name", "value"]),
    _tool("change_language",
          "They ASK to talk in another language ('Gujarati ma vaat karo'). Not for someone who just "
          "writes a message in another language.",
          {"language": {"type": "string", "description": "Its English name, e.g. 'Gujarati'"}},
          ["language"]),
    _tool("show_plan", "Show the current plan again, unchanged.", {}),
    _tool("reply",
          "Finish. Send this short message, with the latest plan or list added below it by the system.",
          {"message": {"type": "string"}}, ["message"]),
]


class Toolbox:
    """Runs tools for one incoming message."""

    def __init__(self, conversation: Conversation, profile: Profile, text: str, today: date) -> None:
        self.conversation = conversation
        self.profile = profile
        self.text, self.today = text, today  # the message being answered: where a fact came from
        self.stay_locked = False  # set when a swap would break the budget: the traveller decides
        self._start = self._state()
        self._render: Callable[[Phrases], str] | None = None  # writes the card, see _show
        self.shown: str | None = None  # the same in a few words, for the next message

    def run(self, name: str, arguments: str) -> dict:
        """Run one tool. Mistakes come back as {"error": ...} so the model can fix them."""
        tool = {"update_trip": self.update_trip, "search_stays": self.search_stays,
                "choose_stay": self.choose_stay, "show_plan": self.plan,
                "report_flight_change": self.report_flight_change,
                "ask_to_book": self.ask_to_book, "remember_fact": self.remember_fact,
                "change_language": self.change_language}.get(name)
        if tool is None:
            return {"error": f"there is no tool called {name}"}
        try:
            return tool(**json.loads(arguments or "{}"))
        except ValidationError as e:
            return {"error": short_error(e)}
        except (ToolError, TypeError, ValueError) as e:  # bad JSON and bad times are ValueErrors
            return {"error": str(e)}

    def _show(self, render: Callable[[Phrases], str], in_short: str) -> None:
        """Only the latest card is sent: a list it looked at on the way is not shown.

        `render` writes the card at the end, because "4 nights, aur Gujarati ma vaat karo"
        can change the language after the plan was made.
        """
        self._render, self.shown = render, in_short

    @property
    def say(self) -> Phrases:
        return phrases(self.profile.language)

    @property
    def card(self) -> str | None:
        """What the traveller will see under the reply, in their language."""
        return self._render(self.say) if self._render else None

    def changed_anything(self) -> bool:
        """Did this message really change the trip? Used to catch false "I've updated it"s."""
        return self._state() != self._start

    def _state(self) -> tuple:
        c = self.conversation
        return c.trip, c.stay_id, dict(c.flight_changes), dict(self.profile.facts), self.profile.language

    # ---------- the tools ----------

    def update_trip(self, **changes) -> dict:
        self._refuse_if_booked()
        before = self.conversation.trip
        trip = merge_trips(before, TripUpdate.model_validate(changes))
        if trip.depart_date and trip.depart_date != before.depart_date and trip.depart_date < self.today:
            raise ToolError(f"{trip.depart_date} is in the past (today is {self.today}). If they gave no "
                            "year, use the next time that date comes. Send all the changes again")
        if (trip.destination, trip.budget_inr) != (before.destination, before.budget_inr):
            self.conversation.stay_id = None  # the stay they picked may not fit any more
        self.conversation.trip = trip
        return self.plan()

    def search_stays(
        self, kind: str | None = None, tag: str | None = None, cheapest_first: bool = False
    ) -> dict:
        trip = self.conversation.trip
        if not (trip.destination and trip.depart_date and trip.end_date() and trip.travellers):
            raise ToolError("need destination, dates and travellers first: call update_trip")
        options = search_stays(trip.destination, trip.travellers, nights_of(trip),
                               kind=kind, tag=tag, cheapest_first=cheapest_first)
        if not options:
            wanted = " ".join(filter(None, (tag, kind)))
            raise ToolError(f"no {wanted} stays in {trip.destination}. Tell them, or search wider")
        self._show(lambda say: plan_reply.show_stays(say, trip, options), "stays: " + names(options))
        return {"stays": [describe_stay(o) | {"tags": o.stay.tags} for o in options]}

    def choose_stay(self, name: str) -> dict:
        self._refuse_if_booked()
        if self.stay_locked:
            raise ToolError("don't switch: it would go over their budget. Tell them and let them choose")
        here = [s for s in load_stays() if s.place == self.conversation.trip.destination]
        match = next((s for s in here if s.name.casefold() == name.strip().casefold()), None)
        if match is None:
            raise ToolError(f"no stay called {name!r} here. Choose from: {[s.name for s in here]}")
        self.conversation.stay_id = match.stay_id
        return self.plan()

    def report_flight_change(
        self,
        flight: str,
        new_departure: str | None = None,
        new_arrival: str | None = None,
        delay_minutes: int | None = None,
    ) -> dict:
        before = self.conversation.plan
        flights = before and before.flights
        leg = flights and (flights.outbound if flight == "going" else flights.inbound)
        if not leg:
            raise ToolError(f"there is no {flight} flight in the plan, so nothing to change")
        if new_departure is None and new_arrival is None and delay_minutes is None:
            raise ToolError("need the new time or the delay: ask the traveller")

        change = make_change(
            leg,
            new_depart=time.fromisoformat(new_departure) if new_departure else None,
            new_arrive=time.fromisoformat(new_arrival) if new_arrival else None,
            delay_minutes=delay_minutes,
        )
        old_changes = dict(self.conversation.flight_changes)
        if change:
            self.conversation.flight_changes[leg.flight_id] = change
        else:
            self.conversation.flight_changes.pop(leg.flight_id, None)

        try:
            result = self.plan()  # the ride and the days follow from the new time
        except ToolError:
            # The trip no longer works (e.g. landing after the flight home): undo, then say so
            self.conversation.flight_changes = old_changes
            self.conversation.plan = before
            raise
        after = self.conversation.plan
        self._show(lambda say: plan_reply.show_flight_change(say, before, after, flight),
                   "the flight change")
        return result

    def remember_fact(self, name: str, value: str) -> dict:
        fact = Fact(value=value[:100], said=self.text[:200], on=self.today)
        # Validating the whole profile rejects any fact name that isn't on our list
        checked = Profile.model_validate({"facts": {**self.profile.facts, name: fact}})
        self.profile.facts = checked.facts
        return {"remembered": {name: fact.value}}

    def change_language(self, language: str) -> dict:
        code = named_language(language)
        if code is None:
            raise ToolError(f"we only speak {', '.join(phrases(c).english_name for c in LANGUAGES)}. "
                            "Tell them, and keep to the language you are using")
        self.profile.language = code
        return {"from_now_on_write_in": self.say.for_model}

    def ask_to_book(self) -> dict:
        self._refuse_if_booked()
        plan = self.conversation.plan
        if plan is None:
            raise ToolError("there is no complete plan to book yet. They need to pick a stay, or "
                            "give the missing details")
        self.conversation.quote = make_quote(plan)
        self._show(lambda say: plan_reply.show_quote(say, plan), "the final price, waiting for YES")
        return {"asked_for_yes_at_total_inr": plan.total_price_inr,
                "they_must_reply_with": self.say.word_for("yes")}

    def _refuse_if_booked(self) -> None:
        if self.conversation.booking:
            raise ToolError("this trip is already booked (demo), and a booked trip can't be changed "
                            "here yet. To plan another one they can type: new trip")

    def plan(self) -> dict:
        """Work out what to show for the trip as it stands now."""
        trip = self.conversation.trip
        quote, self.conversation.quote = self.conversation.quote, None
        self.conversation.plan = None  # the old plan may no longer match the trip

        if trip.destination and not find_place(trip.destination):
            self._show(lambda say: plan_reply.not_covered(say, trip.destination, plannable_places()),
                       "not covered")
            return {"not_covered": trip.destination, "covered": plannable_places()}

        missing = trip.missing_fields()
        if missing:
            self._show(lambda say: replies.ask_for_missing(say, trip, missing),
                       "questions: " + ", ".join(missing))
            return {"asked_traveller_for": missing}

        if trip.needs == ["flights"]:
            return self._offer_flights(trip)
        if trip.needs == ["stay"] and not self.conversation.stay_id:
            return self._offer_stays(trip)

        plan = build_plan(trip, self.conversation.stay_id, self.conversation.flight_changes)
        if not plan.total_price_inr and not plan.days:
            self._show(lambda say: plan_reply.not_covered(
                say, f"{say.name(trip.origin)} → {say.name(trip.destination)}", plannable_places()),
                "not covered")
            return {"not_covered": f"{trip.origin} to {trip.destination}"}

        problems = check_plan(plan)  # checkpoint 1: never show a plan that doesn't add up
        if problems:
            log.error("Plan failed its checks: %s", problems)
            self._render = self.shown = None
            raise ToolError("this plan failed its checks: " + "; ".join(problems))

        self.conversation.plan = plan
        if quote and quote.plan == plan:
            self.conversation.quote = quote  # nothing changed, so their yes still counts
        booking, picked = self.conversation.booking, self.conversation.stay_id is not None
        self._show(lambda say: plan_reply.show_plan(say, plan, booking, stay_was_picked=picked),
                   "the plan")
        return describe_plan(plan)

    def _offer_flights(self, trip: Trip) -> dict:
        options = search_flights(trip)
        self._show(lambda say: replies.show_options(say, trip, options) if options
                   else replies.no_flights(say, trip, served_routes()), "flights")
        return {"shown_flights": [{"flight": o.outbound.flight_number, "total_inr": o.total_price_inr}
                                  for o in options]}

    def _offer_stays(self, trip: Trip) -> dict:
        options = search_stays(trip.destination, trip.travellers, nights_of(trip), trip.budget_inr)
        self._show(lambda say: plan_reply.show_stays(say, trip, options) if options
                   else say("no_stays", place=say.name(trip.destination),
                            places=say.names(plannable_places())),
                   "stays: " + names(options))
        return {"shown_stays": [describe_stay(o) for o in options]}


# ---------- short descriptions for the model ----------


def names(options: list[StayOption]) -> str:
    return ", ".join(o.stay.name for o in options)


def nights_of(trip: Trip) -> int:
    return max(1, (trip.end_date() - trip.depart_date).days)  # a hotel sells at least one


def describe_stay(option: StayOption) -> dict:
    s = option.stay
    return {"name": s.name, "area": s.area, "kind": s.kind, "rating": s.rating,
            "total_inr": option.total_price_inr}


def describe_plan(plan: Itinerary) -> dict:
    flights = plan.flights and [
        f"{f.flight_number} {f.origin} {f.depart_time:%d %b %H:%M} to {f.destination} {f.arrive_time:%H:%M}"
        for f in (plan.flights.outbound, plan.flights.inbound) if f
    ]
    rides = [
        f"{'drop to' if r.to_airport else 'pickup from'} {r.option.transfer.airport}"
        + (f" at {r.pickup_time:%d %b %H:%M}" if r.pickup_time else "")
        for r in plan.rides
    ]
    return {"total_inr": plan.total_price_inr, "per_person_inr": plan.per_person_inr,
            "over_budget_inr": plan.over_budget_inr, "flights": flights,
            "stay": plan.stay and describe_stay(plan.stay), "rides": rides,
            "could_not_find": plan.unavailable}


def short_error(e: ValidationError) -> str:
    """Pydantic's errors in one line, e.g. 'travellers: Input should be a valid integer'."""
    parts = []
    for err in e.errors():
        field = ".".join(str(p) for p in err["loc"]) or "trip"
        parts.append(f"{field}: {err['msg']}")
    return "; ".join(parts)
