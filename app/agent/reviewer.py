"""Checkpoint 2: good sense. A second model asks "does this plan suit these people?"

Code can prove a total is right. It can't know that a dorm bed is wrong for a
grandmother. So this is an opinion, and it is treated like one:
- it goes to the orchestrator, never straight to the traveller
- it can't change the plan itself
- if the reviewer is down or talks nonsense, the plan (already fact-checked) still goes out
"""

import json
import logging

from pydantic import BaseModel, ValidationError

from app.agent import llm
from app.agent.prompts import REVIEWER_PROMPT
from app.models import Itinerary
from app.store import Conversation
from app.travel.planner import build_plan
from app.travel.stays import load_stays, stay_options

log = logging.getLogger(__name__)


class Review(BaseModel):
    """What the second model answers."""

    ok: bool
    problem: str = ""
    better_stay: str | None = None


class Advice(BaseModel):
    """What the orchestrator is told to do about it."""

    text: str
    may_switch: bool  # False = the fix breaks the budget, so only the traveller may choose it


def review_plan(conversation: Conversation) -> Advice | None:
    """Advice for the orchestrator if the plan doesn't suit them, otherwise None."""
    plan = conversation.plan
    # With nothing known about the people there is nothing to judge: save the time and money
    if not (plan and plan.stay and plan.trip.about_travellers) or conversation.booking:
        return None
    if conversation.reviewed == subject(plan):
        return None  # same people, same stay: already judged
    conversation.reviewed = subject(plan)

    messages = [{"role": "system", "content": REVIEWER_PROMPT},
                {"role": "user", "content": json.dumps(case_file(plan), ensure_ascii=False)}]
    try:
        review = Review.model_validate_json(llm.ask_reviewer(messages))
    except (llm.LLMUnavailable, ValidationError) as e:
        log.warning("Plan sent without a review: %s", e)
        return None

    log.info("Review: %s", review)
    if review.ok or not review.problem:
        return None
    return make_advice(conversation, review)


def make_advice(conversation: Conversation, review: Review) -> Advice:
    """The reviewer gives an opinion; code decides what it costs and who gets to decide."""
    concern = f"A reviewer says this plan may not suit them: {review.problem}"
    better = next((s for s in load_stays() if s.name == review.better_stay
                   and s.place == conversation.trip.destination), None)
    if better is None:
        return Advice(text=f"{concern} Mention it honestly in your reply.", may_switch=False)

    swapped = build_plan(conversation.trip, better.stay_id, conversation.flight_changes)
    if swapped.over_budget_inr:
        return Advice(may_switch=False, text=(
            f"{concern} {better.name} would suit them better, but the trip would then cost "
            f"₹{swapped.total_price_inr}, which is ₹{swapped.over_budget_inr} over their budget. Keep "
            "the plan. In your reply, tell them the concern and this option, and ask which they want."))
    text = f"{concern} Call choose_stay with {better.name}: it fits their budget. Then reply."
    if conversation.stay_id:  # they asked for a swap, so silently undoing it would look broken
        text += (f" They had asked for a change, so say plainly why you didn't give them "
                 f"{conversation.plan.stay.stay.name}, and that they can still have it if they want.")
    return Advice(may_switch=True, text=text)


def subject(plan: Itinerary) -> str:
    return f"{plan.trip.about_travellers} | {plan.trip.travellers} | {plan.stay.stay.stay_id}"


def case_file(plan: Itinerary) -> dict:
    """Only what the reviewer needs. It never sees the chat, so it can't be talked round."""
    def describe(option) -> dict:
        s = option.stay
        return {"name": s.name, "kind": s.kind, "rating": s.rating, "tags": s.tags,
                "total_inr": option.total_price_inr}

    others = [o for o in stay_options(plan.trip.destination, plan.trip.travellers, plan.stay.nights)
              if o.stay.stay_id != plan.stay.stay.stay_id]
    return {
        "travellers": {"count": plan.trip.travellers, "about": plan.trip.about_travellers},
        "destination": plan.trip.destination,
        "nights": plan.stay.nights,
        "budget_inr": plan.trip.budget_inr,
        "plan_total_inr": plan.total_price_inr,
        "chosen_stay": describe(plan.stay),
        "other_stays": [describe(o) for o in others],
    }
