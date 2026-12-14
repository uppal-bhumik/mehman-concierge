"""Tests for the Vonage Messages API Sandbox adapter. All offline.
Run: python -m pytest tests/test_vonage.py -v
"""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app
from app.whatsapp import vonage_client, vonage_webhook, webhook
from app.whatsapp.webhook import NOT_TEXT_REPLY

BOT = "14157386102"
USER = "919812345678"

http = TestClient(app)


def inbound(text="Delhi se Dubai", uuid="uuid-1", message_type="text") -> dict:
    """The shape Vonage sends for one incoming WhatsApp message."""
    payload = {"channel": "whatsapp", "message_uuid": uuid, "to": BOT, "from": USER,
               "timestamp": "2026-12-07T12:00:00Z", "profile": {"name": "Bhumik"},
               "message_type": message_type}
    if message_type == "text":
        payload["text"] = text
    else:
        payload[message_type] = {"url": "https://example.com/file"}
    return payload


@pytest.fixture
def sent(monkeypatch):
    """Fake the bot brain and the sender; return the list of (from, to, text) 'sent'."""
    outbox = []
    monkeypatch.setattr(vonage_webhook, "handle_message", lambda user, text, store: f"echo: {text}")
    monkeypatch.setattr(vonage_webhook, "send_whatsapp",
                        lambda from_, to, text: outbox.append((from_, to, text)))
    webhook._seen_ids.clear()
    return outbox


def test_text_message_gets_reply_from_sandbox_number(sent):
    r = http.post("/vonage/inbound", json=inbound("Delhi se Dubai"))
    assert r.status_code == 200
    assert sent == [(BOT, USER, "echo: Delhi se Dubai")]


def test_duplicate_message_is_answered_once(sent):
    http.post("/vonage/inbound", json=inbound(uuid="same"))
    http.post("/vonage/inbound", json=inbound(uuid="same"))  # Vonage retried
    assert len(sent) == 1


def test_image_gets_polite_reply(sent):
    http.post("/vonage/inbound", json=inbound(message_type="image"))
    assert sent == [(BOT, USER, NOT_TEXT_REPLY)]


def test_unexpected_payload_is_ignored_not_crashed(sent):
    r = http.post("/vonage/inbound", json={"something": "else"})
    assert r.status_code == 200 and sent == []


def test_send_failure_does_not_crash(sent, monkeypatch):
    def boom(from_, to, text):
        raise vonage_client.VonageError("401: bad secret")
    monkeypatch.setattr(vonage_webhook, "send_whatsapp", boom)
    assert http.post("/vonage/inbound", json=inbound()).status_code == 200


def test_status_webhook_accepts_reports():
    for state in ("delivered", "read", "rejected"):
        r = http.post("/vonage/status", json={"message_uuid": "u", "to": USER, "status": state})
        assert r.status_code == 200


def test_send_whatsapp_calls_vonage_api(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 202
        text = '{"message_uuid": "abc"}'

    def fake_post(url, auth, json, timeout):
        calls.append((url, auth, json))
        return FakeResponse()

    monkeypatch.setattr(vonage_client, "get_settings", lambda: Settings(
        _env_file=None, openai_api_key="x", vonage_api_key="key", vonage_api_secret="secret"))
    monkeypatch.setattr(vonage_client.httpx, "post", fake_post)
    vonage_client.send_whatsapp(from_=BOT, to=USER, text="hello")

    url, auth, body = calls[0]
    assert url == "https://messages-sandbox.nexmo.com/v1/messages"
    assert auth == ("key", "secret")
    assert body == {"from": BOT, "to": USER, "channel": "whatsapp",
                    "message_type": "text", "text": "hello"}


def test_send_whatsapp_needs_credentials(monkeypatch):
    monkeypatch.setattr(vonage_client, "get_settings",
                        lambda: Settings(_env_file=None, openai_api_key="x"))
    with pytest.raises(vonage_client.VonageError):
        vonage_client.send_whatsapp(from_=BOT, to=USER, text="hello")
