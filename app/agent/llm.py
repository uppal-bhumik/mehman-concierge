"""The one place that talks to the LLM provider."""

import json
from functools import lru_cache

from openai import APIError, OpenAI
from openai.types.chat import ChatCompletionMessage

from app.config import get_settings


class LLMUnavailable(Exception):
    """The LLM never answered: rate limit, network, quota. Not the user's fault."""


@lru_cache
def get_client() -> OpenAI:
    settings = get_settings()
    return OpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url)


def ask_llm(messages: list[dict], tools: list[dict]) -> ChatCompletionMessage:
    """One LLM call. The answer is either text or a list of tools it wants us to run."""
    try:
        response = get_client().chat.completions.create(
            model=get_settings().openai_model,
            messages=messages,
            tools=tools,
            temperature=0,  # same message -> same answer, as far as possible
        )
    except APIError as e:
        raise LLMUnavailable(f"LLM request failed: {e}") from e
    return response.choices[0].message


def ask_reviewer(messages: list[dict]) -> str:
    """The second model. No tools: it can only give an opinion, as JSON text."""
    return _ask_for_json(get_settings().reviewer_model, messages)


def ask_reader(messages: list[dict]) -> str:
    """Reads tickets and photos. No tools either: it can only say what it sees, as JSON text."""
    return _ask_for_json(get_settings().vision_model, messages)


def ask_transcriber(messages: list[dict]) -> str:
    """Writes down a voice note. No tools: it can only say what it hears, as JSON text."""
    return _ask_for_json(get_settings().voice_model, messages)


def _ask_for_json(model: str | None, messages: list[dict]) -> str:
    try:
        response = get_client().chat.completions.create(
            model=model or get_settings().openai_model,
            messages=messages,
            response_format={"type": "json_object"},
            temperature=0,
        )
    except APIError as e:
        raise LLMUnavailable(f"LLM request failed: {e}") from e
    return only_json(response.choices[0].message.content or "")


def only_json(answer: str) -> str:
    """The first JSON object in the answer. Models sometimes add a stray character or a code
    fence around it, and one extra "-" once cost us a perfectly heard voice note."""
    start = answer.find("{")
    try:
        _, end = json.JSONDecoder().raw_decode(answer, start) if start >= 0 else (None, len(answer))
    except json.JSONDecodeError:
        return answer  # really broken: whoever asked decides what to do
    return answer[max(start, 0):end]
