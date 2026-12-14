"""Measures how well the bot does, with the real model. Costs API calls.

    python eval.py            # every ticket and photo in tests/uploads/, every voice note in tests/voice/
    python eval.py 09 v4      # only these

Tests ask "is it broken?". This asks "how often is it right?", detail by detail, so two
models or two prompts can be compared. More features are added to it in step 8.
"""

import json
import re
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from app.agent.llm import LLMUnavailable
from app.agent.tools import SURE
from app.language import phrases
from app.travel.places import find_place
from app.uploads.files import UploadProblem
from app.uploads.reader import ReadFlight, Reading, read_upload
from app.uploads.ticket import airline_and_number, to_date
from app.uploads.voice import listen

VOICE = Path(__file__).parent / "tests" / "voice"
UPLOADS = Path(__file__).parent / "tests" / "uploads"
TODAY = date(2026, 12, 14)  # fixed, so a boarding pass without a year has one right answer
TRIES = 4  # the free tier is often busy


def compare(expected: dict, got: Reading) -> dict[str, tuple[object, object]]:
    """Every detail as (right answer, what we read). None expected = it must not be made up."""
    checks = {"kind": (expected["kind"], got.kind)}
    if expected["kind"] == "flight_ticket":
        checks["pnr"] = (expected["pnr"], got.pnr)
        checks["passengers"] = (expected["passengers"], got.passengers)
        checks["how many flights"] = (len(expected["flights"]), len(got.flights))
        read_flights = got.flights + [ReadFlight()] * len(expected["flights"])  # a missed one is all wrong
        for n, (right, read) in enumerate(zip(expected["flights"], read_flights), start=1):
            day = to_date(read.depart_date, TODAY)
            seen = [airline_and_number(read)[1], read.from_code, read.to_code, day and day.isoformat(),
                    read.depart_time, read.arrive_time]
            names = ["number", "from", "to", "date", "departs", "lands"]
            checks |= {f"{name} {n}": pair for name, *pair in zip(names, right, seen)}
    if expected["kind"] == "place" and got.place:
        place = got.place
        checks["sure enough"] = (expected["sure"], place.confidence >= SURE)
        if "covered_place" in expected:
            found = find_place(place.region or "") or find_place(place.name or "")
            checks["place"] = (expected["covered_place"], found and found.name)
        if "hotel" in expected:
            checks["hotel"] = (expected["hotel"], place.hotel)
    return checks


def compare_voice(expected: dict, heard: str) -> dict[str, tuple[object, object]]:
    """Only the words that decide the trip: "20", "Goa". Each has several right spellings."""
    said = heard.casefold()
    return {" or ".join(forms): (True, any(is_said(form, said) for form in forms) or heard)
            for forms in expected["details"]}


def is_said(form: str, said: str) -> bool:
    """A number must stand alone: the 2 in 20 is not a 2."""
    return bool(re.search(rf"(?<!\d){re.escape(form)}(?!\d)", said)) if form[-1].isdecimal() else form in said


def read_file(name: str, answer: dict) -> Reading:
    try:
        return read_upload((UPLOADS / name).read_bytes())
    except UploadProblem:
        return Reading(kind="other")  # the traveller would be told we can't read it


def hear_file(name: str, answer: dict) -> str:
    try:
        return listen((VOICE / name).read_bytes(), phrases(answer["language"]))
    except UploadProblem:
        return ""


def patiently(work: Callable, *args) -> object | None:
    for attempt in range(TRIES):
        try:
            return work(*args)
        except LLMUnavailable:
            time.sleep(15 * (attempt + 1))
    return None


def main(only: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    measure("Tickets and photos", UPLOADS, read_file, compare, only)
    measure("Voice notes", VOICE, hear_file, compare_voice, only)


def measure(title: str, folder: Path, read: Callable, compare: Callable, only: list[str]) -> None:
    expected = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
    chosen = {name: answer for name, answer in expected.items() if not only or name[:2] in only}
    if not chosen:
        return
    print(f"{title}\n")
    right = total = skipped = 0
    for name, answer in chosen.items():
        result = patiently(read, name, answer)
        if result is None:
            print(f"SKIPPED  {name}: the model was not available")
            skipped += 1
            continue
        checks = compare(answer, result)
        wrong = {what: pair for what, pair in checks.items() if pair[0] != pair[1]}
        right, total = right + len(checks) - len(wrong), total + len(checks)
        print(f"{len(checks) - len(wrong):>2}/{len(checks):<2}    {name}")
        for what, (want, saw) in wrong.items():
            print(f"         {what}: should be {want!r}, read {saw!r}")
        time.sleep(4)  # free-tier rate limit
    if total:
        print(f"\n{right} of {total} details right ({right / total:.0%})"
              + (f", {skipped} files not measured" if skipped else "") + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
