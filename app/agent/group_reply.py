"""Messages about a group trip. Templates filled from real data, like plan_reply.py.

Each one is written for one person (`me`): in their language, with their own share and their
own budget. Other people's budgets are never mentioned.
"""

from app.agent.plan_reply import day_line, ride_line, stay_lines, visa_note
from app.agent.replies import flight_line, inr
from app.language import Phrases
from app.models import Group, GroupPlan, Member, Part
from app.travel.group_planner import over_budget
from app.travel.visas import visa_rule


def label(say: Phrases, group: Group, user_id: str) -> str:
    """Their name, or 'Traveller 2' if WhatsApp didn't give us one."""
    member = group.members[user_id]
    return member.name or say("member_n", n=list(group.members).index(user_id) + 1)


def title(say: Phrases, group: Group) -> str:
    parts = [f"👥 *{say.name(group.destination or '?')}*"]
    if group.start:
        parts.append(say.date(group.start))
    if group.nights:
        parts.append(say.count("night", group.nights))
    return " · ".join([*parts, group.code])


def short_title(say: Phrases, group: Group) -> str:
    """Without the organiser's dates: the options have their own."""
    return f"👥 *{say.name(group.destination)}* · {group.code}"


def show_created(say: Phrases, group: Group, me: str) -> str:
    """The code stands alone on its line, so it is easy to forward."""
    lines = [say("group_created"), "", f"JOIN {group.code}", "", say("group_privacy")]
    return "\n".join([*lines, "", what_next(say, group, me)])


def show_joined(say: Phrases, group: Group, me: str) -> str:
    joined = (say("group_joined", name=label(say, group, group.organiser)) if me != group.organiser
              else title(say, group))
    lines = [joined, title(say, group)] if me != group.organiser else [joined]
    if not group.members[me].answered:
        lines += ["", say("group_tell_me"), "", say("group_privacy")]
    if group.options:
        lines += ["", show_decision(say, group, me) if group.chosen else show_vote(say, group, me)]
    return "\n".join(lines)


def show_group(say: Phrases, group: Group, me: str) -> str:
    """Who is in, when they can come, and what is still needed."""
    lines = [title(say, group), "", say("group_who")]
    for user_id, member in group.members.items():
        city = group.city_of(user_id)
        where = f" ({say.name(city)})" if city else ""
        more = f" +{member.people - 1}" if member.people > 1 else ""
        lines.append(f"• {label(say, group, user_id)}{more}{where}: {when(say, member)}")
    if group.chosen:
        return "\n".join([*lines, "", show_decision(say, group, me)])
    if group.options:
        return "\n".join([*lines, "", show_vote(say, group, me, named=True)])
    return "\n".join([*lines, "", what_next(say, group, me)])


def when(say: Phrases, member: Member) -> str:
    if not member.answered:
        return say("group_no_details")
    parts = []
    if member.free_from:
        parts.append(say("group_free_from", day=say.date(member.free_from)))
    if member.free_until:
        parts.append(say("group_free_until", day=say.date(member.free_until)))
    if member.cant_come:
        parts.append(say("group_cant_come", days=", ".join(map(say.date, member.cant_come))))
    return ", ".join(parts) or say("group_any_date")


def what_next(say: Phrases, group: Group, me: str) -> str:
    missing = group.missing_fields()
    if missing and me == group.organiser:
        return "\n".join([say("just_need"), *(f"• {say('ask_' + field)}" for field in missing)])
    if missing:
        return say("group_wait_organiser", name=label(say, group, group.organiser))
    return say("group_hint") if len(group.members) > 1 else say("group_need_more")


# ---------- the vote ----------


def show_vote(say: Phrases, group: Group, me: str, named: bool = False) -> str:
    """`named` = the message above it already says which group this is."""
    lines = [say("vote_title")] if named else [say("vote_title"), short_title(say, group)]
    for number, plan in enumerate(group.options, start=1):
        lines += ["", option_line(say, number, plan), share_line(say, group, plan, me)]
        lines += clash_lines(say, group, plan)
        over = over_budget(group, plan)
        if me in over:
            lines.append(say("vote_over_you", amount=inr(over.pop(me))))
        if over and len(group.members) > 2:  # between two people, "someone else" is a name
            lines.append(say("vote_over_others", n=len(over)))
        lines += gap_lines(say, plan, me)
    return "\n".join([*lines, "", say("vote_footer")])


def option_line(say: Phrases, number: int, plan: GroupPlan) -> str:
    stay = plan.stay.stay.stay
    return (f"*{number}. {dates(say, plan)}* · {stay.name}, {say.name(stay.area)} · "
            f"{say.name(stay.kind)} · ⭐ {stay.rating}")


def dates(say: Phrases, plan: GroupPlan) -> str:
    return f"{say.date(plan.start)} → {say.date(plan.end)}"


def share_line(say: Phrases, group: Group, plan: GroupPlan, me: str) -> str:
    people = group.members[me].people
    line = say("your_share", amount=inr(plan.shares[me]))
    return f"{line} ({say.count('traveller', people)})" if people > 1 else line


def clash_lines(say: Phrases, group: Group, plan: GroupPlan) -> list[str]:
    """Named on purpose: "Rahul can't come on the 20th" is what the group must solve."""
    clashes = {uid: m.clashes(plan.start, plan.end) for uid, m in group.members.items()}
    return [say("vote_clash", name=label(say, group, uid), days=", ".join(map(say.date, days)))
            for uid, days in clashes.items() if days]


def my_part(plan: GroupPlan, me: str) -> Part | None:
    return next((part for part in plan.parts if me in part.members), None)


def gap_lines(say: Phrases, plan: GroupPlan, me: str) -> list[str]:
    part = my_part(plan, me)
    gaps = part.plan.unavailable if part else []
    return [say("gaps", gaps=", ".join(say(f"gap_{need}") for need in gaps))] if gaps else []


# ---------- the decision ----------


def show_decision(say: Phrases, group: Group, me: str) -> str:
    """The chosen plan with this person's own flights, and what everyone pays."""
    plan = group.options[group.chosen - 1]
    lines = [say("group_decided"), f"👥 *{say.name(group.destination)}* · {dates(say, plan)} · {group.code}"]
    lines += clash_lines(say, group, plan)

    part = my_part(plan, me)
    if part and part.plan.flights:
        flights = part.plan.flights
        lines += ["", say("your_flights"), say("go", flight=flight_line(say, flights.outbound))]
        if flights.inbound:
            lines.append(say("back", flight=flight_line(say, flights.inbound)))
    if part:
        lines += [ride_line(say, ride) for ride in part.plan.rides]
    lines += gap_lines(say, plan, me)
    lines += ["", say("stay_title", amount=inr(plan.stay.stay.total_price_inr)), *stay_lines(say, plan.stay.stay)]
    lines += ["", say("days_title"), *(day_line(say, day) for day in plan.stay.days)]

    lines += ["", say("group_split")]
    for user_id, share in plan.shares.items():
        people = group.members[user_id].people
        lines.append(f"• {label(say, group, user_id)}: {inr(share)}"
                     + (f" ({say.count('traveller', people)})" if people > 1 else ""))
    lines.append(say("plan_total", amount=inr(plan.total_price_inr)))

    visa = visa_rule(group.destination)
    if visa:
        lines += ["", visa_note(say, visa)]
    return "\n".join([*lines, "", say("group_decided_footer")])
