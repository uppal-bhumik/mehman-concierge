"""Writes a trip plan, a flight change, or a short list of stays, as a WhatsApp message.

Templates filled from real data, like the rest of replies.py: the LLM never
writes a price, a time or a hotel name.
"""

from datetime import datetime, time, timedelta

from app.agent.replies import flight_line, inr, trip_summary
from app.models import Booking, Itinerary, Ride, StayOption, Trip

FOOTER = (
    "Happy with it? Say *book karo*. Want changes? Just say, e.g. *budget 90k*, *4 nights* or "
    "*flight nahi chahiye*. Type *new trip* to start over."
)

DEMO_NOTE = "🧪 Demo: no real tickets or rooms are booked, and nothing is charged."

GAP_NAMES = {
    "flights": "flights on this route",
    "stay": "stays here",
    "transfers": "airport rides",
    "itinerary": "a day-by-day plan",
}


def show_plan(
    plan: Itinerary, booking: Booking | None = None, stay_was_picked: bool = False
) -> str:
    """Total first, because that's the question people ask first. Then the details."""
    trip = plan.trip
    lines = [f"🧳 *Your {trip.destination} plan*", trip_summary(trip), ""]
    if plan.total_price_inr:
        each = f" · {inr(plan.per_person_inr)} each" if trip.travellers > 1 else ""
        lines.append(f"*{inr(plan.total_price_inr)} total*{each}")
    if plan.over_budget_inr:
        why = "with this stay" if stay_was_picked else "This is the lowest I could find"
        joiner = " " if stay_was_picked else ". "
        lines.append(f"⚠️ {inr(plan.over_budget_inr)} over your budget{joiner}{why}.")

    if plan.flights:
        lines += ["", f"✈️ *Flights* · {inr(plan.flights.total_price_inr)}"]
        lines.append(f"Go: {flight_line(plan.flights.outbound)}")
        if plan.flights.inbound:
            lines.append(f"Back: {flight_line(plan.flights.inbound)}")
    if plan.stay:
        lines += ["", f"🏨 *Stay* · {inr(plan.stay.total_price_inr)}", *stay_lines(plan.stay)]
    if plan.rides:
        cost = sum(ride.option.total_price_inr for ride in plan.rides)
        lines += ["", f"🚕 *Airport rides* · {inr(cost)}"]
        lines += [ride_line(ride) for ride in plan.rides]
    if plan.days:
        lines += ["", "🗓️ *Day by day*"]
        lines += [f"*{d.day:%d %b}* {d.title}: {', '.join(d.activities)}" for d in plan.days]

    if plan.unavailable:
        gaps = " or ".join(GAP_NAMES[need] for need in plan.unavailable)
        lines += ["", f"ℹ️ I don't have {gaps} yet, so that's not in the total."]
    if booking:
        lines += ["", f"✅ Demo booking *{booking.reference}*", DEMO_NOTE]
    else:
        lines += ["", FOOTER]
    return "\n".join(lines)


def show_quote(plan: Itinerary) -> str:
    """Checkpoint 3: exactly what they'd be agreeing to, and how to say yes or no."""
    lines = [f"🧾 *Final price: {inr(plan.total_price_inr)}*", trip_summary(plan.trip), ""]
    if plan.flights:
        numbers = [f.flight_number for f in (plan.flights.outbound, plan.flights.inbound) if f]
        lines.append(f"✈️ Flights {' and '.join(numbers)}: {inr(plan.flights.total_price_inr)}")
    if plan.stay:
        lines.append(f"🏨 {plan.stay.stay.name}, {count(plan.stay.nights, 'night')}: "
                     f"{inr(plan.stay.total_price_inr)}")
    if plan.rides:
        cost = sum(ride.option.total_price_inr for ride in plan.rides)
        lines.append(f"🚕 {count(len(plan.rides), 'airport ride')}: {inr(cost)}")
    lines += ["", "Reply *YES* to book, or *NO* to keep changing it.", DEMO_NOTE]
    return "\n".join(lines)


def show_booking(plan: Itinerary, booking: Booking) -> str:
    return "\n".join([
        f"✅ *Your {plan.trip.destination} trip is booked (demo)*",
        f"Reference *{booking.reference}* · {inr(booking.total_price_inr)}",
        trip_summary(plan.trip),
        "",
        "If a flight time changes, tell me and I'll move your airport ride. "
        "Say *plan dikhao* any time.",
        DEMO_NOTE,
    ])


def show_flight_change(before: Itinerary, after: Itinerary, which: str) -> str:
    """Only what moved. At an airport, nobody wants to reread the whole plan."""
    to_airport = which == "return"  # the flight home moves the drop, the other one the pickup
    flight = after.flights.inbound if to_airport else after.flights.outbound
    lines = [f"🔄 *{flight.flight_number}, {flight.origin} → {flight.destination}*"]
    lines.append(time_line("Leaves", flight.depart_time, flight.scheduled_depart_time))
    lines.append(time_line("Lands", flight.arrive_time, flight.scheduled_arrive_time))

    old = next((r for r in before.rides if r.to_airport == to_airport), None)
    new = next((r for r in after.rides if r.to_airport == to_airport), None)
    if new:
        where = f"drop to {flight.origin}" if to_airport else f"pickup from {flight.destination}"
        lines += ["", f"🚕 *Your {where}*", time_line("Cab at", new.pickup_time, old and old.pickup_time)]
        reach = new.pickup_time + timedelta(minutes=new.option.transfer.duration_minutes)
        if after.stay and not to_airport and (reach.hour >= 22 or reach.time() < time(6, 0)):
            lines += ["", f"🏨 You'll reach {after.stay.stay.name} around {reach:%H:%M}. "
                          "Let them know you'll check in late."]
    lines += ["", day_change_line(before, after)]
    return "\n".join(lines)


def day_change_line(before: Itinerary, after: Itinerary) -> str:
    """Be honest when a delay costs them a day out."""
    old, new = [d.title for d in before.days], [d.title for d in after.days]
    lost = [title for title in old if title not in new]
    back = [title for title in new if title not in old]
    if lost:
        return f"🗓️ This leaves no time for *{', '.join(lost)}*. Say *plan dikhao* for the new days."
    if back:
        return f"🗓️ There's time for *{', '.join(back)}* again. Say *plan dikhao* for the new days."
    return "The rest of your plan is the same. Say *plan dikhao* to see it all."


def time_line(label: str, now: datetime, was: datetime | None) -> str:
    """e.g. 'Leaves *23 Jan 22:35* (was 21:05)'"""
    if was is None or was == now:
        return f"{label} *{now:%d %b %H:%M}*"
    same_day = was.date() == now.date()
    return f"{label} *{now:%d %b %H:%M}* (was {was:{'%H:%M' if same_day else '%d %b %H:%M'}})"


def show_stays(trip: Trip, options: list[StayOption]) -> str:
    """They only asked for a hotel, so give them a choice instead of a full plan."""
    lines = [f"🏨 *{trip_summary(trip)}*", ""]
    if options[0].within_budget:
        lines.append(f"Top {len(options)} stays:" if len(options) > 1 else "I found one:")
    else:
        lines.append(f"Nothing fits your {inr(trip.budget_inr)} budget 😕 Closest options:")
    for n, option in enumerate(options, start=1):
        lines += ["", f"*{n}. {inr(option.total_price_inr)}* total", *stay_lines(option)]
    if trip.needs == ["stay"]:
        lines += ["", "Want the whole trip planned? Just say *poora trip plan karo*."]
    else:
        lines += ["", f"To use one in your plan, say e.g. *{options[0].stay.name} rakho*."]
    return "\n".join(lines)


def stay_lines(option: StayOption) -> list[str]:
    stay = option.stay
    unit = "bed" if stay.kind == "hostel" else "room"  # a hostel sells beds in a shared room
    return [
        f"{stay.name}, {stay.area} · {stay.kind} · ⭐ {stay.rating}",
        f"{count(option.rooms, unit)} × {count(option.nights, 'night')} × {inr(stay.price_per_night_inr)}",
    ]


def ride_line(ride: Ride) -> str:
    t = ride.option.transfer
    cars = f"{ride.option.vehicles} × {t.vehicle}" if ride.option.vehicles > 1 else t.vehicle
    when = f" {ride.pickup_time:%d %b %H:%M}" if ride.pickup_time else ""
    direction = f"Drop{when} to {t.airport}" if ride.to_airport else f"Pickup{when} from {t.airport}"
    return f"{direction} · {cars} · {t.duration_minutes} min"


def count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def not_covered(place: str, places: list[str]) -> str:
    return f"I don't cover {place} yet 😕\nI can plan trips to: {', '.join(places)}"
