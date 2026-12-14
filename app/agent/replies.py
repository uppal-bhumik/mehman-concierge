"""The bot's reply texts.

Replies are TEMPLATES filled from real data, not written by the LLM: an LLM could
invent a price or a flight number, a template can't. *bold* is WhatsApp formatting.
"""

from app.models import Flight, FlightOption, Trip
from app.store import Profile

WELCOME = (
    "Hi! I'm your travel assistant ✈️\n"
    "Tell me your trip and I'll plan all of it: flights, stay, rides and what to do.\n"
    "e.g. *Delhi se Goa 20 Jan, 3 nights, 2 log, 50k budget*"
)

BUSY = "I'm a bit overloaded right now 🙏 Please send that again in a minute. Your trip is saved."

CANT_UNDERSTAND = (
    "Sorry, I couldn't process that 🙏 Please try again, or rephrase it like "
    "*Mumbai to Goa 5 Feb, 3 nights, 2 people*"
)

FORGOTTEN = "Done. I've deleted everything I had about you: your trips, bookings and details."

FACT_LABELS = {
    "home_city": "Home city", "diet": "Food", "language": "Language",
    "budget_style": "Budget style", "usual_companions": "Usually travels with",
}

QUESTIONS = {
    "origin": "Which city are you starting from?",
    "destination": "Where do you want to go?",
    "trip_type": "One-way or return?",
    "depart_date": "Which date does it start?",
    "return_date": "Until which date, or for how many nights?",
    "nights": "How many nights are you staying?",
    "travellers": "How many people are travelling?",
}

FOOTER = "Want changes? Just say, e.g. *budget 60k* or *3 log*. Type *new trip* to start over."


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


def trip_summary(trip: Trip) -> str:
    """What we know so far, e.g. 'Delhi → Dubai · 20 Jan → 27 Jan · 2 travellers'."""
    parts = []
    if trip.wants("flights") and (trip.origin or trip.destination):
        parts.append(f"{trip.origin or '?'} → {trip.destination or '?'}")
    elif trip.destination:
        parts.append(trip.destination)  # no flights, so the origin doesn't matter
    if trip.depart_date:
        dates = f"{trip.depart_date:%d %b}"
        if trip.end_date():
            dates += f" → {trip.end_date():%d %b}"
        if trip.trip_type == "one_way":
            dates += " (one-way)"
        parts.append(dates)
    if trip.travellers:
        parts.append(f"{trip.travellers} traveller{'s' if trip.travellers > 1 else ''}")
    if trip.budget_inr:
        parts.append(f"budget {inr(trip.budget_inr)}")
    return " · ".join(parts)


def ask_for_missing(trip: Trip, missing: list[str]) -> str:
    """One message asking for every missing detail at once."""
    lines = []
    summary = trip_summary(trip)
    if summary:
        lines.append(f"Got it: {summary}")
    lines.append("To plan this I just need:")
    lines += [f"• {QUESTIONS[field]}" for field in missing]
    return "\n".join(lines)


def show_details(profile: Profile, past_trips: list, trip: Trip) -> str:
    """Everything we hold about this person, and how we know it."""
    lines = ["🔐 *What I remember about you*"]
    for name, fact in profile.facts.items():
        lines.append(f"• {FACT_LABELS[name]}: {fact.value} (you said \"{fact.said}\", {fact.on:%d %b %Y})")
    for past in past_trips:
        lines.append(f"• Demo booking {past['reference']}: {past['destination']}, {past['start_date']}")
    if trip != Trip():
        lines.append(f"• Trip we're planning: {trip_summary(trip)}")
    if len(lines) == 1:
        lines.append("Nothing yet.")
    lines += ["", "I also keep our last few messages, for up to 14 days.",
              "Type *forget me* to delete everything."]
    return "\n".join(lines)


def no_flights(trip: Trip, served_routes: list[tuple[str, str]]) -> str:
    sorry = f"Sorry, I don't have flights from {trip.origin} to {trip.destination} yet 😕"
    from_here = sorted({d for o, d in served_routes if o == trip.origin})
    if from_here:
        return f"{sorry}\nFrom {trip.origin} I can search: {', '.join(from_here)}"
    origins = sorted({o for o, _ in served_routes})
    return f"{sorry}\nI can search flights from: {', '.join(origins)}"


def show_options(trip: Trip, options: list[FlightOption]) -> str:
    lines = [f"✈️ *{trip_summary(trip)}*", ""]
    if options[0].within_budget:
        lines.append(f"Top {len(options)} options:")
    else:
        lines.append(f"Nothing fits your {inr(trip.budget_inr)} budget 😕 Closest options:")

    # Ranking weighs stops too, so the cheapest isn't always #1: label it so that's clear.
    cheapest = min(options, key=lambda o: o.total_price_inr)

    for n, option in enumerate(options, start=1):
        who = f" for {option.travellers}" if option.travellers > 1 else ""
        tag = " · 💰 cheapest" if option is cheapest and n > 1 else ""
        lines.append("")
        lines.append(f"*{n}. {inr(option.total_price_inr)}* total{who}{tag}")
        lines.append(f"Go:   {flight_line(option.outbound)}")
        if option.inbound:
            lines.append(f"Back: {flight_line(option.inbound)}")

    lines += ["", FOOTER]
    return "\n".join(lines)


def flight_line(f: Flight) -> str:
    """e.g. 'SpiceJet SG 11 · 20 Jan DEL 17:30 → DXB 19:55 · direct · 3h 55m'"""
    next_day = " (+1)" if f.arrive_time.date() > f.depart_time.date() else ""
    stops = "direct" if f.stops == 0 else f"{f.stops} stop{'s' if f.stops > 1 else ''}"
    hours, mins = divmod(f.duration_minutes, 60)
    changed = " · 🔄 new time" if f.scheduled_depart_time else ""
    return (
        f"{f.airline} {f.flight_number} · {f.depart_time:%d %b} {f.origin} {f.depart_time:%H:%M} → "
        f"{f.destination} {f.arrive_time:%H:%M}{next_day} · {stops} · {hours}h {mins:02d}m{changed}"
    )
