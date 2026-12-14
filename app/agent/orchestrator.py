"""The agent loop: the model picks tools, code runs them, and checks guard the exit.

    message -> model -> tools -> ... -> reply -> facts check -> good-sense check -> traveller
                 ^                                    |                 |
                 +--- "this number is wrong" ---------+                 |
                 +--- "a dorm is wrong for a grandmother" --------------+
"""

import json
import logging
from datetime import date

from app.agent import replies
from app.agent.checks import check_reply
from app.agent.llm import ask_llm
from app.agent.prompts import CONTEXT, SYSTEM_PROMPT
from app.agent.reviewer import review_plan
from app.agent.tools import TOOLS, Toolbox, describe_plan
from app.store import Conversation, Profile

log = logging.getLogger(__name__)

MAX_ROUNDS = 6  # a confused model must not loop (and cost money) forever
MAX_REJECTIONS = 2  # chances to fix a reply that failed the facts check


def run_agent(
    conversation: Conversation,
    text: str,
    today: date | None = None,
    profile: Profile | None = None,
    past_trips: list = [],
) -> str:
    """Handle one message. Updates `conversation` and `profile`, and returns the reply."""
    today = today or date.today()
    profile = profile if profile is not None else Profile()
    context = describe_state(conversation, today, profile, past_trips)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT + "\n" + context},
        *conversation.history,
        {"role": "user", "content": text},
    ]
    # Everything the model may quote numbers from. Grows with each tool result. Our own older
    # replies are left out: they can hold a total that is no longer true.
    said_by_user = [turn["content"] for turn in conversation.history if turn["role"] == "user"]
    facts = [context, text, *said_by_user]
    toolbox = Toolbox(conversation, profile, text, today)
    rejections = 0
    reviewed = False

    for round_number in range(1, MAX_ROUNDS + 1):
        answer = ask_llm(messages, TOOLS)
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

        problems = check_reply(message, "\n".join(facts), changed=toolbox.changed_anything(),
                               booked=conversation.booking is not None)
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
            conversation.remember(text, message, toolbox.shown)
            return compose(message, toolbox.card)

        log.warning("Reply rejected: %s", problems)
        rejections += 1
        if rejections > MAX_REJECTIONS:
            break
        messages.append({"role": "user", "content": "[SYSTEM CHECK, not the traveller] Reply not "
                         f"sent: {'; '.join(problems)}. Fix it and call reply again."})

    # Out of chances. The card comes from our data, so it is safe without the model's words.
    conversation.remember(text, "", toolbox.shown)
    return toolbox.card or replies.CANT_UNDERSTAND


def describe_state(conversation: Conversation, today: date, profile: Profile, past_trips: list) -> str:
    plan = describe_plan(conversation.plan) if conversation.plan else None
    return CONTEXT.format(
        today=f"{today.isoformat()} ({today:%A})",
        trip=conversation.trip.model_dump_json(exclude_none=True),
        plan=json.dumps(plan, ensure_ascii=False) if plan else "none yet",
        shown=conversation.last_shown,
        booking=describe_booking(conversation),
        person=json.dumps({name: fact.value for name, fact in profile.facts.items()},
                          ensure_ascii=False) if profile.facts else "nothing yet",
        past=", ".join(f"{t['destination']} ({t['start_date']})" for t in past_trips) or "none",
    )


def describe_booking(conversation: Conversation) -> str:
    if conversation.booking:
        return f"booked (demo), reference {conversation.booking.reference}"
    return "final price shown, waiting for their YES" if conversation.quote else "nothing booked"


def read_reply(arguments: str) -> str:
    try:
        return str(json.loads(arguments).get("message", "")).strip()
    except (json.JSONDecodeError, AttributeError):
        return ""


def compose(message: str, card: str | None) -> str:
    """The model's friendly line on top, our facts below."""
    return "\n\n".join(part for part in (message.strip(), card) if part) or replies.CANT_UNDERSTAND
