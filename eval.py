"""Measures how well the bot does, with the real model. Costs API calls.

    python eval.py            # every test file in tests/uploads/
    python eval.py 09 11      # only these

Tests ask "is it broken?". This asks "how often is it right?", detail by detail, so two
models or two prompts can be compared. More features are added to it in step 8.
"""

import json
import sys
import time
from datetime import date
from pathlib import Path

from app.agent.llm import LLMUnavailable
from app.agent.tools import SURE
from app.travel.places import find_place
from app.uploads.files import UploadProblem
from app.uploads.reader import ReadFlight, Reading, read_upload
from app.uploads.ticket import airline_and_number, to_date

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


def read_patiently(data: bytes) -> Reading | None:
    for attempt in range(TRIES):
        try:
            return read_upload(data)
        except LLMUnavailable:
            time.sleep(15 * (attempt + 1))
        except UploadProblem:
            return Reading(kind="other")  # the traveller would be told we can't read it
    return None


def main(only: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    expected = json.loads((UPLOADS / "expected.json").read_text(encoding="utf-8"))
    right = total = 0
    for name, answer in expected.items():
        if only and name[:2] not in only:
            continue
        reading = read_patiently((UPLOADS / name).read_bytes())
        if reading is None:
            print(f"SKIPPED  {name}: the model was not available")  # not counted, so say it
            continue
        checks = compare(answer, reading)
        wrong = {what: pair for what, pair in checks.items() if pair[0] != pair[1]}
        right, total = right + len(checks) - len(wrong), total + len(checks)
        print(f"{len(checks) - len(wrong):>2}/{len(checks):<2}    {name}")
        for what, (want, saw) in wrong.items():
            print(f"         {what}: should be {want!r}, read {saw!r}")
        time.sleep(4)  # free-tier rate limit
    if total:
        print(f"\n{right} of {total} details right ({right / total:.0%})")


if __name__ == "__main__":
    main(sys.argv[1:])
