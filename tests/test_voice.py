"""Voice notes: opening the sound, and what may never be done by voice. No model needed."""

import io
import json
import math
from array import array
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from app.agent import llm, orchestrator
from app.agent.conversation import handle_message
from app.agent.llm import LLMUnavailable, only_json
from app.language import LANGUAGES, phrases
from app.store import MemoryStore
from app.uploads import voice
from app.uploads.files import MAX_BYTES, UploadProblem
from app.uploads.voice import RATE, as_wav, is_voice, listen, open_voice
from tests.fakes import EN, FakeLLM, reply, speaks, tools

TODAY = date(2026, 12, 15)
SAMPLES = Path(__file__).parent / "voice"
REAL = (SAMPLES / "v1_english.ogg").read_bytes()


def tone(seconds: float, loud: int = 8000) -> bytes:
    """A beep, as a WAV file."""
    one = array("h", (int(loud * math.sin(n / 5)) for n in range(RATE)))
    return as_wav((one * math.ceil(seconds))[: int(seconds * RATE)].tobytes())


# ---------- opening ----------


@pytest.mark.parametrize("sample", sorted(SAMPLES.glob("*.ogg")), ids=lambda p: p.stem)
def test_whatsapp_style_recording_becomes_plain_wav(sample):
    recording = open_voice(sample.read_bytes())
    assert recording.wav[:4] == b"RIFF" and 3 < recording.seconds < 15


def test_voice_is_told_apart_by_its_bytes():
    picture = io.BytesIO()
    Image.new("RGB", (10, 10)).save(picture, "PNG")
    assert is_voice(REAL) and is_voice(tone(1))
    assert not is_voice(picture.getvalue()) and not is_voice(b"%PDF-1.7") and not is_voice(b"")


@pytest.mark.parametrize("data, problem", [
    (tone(2, loud=0), "voice_unclear"),  # silence: a model would make something up
    (tone(0.2), "voice_unclear"),  # touched by accident
    (tone(200), "voice_too_long"),
    (REAL[:60], "voice_unclear"),  # broken
    (b"OggS" + b"x" * 500, "voice_unclear"),
    (b"OggS" + b"x" * MAX_BYTES, "file_too_big"),
])
def test_unusable_recordings_never_reach_the_model(monkeypatch, data, problem):
    monkeypatch.setattr(llm, "ask_transcriber", lambda messages: pytest.fail("asked the model"))
    with pytest.raises(UploadProblem) as e:
        listen(data, EN)
    assert e.value.key == problem


# ---------- what the model wrote down ----------


@pytest.fixture
def hears(monkeypatch):
    def set_answer(answer: str | Exception) -> list:
        asked = []

        def transcriber(messages):
            asked.append(messages)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(llm, "ask_transcriber", transcriber)
        return asked

    return set_answer


@pytest.mark.parametrize("answer", [
    '{"heard": ""}', '{"heard": null}', '{"heard": "[?] [?]"}', '{"heard": "..."}', "not json",
    json.dumps({"heard": "Sure! Here is a lovely plan for your trip. " * 30}),  # 8 seconds can't hold this
])
def test_unusable_transcripts_are_refused(hears, answer):
    hears(answer)
    with pytest.raises(UploadProblem) as e:
        listen(REAL, EN)
    assert e.value.key == "voice_unclear"


def test_the_model_is_told_their_language_and_gets_wav(hears):
    asked = hears('{"heard": "ગોવા જવું છે"}')
    assert listen(REAL, phrases("gu")) == "ગોવા જવું છે"
    system, user = asked[0]
    assert "Gujarati" in system["content"]
    assert user["content"][1]["input_audio"]["format"] == "wav"


# ---------- in the chat ----------


@pytest.fixture
def chat(tmp_path, monkeypatch, hears):
    store = speaks(MemoryStore(tmp_path / "test.db"), "u")

    def say(heard: str | Exception | None, *answers, text: str | None = None, user: str = "u") -> str:
        if heard is not None:
            hears(heard if isinstance(heard, Exception) else json.dumps({"heard": heard}))
        chat.llm = FakeLLM(*answers)
        monkeypatch.setattr(orchestrator, "ask_llm", chat.llm)
        return handle_message(user, text, store, TODAY, upload=None if heard is None else REAL)

    chat = say
    chat.store = store
    return chat


def test_voice_note_changes_the_trip_and_shows_what_was_heard(chat):
    answer = chat("Goa on 20 January", tools(("update_trip", {"destination": "Goa", "depart_date": "2027-01-20"})),
                  reply("Goa it is!"))
    assert answer.startswith("🎙️ “Goa on 20 January”\n\nGoa it is!")
    assert chat.store.get("u").trip.destination == "Goa"


def test_spoken_yes_never_books(chat):
    chat("Delhi to Goa, 20 January, 3 nights, 2 of us", tools(("update_trip", {
        "origin": "Delhi", "destination": "Goa", "depart_date": "2027-01-20", "nights": 3, "travellers": 2})),
        reply("Here you go"))
    chat(None, tools(("ask_to_book", {})), reply("Shall I?"), text="book it please")
    assert chat.store.get("u").quote
    answer = chat("Yes.")
    assert "Please type *Yes*" in answer
    assert chat.store.get("u").booking is None and chat.store.get("u").quote
    chat(None, text="yes")
    assert chat.store.get("u").booking


@pytest.mark.parametrize("words", ["forget me", "मुझे भूल जाओ", "leave group"])
def test_deleting_things_must_be_typed(chat, words):
    assert f"*{words}*" in chat(words)
    assert chat.store.get_profile("u").language == "en"


def test_first_message_can_be_a_voice_note(chat):
    """It waits until they have picked a language, and that can be said too."""
    assert "*4.*" in chat("Goa jaana hai", user="new")
    answer = chat("Gujarati", tools(("update_trip", {"destination": "Goa"})), reply("ચાલો ગોવા!"), user="new")
    assert "ચાલો ગોવા!" in answer
    assert chat.store.get("new").trip.destination == "Goa"


def test_model_down_means_send_it_again(chat):
    assert chat(LLMUnavailable("429")) == EN("busy")


def test_nothing_of_the_recording_is_kept(chat):
    chat("hello there", reply("Hi!"))
    assert chat.store.readings("u") == {}


@pytest.mark.parametrize("language", LANGUAGES)
def test_voice_texts_exist_in_every_language(language):
    say = phrases(language)
    assert "*X*" in say("voice_type_it", text="X")
    assert "3" in say("voice_too_long") and say("voice_unclear")
    assert voice.MAX_SECONDS == 180  # the texts say 3 minutes


@pytest.mark.parametrize("answer, clean", [
    ('{"heard": "Goa } jaana hai"}-', '{"heard": "Goa } jaana hai"}'),  # seen live: one extra character
    ('```json\n{"heard": null}\n```', '{"heard": null}'),
    ("not json", "not json"), ('{"heard": ', '{"heard": '), ("", ""),
])
def test_stray_characters_around_json_are_dropped(answer, clean):
    assert only_json(answer) == clean
