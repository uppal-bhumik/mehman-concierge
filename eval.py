"""Measures how well the bot does, with the real model. Costs API calls.

    python eval.py               # everything that hasn't been measured with this model yet
    python eval.py m04 v4 09     # measure these again
    python eval.py --again       # measure everything again, e.g. after changing a prompt
    python eval.py --table       # only print the table, no API calls

Tests ask "is it broken?". This asks "how often is it right?", detail by detail, so two
models or two prompts can be compared. Right answers are in tests/*/expected.json, written by
hand before the first run.

Results are kept in results/<model>.json, so a run that hits the daily limit carries on
tomorrow, and results of two models are never mixed in one table.
"""

import json
import re
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from app.agent.conversation import handle_message
from app.agent.llm import LLMUnavailable
from app.agent.tools import SURE
from app.config import get_settings
from app.language import phrases
from app.models import Group, Member, Trip
from app.store import Conversation, MemoryStore, Profile
from app.travel.places import find_place
from app.travel.planner import build_plan
from app.travel.stays import load_stays
from app.uploads.files import UploadProblem
from app.uploads.reader import ReadFlight, Reading, read_upload
from app.uploads.ticket import airline_and_number, to_date
from app.uploads.voice import listen

ROOT = Path(__file__).parent
TODAY = date(2026, 12, 14)  # fixed, so "next month" and dates without a year have one right answer
TRIES = 3  # the free tier is often busy for a minute

Checks = dict[str, tuple[object, object]]  # detail -> (right answer, what we got)


# ---------- typed messages ----------

BEFORE = dict(origin="Delhi", destination="Goa", depart_date="2027-01-20", return_date="2027-01-23",
              travellers=2, budget_inr=60000)


def first_message(case: dict) -> Checks:
    """A new chat, one message: is the trip what they said, and nothing more? (A stay may be added:
    choosing one is our job.)"""
    _, conversation = chat(case, Trip())
    got = facts(conversation)
    checks = {field: (right, got[field]) for field, right in case["trip"].items()}
    extra = {field: got[field] for field in facts(Conversation())
             if field not in case["trip"] and got[field] and field not in ("flights_wanted", "stay")}
    return checks | {"nothing made up": ({}, extra)}


def change(case: dict) -> Checks:
    """A planned trip, one more message: did the right thing change, and only that?"""
    before = facts(Conversation(trip=Trip(**BEFORE)))
    _, conversation = chat(case, Trip(**BEFORE))
    got = facts(conversation)
    if "stay" not in case["changed"]:
        got["stay"] = before["stay"]  # the reviewer may pick a better stay; that is its job
    others = {field: got[field] for field in before if field not in case["changed"] and got[field] != before[field]}
    return ({field: (right, got[field]) for field, right in case["changed"].items()}
            | {"nothing else changed": ({}, others)})


def facts(conversation: Conversation) -> dict[str, object]:
    trip, end = conversation.trip, conversation.trip.end_date()
    stay = next((s.name for s in load_stays() if s.stay_id == conversation.stay_id), None)
    return {
        "origin": trip.origin, "destination": trip.destination,
        "depart_date": trip.depart_date and trip.depart_date.isoformat(),
        "nights": (end - trip.depart_date).days if end else trip.nights,
        "travellers": trip.travellers, "budget_inr": trip.budget_inr,
        "flights_wanted": trip.wants("flights"), "stay": stay,
        "return_flight_moved": any("20270123" in key for key in conversation.flight_changes),
        "booked": conversation.booking is not None,
    }


def group_message(case: dict) -> Checks:
    """A friend who just joined says when they can come."""
    asha = Member(name="Asha", city="Delhi", answered=True)
    group = Group(code="GOA7K2M", organiser="asha", destination="Goa", start=date(2027, 1, 20), nights=3,
                  members={"asha": asha, "u": Member(name="Rahul")})
    store, _ = chat(case, Trip(), group)
    got = store.get_group(group.code).members["u"].model_dump(mode="json")
    untouched = Member().model_dump(mode="json")
    extra = {field: value for field, value in got.items()
             if field not in case["member"] and field not in ("name", "answered") and value != untouched[field]}
    return {field: (right, got[field]) for field, right in case["member"].items()} | {"nothing made up": ({}, extra)}


def chat(case: dict, trip: Trip, group: Group | None = None) -> tuple[MemoryStore, Conversation]:
    """One message through the whole bot, with its own empty memory."""
    store = MemoryStore(Path(tempfile.mkdtemp()) / "eval.db")
    if group:
        store.save_group(group)
    conversation = Conversation(trip=trip, group_code=group and group.code)
    if trip.destination:
        conversation.plan, conversation.last_shown = build_plan(trip), "the plan"
    store.save("u", conversation, Profile(language=case["language"]))
    reply = handle_message("u", case["say"], store, TODAY)
    if reply == phrases(case["language"])("busy"):
        raise LLMUnavailable("busy")
    return store, store.get("u")


# ---------- voice notes ----------


def voice_note(case: dict) -> Checks:
    """Only the words that decide the trip: "20", "Goa". Each has several right spellings."""
    try:
        heard = listen((ROOT / "tests/voice" / case["file"]).read_bytes(), phrases(case["language"]))
    except UploadProblem:
        heard = ""
    said = heard.casefold()
    return {" or ".join(forms): (True, any(is_said(form, said) for form in forms) or heard)
            for forms in case["details"]}


def is_said(form: str, said: str) -> bool:
    """A number must stand alone: the 2 in 20 is not a 2."""
    return bool(re.search(rf"(?<!\d){re.escape(form)}(?!\d)", said)) if form[-1].isdecimal() else form in said


# ---------- tickets and photos ----------


def upload(expected: dict) -> Checks:
    """None expected = it must not be made up."""
    try:
        got = read_upload((ROOT / "tests/uploads" / expected["file"]).read_bytes())
    except UploadProblem:
        got = Reading(kind="other")  # the traveller would be told we can't read it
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


# ---------- running and the table ----------

LANGUAGE_NAMES = {"en": "English", "hinglish": "Hinglish", "hi": "Hindi", "gu": "Gujarati", "mr": "Marathi",
                  "pa": "Punjabi", "ta": "Tamil"}
FEATURES: dict[str, Callable[[dict], Checks]] = {
    "First message → trip": first_message, "Changing a plan": change, "Joining a group": group_message,
    "Voice note → text": voice_note, "Tickets and photos": upload,
}


def load_cases() -> dict[str, dict]:
    """Every test case by its short id: m04, c01, g07, v4, 09."""
    typed = {"m": "First message → trip", "c": "Changing a plan", "g": "Joining a group"}
    cases = {key: case | {"feature": typed[key[0]]} for key, case in read_json("tests/messages/expected.json").items()}
    for folder, feature in (("voice", "Voice note → text"), ("uploads", "Tickets and photos")):
        for name, case in read_json(f"tests/{folder}/expected.json").items():
            cases[name[:2]] = case | {"file": name, "feature": feature}
    return cases


def read_json(path: str | Path) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def measure(cases: dict[str, dict], results: dict[str, dict], save: Callable[[], None]) -> None:
    misses_in_a_row = 0
    for key, case in cases.items():
        checks = patiently(FEATURES[case["feature"]], case)
        if checks is None:
            print(f"SKIPPED  {key}: the model was not available")
            misses_in_a_row += 1
            if misses_in_a_row == 2:
                print("Stopping: probably the daily limit. Run this again later to carry on.")
                return
            continue
        misses_in_a_row = 0
        wrong = {what: pair for what, pair in checks.items() if pair[0] != pair[1]}
        print(f"{len(checks) - len(wrong):>2}/{len(checks):<2}    {key}  {case.get('file') or case['say'][:70]}")
        for what, (want, got) in wrong.items():
            print(f"         {what}: should be {want!r}, got {got!r}")
        results[key] = {"right": len(checks) - len(wrong), "total": len(checks), "on": date.today().isoformat(),
                        "wrong": {what: f"should be {want!r}, got {got!r}" for what, (want, got) in wrong.items()}}
        save()
        time.sleep(4)  # free-tier rate limit


def patiently(work: Callable[[dict], Checks], case: dict) -> Checks | None:
    for attempt in range(TRIES):
        try:
            return work(case)
        except LLMUnavailable:
            time.sleep(20 * (attempt + 1))
    return None


def table(cases: dict[str, dict], results: dict[str, dict]) -> str:
    """As Markdown, so it can go straight into the README."""
    lines = ["| | Tried | Completely right | Details right |", "|---|---|---|---|"]

    def row(title: str, keys: list[str]) -> None:
        done = [results[key] for key in keys if key in results]
        if not done:
            lines.append(f"| {title} | not measured yet | | |")
            return
        right, total = sum(r["right"] for r in done), sum(r["total"] for r in done)
        tried = str(len(done)) if len(done) == len(keys) else f"{len(done)} of {len(keys)}"
        perfect = sum(r["right"] == r["total"] for r in done)
        lines.append(f"| {title} | {tried} | {perfect} | {right} of {total} ({right / total:.0%}) |")

    for feature in FEATURES:
        row(f"**{feature}**", [key for key, case in cases.items() if case["feature"] == feature])
    for code, name in LANGUAGE_NAMES.items():  # everything typed or spoken in that language
        row(name, [key for key, case in cases.items() if case.get("language") == code])
    return "\n".join(lines)


def main(args: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    model = get_settings().openai_model
    path = ROOT / "results" / f"{model}.json"
    cases, results = load_cases(), read_json(path) if path.exists() else {}

    def save() -> None:
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    if "--table" not in args:
        chosen = [a for a in args if not a.startswith("--")]
        if "--again" in args:
            results.clear()
        measure({k: c for k, c in cases.items() if (k in chosen if chosen else k not in results)}, results, save)
    print(f"\nModel: {model}\n\n{table(cases, results)}")


if __name__ == "__main__":
    main(sys.argv[1:])
