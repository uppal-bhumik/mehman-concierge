"""The agent loop: the model picks tools, code runs them, and checks guard the exit.

    message -> model -> tools -> ... -> reply -> facts check -> good-sense check -> traveller
                 ^                                    |                 |
                 +--- "this number is wrong" ---------+                 |
                 +--- "a dorm is wrong for a grandmother" --------------+
"""

import json
import logging
from datetime import date

from app.agent.checks import check_reply
from app.agent.llm import ask_llm
from app.agent.group_tools import GROUP_TOOLS, GroupToolbox, group_context
from app.agent.prompts import CONTEXT, GROUP_CONTEXT, GROUP_PROMPT, SYSTEM_PROMPT
from app.agent.reviewer import review_plan
from app.agent.tools import TOOLS, Toolbox, describe_plan
from app.language import phrases
from app.store import Conversation, MemoryStore, Profile
from app.uploads.reader import Reading

log = logging.getLogger(__name__)

MAX_ROUNDS = 9  # a confused model must not loop (and cost money) forever. With 6, a few searches
# and a reviewer's objection left no round to explain the result
MAX_REJECTIONS = 2  # chances to fix a reply that failed the facts check


def run_agent(
    conversation: Conversation,
    text: str,
    today: date | None = None,
    profile: Profile | None = None,
    past_trips: list = [],
    upload: Reading | None = None,
    store: MemoryStore | None = None,
    user_id: str = "",
) -> str:
    """Handle one message. Updates `conversation` and `profile`, and returns the reply.

    An upload is put into the trip by code first. The model is only needed if they also wrote
    something, or if we know who is travelling and the plan needs a good-sense check.
    """
    today = today or date.today()
    profile = profile if profile is not None else Profile()
    in_group = conversation.group_code is not None
    kind, tools = (GroupToolbox, GROUP_TOOLS) if in_group else (Toolbox, TOOLS)
    toolbox = kind(conversation, profile, text, today, store, user_id)
    said = text  # what goes into the chat history
    if upload:
        result = toolbox.open_upload(upload)
        said = f"{'(sent a flight ticket)' if upload.kind == 'flight_ticket' else '(sent a photo)'} {text}".strip()
        if not text and not (conversation.plan and conversation.trip.about_travellers):
            conversation.remember(said, "", toolbox.shown)
            return compose(toolbox, "")
        text = (f"{said}\n[SYSTEM, not the traveller] We have already read their file and used it: "
                f"{json.dumps(result, ensure_ascii=False)}. Don't repeat the details. Only record what "
                "their own words add, if anything, then reply.")
    if in_group:
        prompt = GROUP_PROMPT
        context = GROUP_CONTEXT.format(
            today=f"{today.isoformat()} ({today:%A})", language=toolbox.say.for_model,
            group=group_context(store.get_group(conversation.group_code), user_id))
    else:
        prompt, context = SYSTEM_PROMPT, describe_state(conversation, today, profile, past_trips)
    messages = [
        {"role": "system", "content": prompt + "\n" + context},
        *conversation.history,
        {"role": "user", "content": text},
    ]
    # Everything the model may quote numbers from. Grows with each tool result. Our own older
    # replies are left out: they can hold a total that is no longer true.
    said_by_user = [turn["content"] for turn in conversation.history if turn["role"] == "user"]
    facts = [context, text, *said_by_user]
    rejections = 0
    reviewed = False

    for round_number in range(1, MAX_ROUNDS + 1):
        answer = ask_llm(messages, tools)
        # Send it back whole: Gemini attaches a signature to tool calls and wants it returned
        messages.append(answer.model_dump(exclude_none=True))

        message = None if answer.tool_calls else (answer.content or "")
        failed = False
        for call in answer.tool_calls or []:
            if call.function.name == "reply":
                message = read_reply(call.function.arguments)
                result = {"ok": True}
            else:
                result = toolbox.run(call.function.name, call.function.arguments)
                failed = failed or "error" in result
                facts.append(json.dumps(result, ensure_ascii=False))
                log.info("Tool %s%s", call.function.name, " failed" if "error" in result else "")
                log.debug("  %s -> %s", call.function.arguments, result)  # personal details: debug only
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result, ensure_ascii=False)})

        if message is None or failed:
            continue  # it wants to see the results first, or must react to an error
        if any(call.function.name == "search_stays" for call in answer.tool_calls or []):
            # It wrote the reply in the same breath as the search, so without seeing the results
            messages.append({"role": "user", "content": "[SYSTEM CHECK, not the traveller] Reply not "
                             "sent yet. Read the stays you found, call choose_stay if they asked for "
                             "a swap, then reply."})
            continue

        problems = check_reply(message, "\n".join(facts), changed=toolbox.changed_anything(),
                               booked=conversation.booking is not None and not in_group,
                               language=toolbox.say)
        if not problems and not reviewed and toolbox.shown == "the plan":
            reviewed = True  # one opinion per message: advice, not an endless debate
            advice = review_plan(conversation)
            if advice:
                toolbox.stay_locked = not advice.may_switch
                facts.append(advice.text)
                messages.append({"role": "user",
                                 "content": f"[SYSTEM CHECK, not the traveller] {advice.text}"})
                continue
        if not problems:
            log.info("Replied after %d LLM call(s)", round_number)
            conversation.remember(said, message, toolbox.shown)
            return compose(toolbox, message)

        log.warning("Reply rejected: %s", problems)
        rejections += 1
        if rejections > MAX_REJECTIONS:
            break
        messages.append({"role": "user", "content": "[SYSTEM CHECK, not the traveller] Reply not "
                         f"sent: {'; '.join(problems)}. Fix it and call reply again."})

    # Out of chances. The card comes from our data, so it is safe without the model's words.
    conversation.remember(said, "", toolbox.shown)
    return compose(toolbox, "")


def describe_state(conversation: Conversation, today: date, profile: Profile, past_trips: list) -> str:
    plan = describe_plan(conversation.plan) if conversation.plan else None
    return CONTEXT.format(
        today=f"{today.isoformat()} ({today:%A})",
        trip=conversation.trip.model_dump_json(exclude_none=True),
        plan=json.dumps(plan, ensure_ascii=False) if plan else "none yet",
        shown=conversation.last_shown,
        ticket=describe_ticket(conversation.ticket),
        photo=describe_guess(conversation),
        booking=describe_booking(conversation),
        language=phrases(profile.language).for_model,
        person=json.dumps({name: fact.value for name, fact in profile.facts.items()},
                          ensure_ascii=False) if profile.facts else "nothing yet",
        past=", ".join(f"{t['destination']} ({t['start_date']})" for t in past_trips) or "none",
    )


def describe_ticket(ticket: Reading | None) -> str:
    """As read, so the model can see which detail they are correcting. Without the PNR: with
    a surname it opens someone's booking, and the model has no use for it."""
    if ticket is None:
        return "none sent"
    return json.dumps([f.model_dump(exclude_none=True) for f in ticket.flights], ensure_ascii=False)


def describe_guess(conversation: Conversation) -> str:
    """A clear yes is read by code. This is for every other way of agreeing."""
    place = conversation.guess
    if place is None:
        return "nothing waiting for an answer"
    return (f"we just asked if it shows {place.name or place.region}, {place.region or place.country}. If this "
            "message agrees in any words, you must call update_trip with that destination. If it "
            "doesn't answer, record what they say and ask about the photo again")


def describe_booking(conversation: Conversation) -> str:
    if conversation.booking:
        return f"booked (demo), reference {conversation.booking.reference}"
    return "final price shown, waiting for their YES" if conversation.quote else "nothing booked"


def read_reply(arguments: str) -> str:
    try:
        return str(json.loads(arguments).get("message", "")).strip()
    except (json.JSONDecodeError, AttributeError):
        return ""


def compose(toolbox: Toolbox, message: str) -> str:
    """The model's friendly line on top, our facts below, both in the traveller's language."""
    parts = [part for part in (message.strip(), toolbox.card) if part]
    return "\n\n".join(parts) or toolbox.say("cant_understand")
