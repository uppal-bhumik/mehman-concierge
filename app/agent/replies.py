"""The bot's reply texts.

Replies are TEMPLATES filled from real data, not written by the LLM: an LLM could
invent a price or a flight number, a template can't. *bold* is WhatsApp formatting.

`say` is the traveller's language (see app/language.py). Every function here takes it
first, so the same plan can be shown in any of them.
"""

from datetime import date

from app.language import Phrases
from app.models import Flight, FlightOption, Group, Stay, Trip
from app.store import Profile
from app.uploads.reader import Reading, ReadPlace
from app.uploads.ticket import TicketProblem, airline_and_number


def inr(amount: int) -> str:
    """Indian digit grouping: 150000 -> '₹1,50,000'."""
    digits = str(amount)
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail])


def trip_summary(say: Phrases, trip: Trip) -> str:
    """What we know so far, e.g. 'Delhi → Dubai · 20 Jan → 27 Jan · 2 travellers'."""
    parts = []
    if trip.wants("flights") and trip.origin:
        parts.append(f"{say.name(trip.origin)} → {say.name(trip.destination or '?')}")
    elif trip.destination:
        parts.append(say.name(trip.destination))  # origin unknown, or it doesn't matter
    if trip.depart_date:
        dates = say.date(trip.depart_date)
        if trip.end_date():
            dates += f" → {say.date(trip.end_date())}"
        if trip.trip_type == "one_way":
            dates += f" {say('one_way')}"
        parts.append(dates)
    if trip.travellers:
        parts.append(say.count("traveller", trip.travellers))
    if trip.budget_inr:
        parts.append(say("budget", amount=inr(trip.budget_inr)))
    return " · ".join(parts)


def ask_for_missing(say: Phrases, trip: Trip, missing: list[str]) -> str:
    """One message asking for every missing detail at once."""
    lines = []
    summary = trip_summary(say, trip)
    if summary:
        lines.append(say("got_it", summary=summary))
    lines.append(say("just_need"))
    lines += [f"• {say('ask_' + field)}" for field in missing]
    return "\n".join(lines)


def show_ticket(say: Phrases, flights: list[Flight], pnr: str | None) -> str:
    """What we read, so they can spot a mistake before relying on the plan."""
    title = say("ticket_title") + (f" · PNR {pnr}" if pnr else "")
    return "\n".join([title, *(flight_line(say, f, tag=False) for f in flights), say("ticket_check")])


def ticket_problem(say: Phrases, problem: TicketProblem) -> str:
    return say(problem.key, fields=", ".join(say(f"field_{name}") for name in problem.fields),
               place=problem.place)


def place_label(say: Phrases, place: ReadPlace, stay: Stay | None = None) -> str:
    """'Palolem Beach, Goa'. If we know the hotel, our own data beats what the photo says."""
    parts = [stay.name, stay.place] if stay else [place.hotel or place.name, place.region]
    return ", ".join(say.name(part) for part in dict.fromkeys(filter(None, parts)))


def describe_upload(say: Phrases, reading: Reading) -> str | None:
    """One line for "my details". None if there was nothing worth keeping."""
    if reading.kind == "flight_ticket" and reading.flights:
        numbers = [airline_and_number(f)[1] or "✈️" for f in reading.flights]
        return " + ".join(numbers) + (f", PNR {reading.pnr}" if reading.pnr else "")
    return place_label(say, reading.place) or None if reading.place else None


def show_details(
    say: Phrases, profile: Profile, past_trips: list, trip: Trip, uploads: list[Reading] = [],
    groups: list[Group] = [],
) -> str:
    """Everything we hold about this person, and how we know it."""
    lines = [f"• {say('fact_language')}: {say.own_name}"]
    if profile.name:
        lines.append(f"• {say('fact_name')}: {profile.name}")
    for name, fact in profile.facts.items():
        lines.append("• " + say("fact", label=say(f"fact_{name}"), value=say.name(fact.value),
                                said=fact.said, on=say.date(fact.on)))
    for past in past_trips:
        lines.append("• " + say("past_booking", reference=past["reference"],
                                place=say.name(past["destination"]),
                                on=say.date(date.fromisoformat(past["start_date"]))))
    for what in filter(None, (describe_upload(say, reading) for reading in uploads)):
        lines.append("• " + say("kept_upload", what=what))
    lines += [f"• {say('kept_group', code=g.code)}" for g in groups]
    if trip != Trip():
        lines.append("• " + say("planning_now", summary=trip_summary(say, trip)))
    return "\n".join([say("details_title"), *lines, "", say("details_footer")])


def no_flights(say: Phrases, trip: Trip, served_routes: list[tuple[str, str]]) -> str:
    origin, destination = say.name(trip.origin), say.name(trip.destination)
    sorry = say("no_flights", origin=origin, destination=destination)
    from_here = sorted({d for o, d in served_routes if o == trip.origin})
    if from_here:
        return f"{sorry}\n{say('flights_from_here', origin=origin, places=say.names(from_here))}"
    origins = sorted({o for o, _ in served_routes})
    return f"{sorry}\n{say('flights_from_anywhere', places=say.names(origins))}"


def show_options(say: Phrases, trip: Trip, options: list[FlightOption]) -> str:
    lines = [f"✈️ *{trip_summary(say, trip)}*", ""]
    if options[0].within_budget:
        lines.append(say("top_options", n=len(options)))
    else:
        lines.append(say("over_options", amount=inr(trip.budget_inr)))

    # Ranking weighs stops too, so the cheapest isn't always #1: label it so that's clear.
    cheapest = min(options, key=lambda o: o.total_price_inr)

    for n, option in enumerate(options, start=1):
        amount = inr(option.total_price_inr)
        if option.travellers > 1:
            title = say("option_for", n=n, amount=amount, people=say.count("traveller", option.travellers))
        else:
            title = say("option", n=n, amount=amount)
        if option is cheapest and n > 1:
            title += f" · {say('cheapest')}"
        lines += ["", title, say("go", flight=flight_line(say, option.outbound))]
        if option.inbound:
            lines.append(say("back", flight=flight_line(say, option.inbound)))

    lines += ["", say("options_footer")]
    return "\n".join(lines)


def flight_line(say: Phrases, f: Flight, tag: bool = True) -> str:
    """e.g. 'SpiceJet SG 11 · 20 Jan DEL 17:30 → DXB 19:55 · direct · 3h 55m'"""
    next_day = " (+1)" if f.arrive_time.date() > f.depart_time.date() else ""
    hours, minutes = divmod(f.duration_minutes, 60)
    parts = [
        f"{f.airline} {f.flight_number}".strip() or "✈️",
        f"{say.date(f.depart_time)} {f.origin} {f.depart_time:%H:%M} → "
        f"{f.destination} {f.arrive_time:%H:%M}{next_day}",
        say("direct") if f.stops == 0 else say.count("stop", f.stops),
        say("duration", hours=hours, minutes=f"{minutes:02d}"),
    ]
    if f.own_ticket and tag:
        parts.append(say("own_ticket"))
    if f.scheduled_depart_time:
        parts.append(say("new_time"))
    return " · ".join(parts)
