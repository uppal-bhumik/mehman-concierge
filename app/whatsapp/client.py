"""Talks to WhatsApp: sends replies, and fetches the files people sent.

Plain HTTP calls to Meta's Graph API. Knows nothing about travel: it only moves text and
files between us and a phone number.
"""

import logging

import httpx

from app.config import get_settings
from app.uploads.files import MAX_BYTES, UploadProblem

log = logging.getLogger(__name__)

GRAPH = "https://graph.facebook.com"
MAX_TEXT = 4096  # characters in one WhatsApp message


class WhatsAppError(Exception):
    """Meta refused, or couldn't be reached."""


# ---------- sending ----------


def send_text(to: str, body: str) -> None:
    """Send text to a WhatsApp number (digits only, with country code). A very long one goes
    out as several messages."""
    for part in split(body):
        post_message({"to": to, "type": "text", "text": {"body": part}})
    log.info("Sent reply to …%s", to[-4:])


def split(body: str) -> list[str]:
    """Cut between lines where possible, never in the middle of a price."""
    parts = []
    while len(body) > MAX_TEXT:
        room = body[:MAX_TEXT]
        cut = max(room.rfind("\n\n"), 0) or max(room.rfind("\n"), 0) or max(room.rfind(" "), 0) or MAX_TEXT
        parts.append(body[:cut])
        body = body[cut:].lstrip()
    return [*parts, body]


def send_list(to: str, body: str, button: str, rows: list[dict[str, str]]) -> None:
    """A message with a button that opens a list to tap. Each row has an id, which comes back to
    us when they tap it, a title (up to 24 letters) and a description (up to 72)."""
    post_message({"to": to, "type": "interactive", "interactive": {
        "type": "list", "body": {"text": body},
        "action": {"button": button, "sections": [{"rows": rows}]}}})
    log.info("Sent a list to …%s", to[-4:])


def show_typing(message_id: str) -> None:
    """Blue ticks and "typing…" for up to 25 seconds. Only a courtesy, so it may fail quietly."""
    try:
        post_message({"status": "read", "message_id": message_id, "typing_indicator": {"type": "text"}})
    except WhatsAppError as e:
        log.warning("Could not show typing: %s", e)


def post_message(message: dict) -> None:
    number = get_settings().whatsapp_phone_number_id
    call("POST", f"{number}/messages", json={"messaging_product": "whatsapp"} | message)


# ---------- receiving files ----------


def download(media_id: str) -> bytes:
    """The photo, PDF or recording behind an id. Two steps: ask where it is, then fetch it. The
    address works for 5 minutes only, so we never keep it.

    Raises UploadProblem if it is too big. We stop as soon as we know, not after downloading it.
    """
    info = call("GET", media_id).json()
    if int(info.get("file_size") or 0) > MAX_BYTES:
        raise UploadProblem("file_too_big")
    url = str(info.get("url"))
    if not url.startswith("https://"):  # our key goes along with this request
        raise WhatsAppError("no usable address for a file")
    data = bytearray()
    try:
        with httpx.stream("GET", url, headers=headers(), timeout=30) as response:
            if response.status_code != 200:
                raise WhatsAppError(f"could not fetch a file: {response.status_code}")
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise UploadProblem("file_too_big")
    except httpx.HTTPError as e:
        raise WhatsAppError(f"could not fetch a file: {type(e).__name__}") from e
    return bytes(data)


# ---------- shared ----------


def headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {get_settings().whatsapp_token}"}


def call(method: str, path: str, json: dict | None = None) -> httpx.Response:
    s = get_settings()
    if not (s.whatsapp_token and s.whatsapp_phone_number_id):
        raise WhatsAppError("WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID must be set in .env")
    try:
        response = httpx.request(method, f"{GRAPH}/{s.whatsapp_api_version}/{path}",
                                 headers=headers(), json=json, timeout=15)
    except httpx.HTTPError as e:
        raise WhatsAppError(f"could not reach WhatsApp: {type(e).__name__}") from e
    if response.status_code != 200:
        # Meta explains the problem in the body (expired token, number not allowed, ...)
        raise WhatsAppError(f"{response.status_code}: {response.text[:500]}")
    return response
