"""Languages: the fixed texts we send, and the words we understand without a model.

Each language is one JSON file in app/phrases/:
- phrases   whole sentences with {gaps}. Code fills in prices, times and names, so a
            translation can never change a number.
- travel    places, sights and other words from our travel data
- commands  words that code acts on directly: yes, no, new trip, forget me...

The model writes the one or two friendly lines on top of a card. Everything else comes
from here. Trips themselves hold no language at all, so it can be switched any time.
"""

import json
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

FOLDER = Path(__file__).parent / "phrases"

LanguageCode = Literal["en", "hi", "hinglish", "gu", "mr", "pa", "ta"]
LANGUAGES: tuple[LanguageCode, ...] = ("en", "hi", "hinglish", "gu", "mr", "pa", "ta")  # menu order
DEFAULT: LanguageCode = "en"


@lru_cache
def load(code: LanguageCode) -> dict:
    return json.loads((FOLDER / f"{code}.json").read_text(encoding="utf-8"))


class Phrases:
    """Our texts in one language: say("leaves", now="20 Jan 18:15")."""

    def __init__(self, code: LanguageCode) -> None:
        self.code = code
        data = load(code)
        self.own_name: str = data["own_name"]
        self.english_name: str = data["english_name"]
        self.for_model: str = data["for_model"]  # how we describe it in the prompt
        self.script: str = data["script"]
        self._months, self._phrases, self._travel = data["months"], data["phrases"], data["travel"]
        # Put into every text, so the words we tell people to type are always ones we understand
        self._commands = {name: words[0] for name, words in data["commands"].items()}

    def __call__(self, key: str, **values) -> str:
        # A missing translation falls back to English: better than a crash
        text = self._phrases.get(key) or load(DEFAULT)["phrases"][key]
        return text.format(**self._commands, **values)

    def word_for(self, command: str) -> str:
        """The word we ask them to type, e.g. word_for("yes") -> 'હા'."""
        return self._commands[command]

    def name(self, text: str) -> str:
        """A word from our travel data: 'Fort Aguada', 'suv'. Unknown ones stay as they are."""
        return self._travel.get(text, text)

    def names(self, texts: list[str]) -> str:
        return ", ".join(self.name(text) for text in texts)

    def count(self, thing: str, n: int) -> str:
        """count("night", 3) -> '3 nights'. One and many are separate texts in each language."""
        return self(f"{thing}_one" if n == 1 else f"{thing}_many", n=n)

    def date(self, day: date) -> str:
        return f"{day:%d} {self._months[day.month - 1]}"

    def when(self, moment: datetime) -> str:
        return f"{self.date(moment)} {moment:%H:%M}"


@lru_cache
def phrases(code: LanguageCode | None) -> Phrases:
    return Phrases(code or DEFAULT)


def letter_scripts(text: str) -> list[str]:
    """The script of every letter: 'Goa ગોવા' -> LATIN x 3, GUJARATI x 2. A letter's official
    name starts with it: 'TAMIL LETTER KA'. (The ℹ️ sign counts as a letter; skip it.)"""
    return [unicodedata.name(c, "?").split()[0] for c in text if c.isalpha() and c != "ℹ"]


# ---------- reading words without a model ----------


def tidy(text: str) -> str:
    """One spelling per word. The same Hindi letter can be stored in two ways (ड़), and
    NFC picks one of them; without it 'हाँ' might not equal 'हाँ'."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().strip(" .!?।👍🙏✅").split())


@lru_cache
def command_words(command: str) -> frozenset[str]:
    """Accepted in every language at once, because people mix them."""
    return frozenset(tidy(w) for code in LANGUAGES for w in load(code)["commands"][command])


def is_command(command: str, text: str) -> bool:
    return tidy(text) in command_words(command)


def agrees(text: str) -> bool:
    """A relaxed yes: "hhan", "haaan yahi hai", "yes, from Delhi". Only for harmless questions
    such as "is this Palolem?". A yes to a price must be exact: is_command("yes", ...)."""
    words = [squeeze(w.strip(",.!?।")) for w in tidy(text).split()]
    if not words or any(w in map(squeeze, command_words("no")) for w in words) or "not" in words:
        return False
    # "ho" is yes in Marathi, but "ho sakta hai" is maybe in Hindi
    return words[0] in map(squeeze, {*command_words("yes"), "yeah", "yep", "bilkul"}) and words[:2] != ["ho", "sakta"]


def squeeze(word: str) -> str:
    """Repeated letters count once: "hhan", "haan" and "haaaan" are all "han"."""
    return "".join(c for c, before in zip(word, " " + word) if c != before)


def named_language(text: str) -> LanguageCode | None:
    """Exactly a language's name, such as 'Gujarati' or 'ગુજરાતી'."""
    found = [code for code in LANGUAGES if tidy(text) in map(tidy, load(code)["called"])]
    return found[0] if found else None


def read_choice(text: str) -> LanguageCode | None:
    """An answer to the language question: '4', 'ગુજરાતી' or 'Gujarati please'.

    None if it's anything else, or names two languages: then we ask again.
    """
    answer = tidy(text).strip("().*")
    if answer.isdecimal():
        n = int(answer)  # also reads Indian digits: int("४") is 4
        return LANGUAGES[n - 1] if 1 <= n <= len(LANGUAGES) else None
    words = answer.split()
    if len(words) > 5:
        return None  # a real message that happens to mention a language
    found = {code for code in map(named_language, words) if code}
    return found.pop() if len(found) == 1 else None


LANGUAGE_QUESTION = "🙏 Namaste! Which language shall we talk in?\nआप किस भाषा में बात करना चाहेंगे?"
LANGUAGE_BUTTON = "Choose / चुनिए"  # up to 20 letters


def language_rows() -> list[dict[str, str]]:
    """The same menu as a WhatsApp list to tap. A tap sends back the language's name, not its
    number: an old list may be tapped weeks later, when "2" could mean a vote."""
    rows = []
    for code in LANGUAGES:
        title, _, rest = load(code)["own_name"].partition(" (")
        row = {"id": load(code)["called"][0], "title": title}
        rows.append(row | {"description": rest.rstrip(")")} if rest else row)
    return rows


def choose_language_text() -> str:
    """The first thing anyone sees, so it can't assume a language."""
    menu = [f"*{n}.* {load(code)['own_name']}" for n, code in enumerate(LANGUAGES, start=1)]
    return "\n".join([LANGUAGE_QUESTION, "", *menu, "", "Reply with a number, e.g. *2*"])
