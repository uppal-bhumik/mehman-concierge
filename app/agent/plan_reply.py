"""Writes a trip plan, a flight change, or a short list of stays, as a WhatsApp message.

Templates filled from real data, like the rest of replies.py: the LLM never
writes a price, a time or a hotel name.
"""

import re
from datetime import datetime, time, timedelta

from app.agent.replies import flight_line, inr, trip_summary
from app.language import Phrases
from app.models import Booking, Itinerary, ItineraryDay, Ride, Stay, StayOption, Trip
from app.travel.planner import is_photo_place, load_activities
from app.travel.stays import load_stays
from app.travel.visas import VisaRule, visa_rule


def show_plan(
    say: Phrases, plan: Itinerary, booking: Booking | None = None, stay_was_picked: bool = False
) -> str:
    """Total first, because that's the question people ask first. Then the details."""
    trip = plan.trip
    lines = [say("plan_title", place=say.name(trip.destination)), trip_summary(say, trip), ""]
    if plan.total_price_inr:
        total = say("plan_total", amount=inr(plan.total_price_inr))
        if trip.travellers > 1:
            total += f" · {say('each', amount=inr(plan.per_person_inr))}"
        lines.append(total)
        if trip.own_outbound or trip.own_inbound:
            lines.append(say("ticket_not_in_total"))
    if plan.over_budget_inr:
        why = "over_budget_stay" if stay_was_picked else "over_budget_lowest"
        lines.append(say(why, amount=inr(plan.over_budget_inr)))

    if plan.flights:
        to_pay = plan.flights.total_price_inr  # 0 when they already have both tickets
        lines += ["", say("flights_title", amount=inr(to_pay)) if to_pay else say("flights_title_own")]
        lines.append(say("go", flight=flight_line(say, plan.flights.outbound)))
        if plan.flights.inbound:
            lines.append(say("back", flight=flight_line(say, plan.flights.inbound)))
    if plan.stay:
        lines += ["", say("stay_title", amount=inr(plan.stay.total_price_inr)), *stay_lines(say, plan.stay)]
        if wants_veg(trip) and "pure veg" not in plan.stay.stay.tags:
            lines.append(say("not_pure_veg"))
    if plan.rides:
        lines += ["", say("rides_title", amount=inr(rides_cost(plan)))]
        lines += [ride_line(say, ride) for ride in plan.rides]
    if plan.days:
        lines += ["", say("days_title"), *(day_line(say, day, trip) for day in plan.days)]

    visa = visa_rule(trip.destination)
    if visa:
        lines += ["", visa_note(say, visa)]
    if plan.unavailable:
        lines += ["", say("gaps", gaps=", ".join(say(f"gap_{need}") for need in plan.unavailable))]
    if booking:
        lines += ["", say("demo_booking", reference=booking.reference), say("demo_note")]
    else:
        lines += ["", say("plan_footer")]
    return "\n".join(lines)


def wants_veg(trip: Trip) -> bool:
    """Said by code, not left to the model: for many families a wrong kitchen ruins the trip."""
    return bool(re.search(r"(?<!non)(?<!non[\s-])veg|\bjain\b", trip.about_travellers or "", re.IGNORECASE))


def visa_note(say: Phrases, visa: VisaRule) -> str:
    """Information only, so it always says when we checked and where to confirm."""
    checked = f"{say.date(visa.checked)} {visa.checked.year}"
    return (f"{say(f'visa_{visa.rule}', country=say.name(visa.country), days=visa.days)} "
            f"{say('visa_check', on=checked, link=visa.link)}")


def show_quote(say: Phrases, plan: Itinerary) -> str:
    """Checkpoint 3: exactly what they'd be agreeing to, and how to say yes or no."""
    lines = [say("final_price", amount=inr(plan.total_price_inr)), trip_summary(say, plan.trip), ""]
    if plan.flights:
        both = [f for f in (plan.flights.outbound, plan.flights.inbound) if f]
        numbers = [f.flight_number for f in both if not f.own_ticket]
        if numbers:
            lines.append(say("quote_flights", numbers=" + ".join(numbers),
                             amount=inr(plan.flights.total_price_inr)))
        if len(numbers) < len(both):
            lines.append(say("ticket_not_in_total"))
    if plan.stay:
        lines.append(say("quote_stay", stay=plan.stay.stay.name,
                         nights=say.count("night", plan.stay.nights),
                         amount=inr(plan.stay.total_price_inr)))
    if plan.rides:
        lines.append(say("quote_rides", rides=say.count("ride", len(plan.rides)),
                         amount=inr(rides_cost(plan))))
    lines += ["", say("quote_footer"), say("demo_note")]
    return "\n".join(lines)


def show_booking(say: Phrases, plan: Itinerary, booking: Booking) -> str:
    return "\n".join([
        say("booked", place=say.name(plan.trip.destination)),
        say("booked_reference", reference=booking.reference, amount=inr(booking.total_price_inr)),
        trip_summary(say, plan.trip),
        "",
        say("booked_footer"),
        say("demo_note"),
    ])


def show_flight_change(say: Phrases, before: Itinerary, after: Itinerary, which: str) -> str:
    """Only what moved. At an airport, nobody wants to reread the whole plan."""
    to_airport = which == "return"  # the flight home moves the drop, the other one the pickup
    flight = after.flights.inbound if to_airport else after.flights.outbound
    lines = [f"🔄 *{flight.flight_number}, {flight.origin} → {flight.destination}*"]
    lines.append(time_line(say, "leaves", flight.depart_time, flight.scheduled_depart_time))
    lines.append(time_line(say, "lands", flight.arrive_time, flight.scheduled_arrive_time))

    old = next((r for r in before.rides if r.to_airport == to_airport), None)
    new = next((r for r in after.rides if r.to_airport == to_airport), None)
    if new:
        title = (say("your_drop", airport=flight.origin) if to_airport
                 else say("your_pickup", airport=flight.destination))
        lines += ["", title, time_line(say, "cab_at", new.pickup_time, old and old.pickup_time)]
        reach = new.pickup_time + timedelta(minutes=new.option.transfer.duration_minutes)
        if after.stay and not to_airport and (reach.hour >= 22 or reach.time() < time(6, 0)):
            lines += ["", say("late_check_in", stay=after.stay.stay.name, time=f"{reach:%H:%M}")]
    lines += ["", day_change_line(say, before, after)]
    return "\n".join(lines)


def day_change_line(say: Phrases, before: Itinerary, after: Itinerary) -> str:
    """Be honest when a delay costs them a day out."""
    old, new = [d.title for d in before.days], [d.title for d in after.days]
    lost = [title for title in old if title not in new]
    back = [title for title in new if title not in old]
    if lost:
        return say("day_lost", days=say.names(lost))
    if back:
        return say("day_back", days=say.names(back))
    return say("rest_same")


def time_line(say: Phrases, key: str, now: datetime, was: datetime | None) -> str:
    """e.g. 'Leaves *23 Jan 22:35* (was 21:05)'"""
    line = say(key, now=say.when(now))
    if was is None or was == now:
        return line
    same_day = was.date() == now.date()
    return f"{line} {say('was', was=f'{was:%H:%M}' if same_day else say.when(was))}"


def show_stays(say: Phrases, trip: Trip, options: list[StayOption]) -> str:
    """They only asked for a hotel, so give them a choice instead of a full plan."""
    lines = [f"🏨 *{trip_summary(say, trip)}*", ""]
    if not options[0].within_budget:
        lines.append(say("over_options", amount=inr(trip.budget_inr)))
    else:
        lines.append(say("top_stays", n=len(options)) if len(options) > 1 else say("one_stay"))
    for n, option in enumerate(options, start=1):
        lines += ["", say("option", n=n, amount=inr(option.total_price_inr)), *stay_lines(say, option)]
    if trip.needs == ["stay"]:
        lines += ["", say("stays_footer_whole_trip")]
    else:
        lines += ["", say("stays_footer_use", stay=options[0].stay.name)]
    return "\n".join(lines)


def show_place(say: Phrases, place: str, stay: Stay | None = None) -> str:
    """A first taste of a place from a photo: where to stay and what to do. No dates yet, so
    prices are per night."""
    stays = [stay] if stay else sorted((s for s in load_stays() if s.place == place),
                                       key=lambda s: -s.rating)[:3]
    lines = [say("place_stays")]
    lines += [f"• {s.name}, {say.name(s.area)} · {say.name(s.kind)} · ⭐ {s.rating} · "
              f"{say('per_night', amount=inr(s.price_per_night_inr))}" for s in stays]
    lines += ["", say("place_ideas")]
    lines += [f"• {say.name(day['title'])}: {say.names(day['activities'])}"
              for day in load_activities()[place]["days"][:3]]
    return "\n".join(lines)


def stay_lines(say: Phrases, option: StayOption) -> list[str]:
    stay = option.stay
    unit = "bed" if stay.kind == "hostel" else "room"  # a hostel sells beds in a shared room
    return [
        f"{stay.name}, {say.name(stay.area)} · {say.name(stay.kind)} · ⭐ {stay.rating}",
        f"{say.count(unit, option.rooms)} × {say.count('night', option.nights)} × "
        f"{inr(stay.price_per_night_inr)}",
    ]


def ride_line(say: Phrases, ride: Ride) -> str:
    t = ride.option.transfer
    vehicle = say.name(t.vehicle)
    cars = f"{ride.option.vehicles} × {vehicle}" if ride.option.vehicles > 1 else vehicle
    direction = "drop" if ride.to_airport else "pickup"
    if ride.pickup_time:
        where = say(direction, when=say.when(ride.pickup_time), airport=t.airport)
    else:
        where = say(f"{direction}_untimed", airport=t.airport)
    return f"{where} · {cars} · {say('minutes', n=t.duration_minutes)}"


def rides_cost(plan: Itinerary) -> int:
    return sum(ride.option.total_price_inr for ride in plan.rides)


def day_line(say: Phrases, day: ItineraryDay, trip: Trip | None = None) -> str:
    things = ", ".join(("📍 " if trip and is_photo_place(trip, a) else "") + say.name(a)
                       for a in day.activities)
    if day.leave_at:
        things += f", {say('leave_for_airport', time=f'{day.leave_at:%H:%M}')}"
    return f"*{say.date(day.day)}* {say.name(day.title)}: {things}"


def not_covered(say: Phrases, place: str, places: list[str]) -> str:
    return say("not_covered", place=place, places=say.names(places))
