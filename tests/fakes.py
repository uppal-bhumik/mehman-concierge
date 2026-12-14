"""A scripted stand-in for the LLM, so agent tests are free, instant and repeatable."""

import json

from openai.types.chat import ChatCompletionMessage

from app.language import phrases
from app.store import Conversation, MemoryStore, Profile

EN = phrases("en")


def speaks(store: MemoryStore, user_id: str, language: str = "en") -> MemoryStore:
    """Someone who has already chosen a language, so the test can get to the point."""
    store.save(user_id, Conversation(), Profile(language=language))
    return store


def tools(*calls) -> ChatCompletionMessage:
    """The model asking for tools: tools(("update_trip", {"travellers": 3}), ...)."""
    return ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": [
            {"id": f"call_{n}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}
            for n, (name, args) in enumerate(calls)
        ],
    })


def reply(message: str) -> ChatCompletionMessage:
    return tools(("reply", {"message": message}))


class FakeLLM:
    """Gives these answers in order and records what it was sent."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.seen = []

    def __call__(self, messages, tools):
        self.seen.append(json.dumps(messages, ensure_ascii=False, default=str))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
