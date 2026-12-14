"""One trip for several people: dates that work, a shared stay, and who pays what.

Friends rarely start in the same city, so each city gets its own flights and cab, and only
the stay is shared. Every piece comes from the normal planner; this file decides how the
pieces fit together. No LLM here, like everywhere prices are made.
"""

from datetime import date, timedelta
from math import inf

from app.models import FlightOption, Group, GroupPlan, Itinerary, Part, StayOption, Trip
from app.travel.flights import rank_flights
from app.travel.planner import arrival_day, build_plan, find_gaps, rides_for
from app.travel.stays import stay_options

MOST_PEOPLE = 9  # what one flight search can hold
MAX_SHIFT = 7  # days we may move the trip from what the organiser had in mind


def find_dates(group: Group, today: date) -> list[date]:
    """Start dates, best first: the fewest people left out, then closest to the original idea."""
    starts = [group.start + timedelta(days=n) for n in range(-MAX_SHIFT, MAX_SHIFT + 1)]

    def badness(start: date) -> tuple:
        end = start + timedelta(days=group.nights)
        left_out = [m for m in group.members.values() if m.clashes(start, end)]
        days_lost = sum(len(m.clashes(start, end)) for m in left_out)
        return sum(m.people for m in left_out), days_lost, abs((start - group.start).days), start

    return sorted((s for s in starts if s > today), key=badness)


def make_options(group: Group, today: date) -> list[GroupPlan]:
    """Two or three real choices to vote on: another stay, and other dates if there is a clash."""
    dates = find_dates(group, today)
    if not dates:
        return []
    first = plans_for(group, dates[0])
    options = first[:2]

    end = dates[0] + timedelta(days=group.nights)
    moved = dates[0] != group.start
    someone_left_out = any(m.clashes(dates[0], end) for m in group.members.values())
    if len(dates) > 1 and (moved or someone_left_out):  # if the idea suits everyone, don't reopen it
        options += plans_for(group, dates[1])[:1]
    return options


def plans_for(group: Group, start: date) -> list[GroupPlan]:
    """Every stay as a full plan for these dates, best for this group first."""
    end = start + timedelta(days=group.nights)
    cheap = [False, True]  # try good flights first; the cheapest ones only if money is tight
    ranked: list[GroupPlan] = []
    for cheapest in cheap:
        parts = travel_parts(group, start, end, cheapest)
        first_night = min((arrival_day(p.plan.trip, p.plan.flights) for p in parts), default=start)
        stays = stay_options(group.destination, group.headcount(), (end - first_night).days)
        if any(m.private_room for m in group.members.values()):
            stays = [s for s in stays if s.stay.kind != "hostel"] or stays
        plans = [put_together(group, start, end, first_night, parts, s) for s in stays]
        ranked = sorted(plans, key=lambda p: rank(group, p))
        if ranked and not over_budget(group, ranked[0]):
            break
    return ranked


def rank(group: Group, plan: GroupPlan) -> tuple:
    """Lower is better: nobody over budget, then what people asked for, then the rating."""
    stay = plan.stay.stay.stay
    over = over_budget(group, plan)
    wishes = sum(m.people for m in group.members.values() for like in m.likes if like in stay.tags)
    if over:
        return len(over), plan.total_price_inr, 0, 0
    return 0, -wishes, -stay.rating, plan.total_price_inr


def over_budget(group: Group, plan: GroupPlan) -> dict[str, int]:
    """user id -> rupees above their own budget, for those above it."""
    over = {uid: plan.shares[uid] - (m.budget_inr or inf) for uid, m in group.members.items()}
    return {uid: amount for uid, amount in over.items() if amount > 0}


# ---------- putting one plan together ----------


def travel_parts(group: Group, start: date, end: date, cheapest: bool) -> list[Part]:
    by_city: dict[str, list[str]] = {}
    for uid in group.members:
        by_city.setdefault(group.city_of(uid), []).append(uid)

    parts = []
    for city, members in by_city.items():
        if city == group.destination:
            continue  # they already live there
        trip = Trip(needs=["flights", "transfers"], origin=city, destination=group.destination,
                    depart_date=start, return_date=end, trip_type="round_trip",
                    travellers=sum(group.members[uid].people for uid in members))
        flights: list[FlightOption] = rank_flights(trip)
        pick = min(flights, key=lambda f: f.total_price_inr) if flights and cheapest else next(iter(flights), None)
        plan = Itinerary(trip=trip, flights=pick, rides=rides_for(trip, pick))
        plan.unavailable = find_gaps(plan)
        parts.append(Part(city=city, members=members, plan=plan))
    return parts


def put_together(
    group: Group, start: date, end: date, first_night: date, parts: list[Part], stay: StayOption
) -> GroupPlan:
    shared = build_plan(
        Trip(needs=["stay", "itinerary"], destination=group.destination, depart_date=first_night,
             return_date=end, travellers=group.headcount()),
        stay_id=stay.stay.stay_id,
    )
    return GroupPlan(start=start, end=end, parts=parts, stay=shared, shares=split_cost(group, parts, shared))


def split_cost(group: Group, parts: list[Part], shared: Itinerary) -> dict[str, int]:
    """Your own flights and cab, plus an equal part of the stay per person."""
    shares = dict.fromkeys(group.members, 0)
    bills = [(part.plan.total_price_inr, part.members) for part in parts]
    bills.append((shared.total_price_inr, list(group.members)))
    for amount, members in bills:
        people = sum(group.members[uid].people for uid in members)
        paid = 0
        for uid in members:
            share = amount * group.members[uid].people // people
            shares[uid] += share
            paid += share
        # 100 rupees between 3 leaves 1 over: hand out the last rupees, so the split adds up exactly
        for uid in members[: amount - paid]:
            shares[uid] += 1
    return shares
