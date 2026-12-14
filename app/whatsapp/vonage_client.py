"""Sends WhatsApp replies through the Vonage Messages API.

One JSON POST per message, logged in with the API key + secret (HTTP Basic auth).
Knows nothing about flights: it delivers a piece of text.
"""

import logging

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

MAX_TEXT = 4096  # WhatsApp's limit per message


class VonageError(Exception):
    """Vonage refused to send the message."""


def send_whatsapp(from_: str, to: str, text: str) -> None:
    """Send a WhatsApp text. Numbers are digits with country code, no '+': '919812345678'."""
    s = get_settings()
    if not (s.vonage_api_key and s.vonage_api_secret):
        raise VonageError("VONAGE_API_KEY and VONAGE_API_SECRET must be set in .env")

    response = httpx.post(
        s.vonage_messages_url,
        auth=(s.vonage_api_key, s.vonage_api_secret),
        json={
            "from": from_,
            "to": to,
            "channel": "whatsapp",
            "message_type": "text",
            "text": text[:MAX_TEXT],
        },
        timeout=15,
    )
    if response.status_code not in (200, 202):
        # Vonage explains the problem in the body (bad secret, number not allow-listed, ...)
        raise VonageError(f"{response.status_code}: {response.text[:500]}")
    log.info("Sent Vonage reply to %s", to)
