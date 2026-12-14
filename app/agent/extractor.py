"""Turns a user message into an updated Trip using the LLM.

Flow:  message + what we know  ->  LLM  ->  JSON text  ->  TripUpdate (validated)
                                              ^                 |
                                              +-- retry once ---+  if validation fails
"""

from datetime import date
from functools import lru_cache

from openai import APIError, OpenAI
from pydantic import ValidationError

from app.agent.prompts import EXTRACTION_SYSTEM_PROMPT, RETRY_PROMPT
from app.config import get_settings
from app.models import Trip, TripUpdate

MAX_ATTEMPTS = 2  # first try + one self-correction


class ExtractionError(Exception):
    """The LLM could not produce a valid TripUpdate."""


class LLMUnavailable(Exception):
    """The LLM never answered: rate limit, network, quota. Not the user's fault."""


@lru_cache
def get_client() -> OpenAI:
    settings = get_settings()
    return OpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url)


def extract_trip(
    message: str,
    known: Trip | None = None,
    today: date | None = None,
) -> Trip:
    """Read one user message and return the updated trip.

    `known` is what earlier messages told us; `today` can be fixed in tests.
    """
    known = known or Trip()
    today = today or date.today()

    system = EXTRACTION_SYSTEM_PROMPT.format(
        today=f"{today.isoformat()} ({today:%A})",
        known=known.model_dump_json(indent=2),
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": message},
    ]

    for _ in range(MAX_ATTEMPTS):
        reply = _ask_llm(messages)
        try:
            update = TripUpdate.model_validate_json(_strip_code_fence(reply))
        except ValidationError as e:
            # Show the LLM its own answer and what was wrong, then let it try again.
            messages.append({"role": "assistant", "content": reply})
            messages.append({"role": "user", "content": RETRY_PROMPT.format(error=_short_error(e))})
            continue
        return merge_trips(known, update)

    raise ExtractionError(f"No valid trip after {MAX_ATTEMPTS} attempts. Last reply: {reply!r}")


def merge_trips(known: Trip, update: TripUpdate) -> Trip:
    """Combine old and new info.

    New values win. A null never erases anything: only fields listed in `clear` do.
    """
    changes = update.model_dump(exclude_none=True, exclude={"clear"})
    cleared = {field: None for field in update.clear}
    if "return_date" in cleared:
        cleared["nights"] = None  # the length came from that date, so it goes too
    changes |= cleared
    if changes.get("trip_type") == "one_way":
        changes["return_date"] = None  # switching to one-way drops the old return date
    new_nights = update.nights is not None and update.nights != known.nights
    if new_nights and update.return_date in (None, known.return_date):
        changes["return_date"] = None  # "5 nights karo": the old return date no longer applies
    try:
        return Trip.model_validate({**known.model_dump(), **changes})
    except ValidationError:
        # The mix of old and new doesn't fit together (e.g. new depart date after
        # the old return date). The LLM saw both, so trust its full answer.
        answer = update.model_dump(exclude={"clear"}) | cleared
        return Trip.model_validate(answer)


def _ask_llm(messages: list[dict]) -> str:
    try:
        response = get_client().chat.completions.create(
            model=get_settings().openai_model,
            messages=messages,
            response_format={"type": "json_object"},  # ask for JSON, not prose
            temperature=0,  # same message -> same answer, as far as possible
        )
    except APIError as e:
        raise LLMUnavailable(f"LLM request failed: {e}") from e
    return response.choices[0].message.content or ""


def _strip_code_fence(text: str) -> str:
    """Some models wrap JSON in ```json ... ``` even when asked not to."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    return text


def _short_error(e: ValidationError) -> str:
    """Pydantic's errors in one line, e.g. 'origin: String should match pattern ...'."""
    parts = []
    for err in e.errors():
        field = ".".join(str(p) for p in err["loc"]) or "trip"
        parts.append(f"{field}: {err['msg']}")
    return "; ".join(parts)
