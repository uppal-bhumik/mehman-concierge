"""Fill in missing translations in app/phrases/*.json. Run by a developer, never by the bot.

    python scripts/translate_phrases.py            # every language
    python scripts/translate_phrases.py gu ta      # only these

It only adds what is missing, so corrections made by hand are kept. Every answer is checked:
same {gaps}, same *bold* marks, right script. Have someone who speaks the language read the
result before real travellers see it.
"""

import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))  # so "app" is found when run from anywhere

from openai import APIError  # noqa: E402

from app.agent.llm import get_client  # noqa: E402
from app.language import DEFAULT, FOLDER, LANGUAGES, letter_scripts, load  # noqa: E402
from app.travel.airports import load_airports  # noqa: E402
from app.travel.places import load_places  # noqa: E402
from app.travel.planner import PLANNER_WORDS, load_activities  # noqa: E402
from app.travel.stays import load_stays  # noqa: E402
from app.travel.transfers import load_transfers  # noqa: E402
from app.travel.visas import load_visas  # noqa: E402

# Strongest first: this runs once, so quality matters more than cost. When one is overloaded
# or over its limit, the next is tried.
MODELS = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash",
          "gemini-3.5-flash-lite"]
BATCH = 40
PATIENCE = 8  # extra tries with the last model, 20 seconds apart

PROMPT = """\
You translate the messages of a WhatsApp travel assistant for Indian travellers into {language}.
You get a JSON object. Return a JSON object with exactly the same keys and translated values.

- Sound like a friendly person chatting, not a form or a textbook. Short sentences. Keep common
  English loan words that people really use (flight, budget, check-in, booking), written in the
  target script.
- Keep every {{gap}} exactly as it is, braces included. Code fills them with prices, times and names.
- Keep *bold* stars, emoji, line breaks and digits 0-9.
- Examples of things to type (between stars) must be natural in {language}.
- "Go" and "Back" mean the flight there and the flight home. "Drop" and "Pickup" are cab rides.
  "Stay" is accommodation. "Lands" is a plane landing. Prices are in rupees.
- Place and sight names: write how they sound in the target script. Don't translate their meaning.
  If the target uses English letters, leave place names as they are.
"""


def travel_words() -> list[str]:
    """Every word from our travel data that a traveller can see. Hotel and airline names stay."""
    words = [p.name for p in load_places()] + PLANNER_WORDS
    for stay in load_stays():
        words += [stay.area, stay.kind]
    words += [t.vehicle for t in load_transfers()]
    for place in load_activities().values():
        words.append(place["evening"])
        for day in place["days"]:
            words += [day["title"], *day["activities"]]
    words += [a.city for a in load_airports().values()] + list(load_visas())
    return list(dict.fromkeys(words))  # no repeats, same order


def problems(english: str, translated: object, script: str) -> list[str]:
    """What is wrong with one translation. [] = fine."""
    if not isinstance(translated, str) or not translated.strip():
        return ["empty"]
    gaps = lambda text: sorted(re.findall(r"\{\w+\}", text))  # noqa: E731
    found = []
    if gaps(english) != gaps(translated):
        found.append(f"gaps {gaps(english)} became {gaps(translated)}")
    if english.count("*") != translated.count("*"):
        found.append("bold marks differ")
    if english.count("\n") != translated.count("\n"):
        found.append("line breaks differ")
    letters = letter_scripts(re.sub(r"\{\w+\}", "", translated))
    strange = set(letters) - {script, "LATIN"}
    if strange:  # small models sometimes slip in a letter from a different alphabet
        found.append(f"letters from {', '.join(strange)}")
    if letters and letters.count(script) / len(letters) < 0.3:
        found.append("mostly left in English letters")
    return found


def ask(messages: list[dict]) -> dict:
    client = get_client().with_options(timeout=60, max_retries=0)
    for model in list(MODELS) + [MODELS[-1]] * PATIENCE:
        try:
            answer = client.chat.completions.create(
                model=model, messages=messages, response_format={"type": "json_object"}, temperature=0)
            result = json.loads(answer.choices[0].message.content or "")
            print(f"  translated by {model}")
            return result
        except (APIError, json.JSONDecodeError) as e:
            print(f"  {model} failed: {type(e).__name__}")
            if model != MODELS[-1]:
                MODELS.remove(model)  # busy now means busy for this whole run: don't wait again
            else:
                time.sleep(20)
    return {}  # nothing is lost: run the script again later


def translate(items: dict[str, str], language: str, script: str) -> dict[str, str]:
    result = ask([{"role": "system", "content": PROMPT.format(language=language)},
                  {"role": "user", "content": json.dumps(items, ensure_ascii=False)}])
    if not result:
        return {}
    good = {}
    for key, english in items.items():
        wrong = problems(english, result.get(key), script)
        if wrong:
            print(f"  skipped {key!r}: {'; '.join(wrong)}")
        else:
            good[key] = result[key]
    return good


def fill(code: str) -> int:
    """Translate what this language lacks. Returns how many are still missing."""
    path, data = FOLDER / f"{code}.json", load(code)
    sources = {"phrases": load(DEFAULT)["phrases"], "travel": {w: w for w in travel_words()}}
    still_missing = 0
    for section, english in sources.items():
        missing = [key for key in english if key not in data[section]]
        for start in range(0, len(missing), BATCH):
            batch = {key: english[key] for key in missing[start:start + BATCH]}
            data[section] |= translate(batch, data["for_model"], data["script"])
            data[section] = {k: data[section][k] for k in english if k in data[section]}  # tidy order
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
        still_missing += sum(key not in data[section] for key in english)
    return still_missing


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for code in sys.argv[1:] or [c for c in LANGUAGES if c != DEFAULT]:
        print(f"{code}: {fill(code)} still missing")
