"""Tests for the WhatsApp webhook and client.

All offline: TestClient sends fake Meta requests to the app in memory, and the
conversation + sending are replaced with fakes that record what happened.
Run: python -m pytest tests/test_webhook.py -v
"""

import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent.conversation import handle_message
from app.config import Settings
from app.language import choose_language_text, phrases
from app.main import app
from app.models import Group, Member
from app.store import MemoryStore
from app.uploads.files import UploadProblem
from app.whatsapp import client as wa_client
from app.whatsapp import webhook
from tests.fakes import EN, speaks

SECRET = "test-app-secret"


def make_settings(**overrides) -> Settings:
    values = dict(openai_api_key="x", whatsapp_verify_token="my-verify-token",
                  whatsapp_app_secret=None, whatsapp_token="tok",
                  whatsapp_phone_number_id="555")
    return Settings(_env_file=None, **{**values, **overrides})  # ignore the real .env


def payload(text="Delhi se Dubai", msg_id="wamid.1", sender="919812345678", msg_type="text", **content):
    """The shape Meta sends for one incoming message (trimmed). `content` is what it puts under
    the type's name, such as image={"id": ..., "caption": ...}."""
    message = {"from": sender, "id": msg_id, "timestamp": "1765000000", "type": msg_type}
    if msg_type == "text":
        message["text"] = {"body": text}
    message |= content
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "15551234567", "phone_number_id": "555"},
            "messages": [message],
        }}]}],
    }


def echo(user, text, store, upload=None, name=None):
    return f"echo: {text}" + (f" + {upload!r}" if upload else "")


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """Fake the bot brain and the sender; return the list of (to, body) 'sent'."""
    outbox = []
    monkeypatch.setattr(webhook, "get_settings", make_settings)
    monkeypatch.setattr(webhook, "handle_message", echo)
    monkeypatch.setattr(webhook, "send_text", lambda to, body: outbox.append((to, body)))
    monkeypatch.setattr(webhook, "send_list", lambda to, body, button, rows: outbox.append((to, body, rows)) or True)
    monkeypatch.setattr(webhook, "show_typing", lambda message_id: None)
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


@pytest.mark.parametrize("content, reply", [
    (dict(msg_type="image", image={"id": "M1", "caption": "my ticket"}), "echo: my ticket + b'file M1'"),
    (dict(msg_type="document", document={"id": "M2", "filename": "t.pdf"}), "echo: None + b'file M2'"),
    (dict(msg_type="audio", audio={"id": "M3", "voice": True}), "echo: None + b'file M3'"),
])
def test_files_are_fetched_and_handed_on(sent, monkeypatch, content, reply):
    monkeypatch.setattr(webhook, "download", lambda media_id: f"file {media_id}".encode())
    http.post("/webhook", json=payload(**content))
    assert sent == [("919812345678", reply)]


@pytest.mark.parametrize("error, key", [(UploadProblem("file_too_big"), "file_too_big"),
                                        (webhook.WhatsAppError("404"), "busy")])
def test_file_we_cannot_fetch_is_explained_in_their_language(sent, monkeypatch, error, key):
    def fail(media_id):
        raise error
    monkeypatch.setattr(webhook, "download", fail)
    speaks(webhook.get_store(), "919812345678", "gu")
    http.post("/webhook", json=payload(msg_type="image", image={"id": "M1"}))
    assert sent == [("919812345678", phrases("gu")(key))]


@pytest.mark.parametrize("kind", ["video", "sticker", "location", "unsupported"])
def test_what_we_cannot_read_gets_a_polite_reply_in_their_language(sent, monkeypatch, kind):
    monkeypatch.setattr(webhook, "handle_message", handle_message)  # the real one; needs no LLM here
    speaks(webhook.get_store(), "919812345678", "ta")
    http.post("/webhook", json=payload(msg_type=kind, **{kind: {"id": "M1"}}))
    assert sent == [("919812345678", phrases("ta")("cant_read"))]


def test_a_thumbs_up_is_not_a_message(sent):
    http.post("/webhook", json=payload(msg_type="reaction", reaction={"emoji": "👍", "message_id": "x"}))
    assert sent == []


def test_hidden_phone_number_does_not_break_us(sent):
    """Meta would send the same request again and again if we crashed."""
    body = payload()
    del body["entry"][0]["changes"][0]["value"]["messages"][0]["from"]
    assert http.post("/webhook", json=body).status_code == 200
    assert sent == []


def test_language_is_a_list_to_tap(sent, monkeypatch):
    monkeypatch.setattr(webhook, "handle_message", handle_message)
    http.post("/webhook", json=payload(text="hi"))
    to, question, rows = sent[0]
    assert "Which language" in question and len(rows) == 7
    assert all(len(row["title"]) <= 24 and len(row.get("description", "")) <= 72 for row in rows)

    tapped = {"type": "list_reply", "list_reply": rows[3]}
    http.post("/webhook", json=payload(msg_id="wamid.2", msg_type="interactive", interactive=tapped))
    assert webhook.get_store().get_profile("919812345678").language == "gu"
    assert phrases("gu")("welcome") in sent[1][1]


def test_language_question_falls_back_to_text(sent, monkeypatch):
    def refuse(*args):
        raise webhook.WhatsAppError("400")
    monkeypatch.setattr(webhook, "handle_message", handle_message)
    monkeypatch.setattr(webhook, "send_list", refuse)
    http.post("/webhook", json=payload(text="hi"))
    assert sent == [("919812345678", choose_language_text())]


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


def test_file_from_before_a_crash_is_fetched_after_restart(sent, monkeypatch):
    monkeypatch.setattr(webhook, "download", lambda media_id: media_id.encode())
    webhook.get_store().receive("wamid.lost", "919812345678", None, "M1")
    webhook.answer_leftovers()
    assert sent == [("919812345678", "echo: None + b'M1'")]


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


@pytest.fixture
def graph(monkeypatch):
    """A pretend Graph API: notes every request, and knows one file."""
    calls = []
    files = {"size": 5, "body": b"hello", "url": "https://lookaside.fbsbx.com/x"}

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "lookaside.fbsbx.com":
            return httpx.Response(200, content=files["body"])
        if request.method == "GET":
            return httpx.Response(200, json={"url": files["url"], "file_size": files["size"]})
        return httpx.Response(200, json={})

    pretend = httpx.Client(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(wa_client, "get_settings", make_settings)
    monkeypatch.setattr(wa_client.httpx, "request", pretend.request)
    monkeypatch.setattr(wa_client.httpx, "stream", pretend.stream)
    return calls, files


def test_send_text_calls_graph_api(graph):
    wa_client.send_text("919812345678", "hello")
    request = graph[0][0]
    assert str(request.url) == f"https://graph.facebook.com/{make_settings().whatsapp_api_version}/555/messages"
    assert request.headers["Authorization"] == "Bearer tok"
    assert json.loads(request.content) == {"messaging_product": "whatsapp", "to": "919812345678",
                                           "type": "text", "text": {"body": "hello"}}


def test_long_reply_is_split_between_lines(graph):
    long = "\n".join(f"line {n} ₹1,234" for n in range(600))
    wa_client.send_text("919812345678", long)
    parts = [json.loads(request.content)["text"]["body"] for request in graph[0]]
    assert len(parts) > 1 and all(len(part) <= 4096 for part in parts)
    assert "\n".join(parts) == long


def test_download_asks_where_the_file_is_then_fetches_it(graph):
    assert wa_client.download("M1") == b"hello"
    assert [r.url.host for r in graph[0]] == ["graph.facebook.com", "lookaside.fbsbx.com"]
    assert graph[0][1].headers["Authorization"] == "Bearer tok"


@pytest.mark.parametrize("size, body", [(50_000_000, b""), (5, b"x" * 11_000_000)])  # honest, and lying
def test_too_big_a_file_is_refused(graph, size, body):
    graph[1].update(size=size, body=body)
    with pytest.raises(UploadProblem):
        wa_client.download("M1")


def test_our_key_is_never_sent_unencrypted(graph):
    graph[1]["url"] = "http://lookaside.fbsbx.com/x"
    with pytest.raises(wa_client.WhatsAppError):
        wa_client.download("M1")
    assert len(graph[0]) == 1


def test_no_network_is_a_whatsapp_error(graph, monkeypatch):
    def offline(*args, **kwargs):
        raise httpx.ConnectError("no network")
    monkeypatch.setattr(wa_client.httpx, "request", offline)
    wa_client.show_typing("wamid.1")  # only a courtesy: no error
    with pytest.raises(wa_client.WhatsAppError):
        wa_client.send_text("919812345678", "hello")


def test_send_text_needs_credentials(monkeypatch):
    monkeypatch.setattr(wa_client, "get_settings", lambda: make_settings(whatsapp_token=None))
    with pytest.raises(wa_client.WhatsAppError):
        wa_client.send_text("919812345678", "hello")
