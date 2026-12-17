"""The Vonage sandbox: its JSON, its files, its signature. All offline."""

import base64
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.language import choose_language_text
from app.main import app
from app.store import MemoryStore
from app.uploads.files import MAX_BYTES, UploadProblem
from app.whatsapp import channel, vonage_client, vonage_webhook, webhook
from app.whatsapp.client import WhatsAppError
from tests.test_webhook import echo, make_settings

USER = "919812345678"
MEDIA = "https://api-us.nexmo.com/v3/media/1b456509"
http = TestClient(app)


def settings(**more):
    return make_settings(whatsapp_token=None, vonage_api_key="key", vonage_api_secret="s3cret", **more)


def inbound(kind="text", content="Delhi se Goa", uuid="u1") -> dict:
    """The shape Vonage sends, from its published API spec."""
    return {"channel": "whatsapp", "message_uuid": uuid, "to": "14157386102", "from": USER,
            "timestamp": "2026-12-17T12:00:00Z", "profile": {"name": "Bhumik"},
            "context_status": "none", "message_type": kind, kind: content}


@pytest.fixture
def vonage(monkeypatch, tmp_path):
    """A pretend Vonage. Returns the requests it got; `vonage.answer` is what it says back."""
    requests = []

    def handle(request):
        requests.append(request)
        return vonage_answers[0]

    vonage_answers = [httpx.Response(202, json={"message_uuid": "x"})]
    pretend = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(vonage_client.httpx, "post", pretend.post)
    monkeypatch.setattr(vonage_client.httpx, "stream", pretend.stream)
    monkeypatch.setattr(vonage_client, "SECONDS_BETWEEN", 0)
    for module in (channel, vonage_client, vonage_webhook, webhook):
        monkeypatch.setattr(module, "get_settings", settings)
    monkeypatch.setattr(webhook, "handle_message", echo)
    store = MemoryStore(tmp_path / "test.db")
    monkeypatch.setattr(webhook, "get_store", lambda: store)
    requests_and_answers = type("Vonage", (), {"requests": requests, "answers": vonage_answers})
    return requests_and_answers


def test_reply_goes_back_through_the_sandbox(vonage):
    assert http.post("/vonage/inbound", json=inbound()).status_code == 200
    [request] = vonage.requests
    assert str(request.url) == "https://messages-sandbox.nexmo.com/v1/messages"
    assert request.headers["Authorization"].startswith("Basic ")
    assert json.loads(request.content) == {"from": "14157386102", "to": USER, "channel": "whatsapp",
                                           "message_type": "text", "text": "echo: Delhi se Goa"}


def test_a_resent_message_is_answered_once(vonage):
    for _ in range(2):
        http.post("/vonage/inbound", json=inbound(uuid="same"))
    assert len(vonage.requests) == 1


@pytest.mark.parametrize("kind, content, text", [
    ("image", {"url": MEDIA, "name": "a.jpg", "caption": "yahan jaana hai"}, "yahan jaana hai"),
    ("file", {"url": MEDIA, "name": "ticket.pdf"}, None),
    ("audio", {"url": MEDIA}, None),
])
def test_files_are_recognised(kind, content, text):
    message = vonage_webhook.parse_message(inbound(kind, content))
    assert (message.text, message.media_id, message.name) == (text, MEDIA, "Bhumik")


def test_a_voice_note_reaches_the_bot(vonage, monkeypatch):
    monkeypatch.setattr(webhook, "download", lambda url: b"sound" if url == MEDIA else None)
    http.post("/vonage/inbound", json=inbound("audio", {"url": MEDIA}))
    assert json.loads(vonage.requests[0].content)["text"] == "echo: None + b'sound'"


@pytest.mark.parametrize("payload", [{}, {"something": "else"}, inbound("reaction", {"emoji": "👍"})])
def test_what_needs_no_answer_gets_none(vonage, payload):
    assert http.post("/vonage/inbound", json=payload).status_code == 200
    assert vonage.requests == []


def test_a_video_is_still_answered(vonage):
    http.post("/vonage/inbound", json=inbound("video", {"url": MEDIA}))
    assert len(vonage.requests) == 1


def test_language_question_is_plain_text_here(vonage):
    webhook.send_reply(USER, choose_language_text())
    assert json.loads(vonage.requests[0].content)["text"] == choose_language_text()


def test_download_uses_our_login(vonage):
    vonage.answers[0] = httpx.Response(200, content=b"%PDF")
    assert channel.download(MEDIA) == b"%PDF"
    assert vonage.requests[0].headers["Authorization"].startswith("Basic ")


@pytest.mark.parametrize("url", [
    "https://evil.example/file", "http://api.nexmo.com/v3/media/1", "https://evilnexmo.com/x",
    "https://api.nexmo.com@evil.example/x", "http://localhost:8000/", "",
])
def test_our_login_only_ever_goes_to_vonage(vonage, url):
    with pytest.raises(WhatsAppError):
        channel.download(url)
    assert vonage.requests == []


def test_too_big_a_file_is_refused(vonage):
    vonage.answers[0] = httpx.Response(200, content=b"x" * (MAX_BYTES + 1))
    with pytest.raises(UploadProblem):
        channel.download(MEDIA)


def test_running_out_of_messages_is_said_plainly(vonage):
    vonage.answers[0] = httpx.Response(429)
    with pytest.raises(WhatsAppError, match="100 messages a month"):
        channel.send_text(USER, "hi")


def test_meta_is_used_when_it_is_set_up(monkeypatch):
    monkeypatch.setattr(channel, "get_settings", lambda: make_settings(vonage_api_key="key"))
    assert not channel.on_vonage()


# ---------- signatures ----------


def token(body: bytes, secret="shh") -> str:
    def encode(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode().rstrip("=")
    claims = {"iss": "Vonage", "payload_hash": hashlib.sha256(body).hexdigest()}
    signed = f'{encode(b"{}")}.{encode(json.dumps(claims).encode())}'
    return f"Bearer {signed}.{encode(hmac.new(secret.encode(), signed.encode(), hashlib.sha256).digest())}"


BODY = json.dumps(inbound()).encode()


@pytest.mark.parametrize("header, status", [
    (token(BODY), 200), (token(BODY, "guess"), 401), (token(b"another message"), 401),
    (None, 401), ("Bearer nonsense", 401), ("Bearer a.b.c", 401),
])
def test_only_signed_messages_are_accepted(vonage, monkeypatch, header, status):
    monkeypatch.setattr(vonage_webhook, "get_settings", lambda: settings(vonage_signature_secret="shh"))
    answer = http.post("/vonage/inbound", content=BODY, headers={"Authorization": header} if header else {})
    assert answer.status_code == status
    assert len(vonage.requests) == (status == 200)
