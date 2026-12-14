"""Tests for the WhatsApp webhook and client.

All offline: TestClient sends fake Meta requests to the app in memory, and the
conversation + sending are replaced with fakes that record what happened.
Run: python -m pytest tests/test_webhook.py -v
"""

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.agent.conversation import handle_message
from app.config import Settings
from app.language import phrases
from app.main import app
from app.models import Group, Member
from app.store import MemoryStore
from app.whatsapp import client as wa_client
from app.whatsapp import webhook
from tests.fakes import EN, speaks

SECRET = "test-app-secret"


def make_settings(**overrides) -> Settings:
    values = dict(openai_api_key="x", whatsapp_verify_token="my-verify-token",
                  whatsapp_app_secret=None, whatsapp_token="tok",
                  whatsapp_phone_number_id="555")
    return Settings(_env_file=None, **{**values, **overrides})  # ignore the real .env


def payload(text="Delhi se Dubai", msg_id="wamid.1", sender="919812345678", msg_type="text"):
    """The shape Meta sends for one incoming message (trimmed)."""
    message = {"from": sender, "id": msg_id, "timestamp": "1765000000", "type": msg_type}
    if msg_type == "text":
        message["text"] = {"body": text}
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "15551234567", "phone_number_id": "555"},
            "messages": [message],
        }}]}],
    }


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """Fake the bot brain and the sender; return the list of (to, body) 'sent'."""
    outbox = []
    monkeypatch.setattr(webhook, "get_settings", make_settings)
    monkeypatch.setattr(webhook, "handle_message", lambda user, text, store, name=None: f"echo: {text}")
    monkeypatch.setattr(webhook, "send_text", lambda to, body: outbox.append((to, body)))
    memory = MemoryStore(tmp_path / "test.db")
    monkeypatch.setattr(webhook, "get_store", lambda: memory)
    return outbox


http = TestClient(app)


# ---------- verification handshake ----------


def test_verify_echoes_challenge(sent):
    r = http.get("/webhook", params={"hub.mode": "subscribe",
                                     "hub.verify_token": "my-verify-token",
                                     "hub.challenge": "12345"})
    assert r.status_code == 200 and r.text == "12345"


def test_verify_rejects_wrong_token(sent):
    r = http.get("/webhook", params={"hub.mode": "subscribe",
                                     "hub.verify_token": "wrong", "hub.challenge": "12345"})
    assert r.status_code == 403


# ---------- incoming messages ----------


def test_text_message_gets_a_reply(sent):
    r = http.post("/webhook", json=payload("Delhi se Dubai"))
    assert r.status_code == 200
    assert sent == [("919812345678", "echo: Delhi se Dubai")]


def test_group_news_goes_out_after_the_reply(sent):
    """Rahul joins: he gets the answer, then Asha hears about it, with his WhatsApp name."""
    store = webhook.get_store()
    store.receive("wamid.0", "911111111111", "hi")  # Asha wrote today, so we may write to her
    group = Group(code="GOA7K2M", organiser="911111111111", members={"911111111111": Member(name="Asha")})
    store.save_group(group, {"911111111111": "Rahul has joined"})
    http.post("/webhook", json=payload())
    assert sent == [("919812345678", "echo: Delhi se Dubai"), ("911111111111", "Rahul has joined")]


def test_whatsapp_name_is_read():
    body = payload()
    body["entry"][0]["changes"][0]["value"]["contacts"] = [
        {"wa_id": "919812345678", "profile": {"name": "Rahul"}}]
    assert webhook.parse_messages(body)[0].name == "Rahul"


def test_duplicate_message_is_answered_once(sent):
    http.post("/webhook", json=payload(msg_id="wamid.same"))
    http.post("/webhook", json=payload(msg_id="wamid.same"))  # Meta retried
    assert len(sent) == 1


def test_voice_note_gets_polite_reply_in_their_language(sent, monkeypatch):
    monkeypatch.setattr(webhook, "handle_message", handle_message)  # the real one; needs no LLM here
    speaks(webhook.get_store(), "919812345678", "ta")
    http.post("/webhook", json=payload(msg_type="audio"))
    assert sent == [("919812345678", phrases("ta")("only_text"))]


def test_status_updates_are_ignored(sent):
    receipt = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "read"}]}}]}]}
    assert http.post("/webhook", json=receipt).status_code == 200
    assert sent == []


def test_send_failure_does_not_crash(sent, monkeypatch):
    def boom(to, body):
        raise webhook.WhatsAppError("token expired")
    monkeypatch.setattr(webhook, "send_text", boom)
    assert http.post("/webhook", json=payload()).status_code == 200


def test_bug_in_our_code_still_gets_an_apology(sent, monkeypatch):
    def bug(*args, **kwargs):
        raise KeyError("oops")
    monkeypatch.setattr(webhook, "handle_message", bug)
    assert http.post("/webhook", json=payload()).status_code == 200
    assert sent == [("919812345678", EN("busy"))]
    assert webhook.get_store().unfinished() == []  # not retried forever


def test_message_from_before_a_crash_is_answered_after_restart(sent):
    webhook.get_store().receive("wamid.lost", "919812345678", "Goa jaana hai")  # then we crashed
    webhook.answer_leftovers()
    webhook.answer_leftovers()  # a second restart must not answer it twice
    assert sent == [("919812345678", "echo: Goa jaana hai")]


# ---------- signature check ----------


def signed_post(body: dict, secret: str):
    raw = json.dumps(body).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return http.post("/webhook", content=raw, headers={
        "Content-Type": "application/json", "X-Hub-Signature-256": signature})


def test_valid_signature_is_accepted(sent, monkeypatch):
    monkeypatch.setattr(webhook, "get_settings", lambda: make_settings(whatsapp_app_secret=SECRET))
    assert signed_post(payload(), SECRET).status_code == 200
    assert len(sent) == 1


def test_forged_signature_is_rejected(sent, monkeypatch):
    monkeypatch.setattr(webhook, "get_settings", lambda: make_settings(whatsapp_app_secret=SECRET))
    assert signed_post(payload(), "wrong-secret").status_code == 401
    assert sent == []


# ---------- client ----------


def test_send_text_calls_graph_api(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 200
        text = "{}"

    def fake_post(url, headers, json, timeout):
        calls.append((url, headers, json))
        return FakeResponse()

    monkeypatch.setattr(wa_client, "get_settings", make_settings)
    monkeypatch.setattr(wa_client.httpx, "post", fake_post)
    wa_client.send_text("919812345678", "hello")

    url, headers, body = calls[0]
    assert url == "https://graph.facebook.com/v23.0/555/messages"
    assert headers["Authorization"] == "Bearer tok"
    assert body["to"] == "919812345678" and body["text"]["body"] == "hello"


def test_send_text_needs_credentials(monkeypatch):
    monkeypatch.setattr(wa_client, "get_settings", lambda: make_settings(whatsapp_token=None))
    with pytest.raises(wa_client.WhatsAppError):
        wa_client.send_text("919812345678", "hello")
