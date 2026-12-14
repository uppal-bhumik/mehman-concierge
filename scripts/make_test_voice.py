"""Makes the test voice notes in tests/voice/. Run by a developer, once.

    python scripts/make_test_voice.py          # only the ones that are missing
    python scripts/make_test_voice.py v4 v7    # these again

A computer voice (Google's, with the Gemini key in .env) reads the made-up sentences in
tests/voice/expected.json. Saved like WhatsApp saves voice notes: OGG, Opus, one channel. Clean
computer speech is easier to understand than a person on a busy street, so good results here
are a first check, not proof.
"""

import base64
import io
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))  # so "app" is found when run from anywhere

import av  # noqa: E402
import httpx  # noqa: E402

from app.config import get_settings  # noqa: E402

OUT = Path(__file__).parent.parent / "tests" / "voice"
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview",
          "gemini-2.5-flash-preview-tts")  # each has its own small daily limit
RATE = 24_000  # what these models produce


def speak(text: str, voice: str) -> bytes | None:
    """Raw sound: 16-bit, one channel."""
    body = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
    }
    for model in MODELS:
        answer = httpx.post(URL.format(model=model), json=body, timeout=90,
                            headers={"x-goog-api-key": get_settings().openai_api_key})
        if answer.status_code == 200:
            return base64.b64decode(answer.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
        print(f"  {model}: {answer.status_code}")
    return None


def as_ogg(sound: bytes) -> bytes:
    out = io.BytesIO()
    with av.open(out, "w", format="ogg") as file:
        stream = file.add_stream("libopus", rate=48_000, layout="mono", bit_rate=16_000)
        frame = av.AudioFrame(format="s16", layout="mono", samples=len(sound) // 2)
        frame.sample_rate = RATE
        frame.planes[0].update(sound)
        convert = av.AudioResampler(format="s16", layout="mono", rate=48_000, frame_size=960)
        for part in [*convert.resample(frame), *convert.resample(None)]:
            file.mux(stream.encode(part))
        file.mux(stream.encode(None))
    return out.getvalue()


def main(only: list[str]) -> None:
    expected = json.loads((OUT / "expected.json").read_text(encoding="utf-8"))
    for n, (name, note) in enumerate(expected.items()):
        if name[:2] not in only and (only or (OUT / name).exists()):
            continue
        sound = speak(note["say"], ("Kore", "Puck", "Aoede", "Charon")[n % 4])
        if sound:
            (OUT / name).write_bytes(as_ogg(sound))
        print(f"{name}: {f'{len(sound) / 2 / RATE:.1f} seconds' if sound else 'not made'}")
        time.sleep(8)  # only a few a minute are allowed


if __name__ == "__main__":
    main(sys.argv[1:])
