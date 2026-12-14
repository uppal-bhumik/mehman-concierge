"""Sends replies back to the user on WhatsApp.

One HTTP POST to Meta's Graph API per message. Knows nothing about flights:
it just delivers a piece of text to a phone number.
"""

import logging

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


class WhatsAppError(Exception):
    """Meta refused to send the message."""


def send_text(to: str, body: str) -> None:
    """Send a text message to a WhatsApp number (digits only, with country code)."""
    s = get_settings()
    if not (s.whatsapp_token and s.whatsapp_phone_number_id):
        raise WhatsAppError("WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID must be set in .env")

    url = f"https://graph.facebook.com/{s.whatsapp_api_version}/{s.whatsapp_phone_number_id}/messages"
    response = httpx.post(
        url,
        headers={"Authorization": f"Bearer {s.whatsapp_token}"},
        json={
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": body[:4096]},  # WhatsApp's limit per message
        },
        timeout=15,
    )
    if response.status_code != 200:
        # Meta explains the problem in the body (expired token, number not allowed, ...)
        raise WhatsAppError(f"{response.status_code}: {response.text[:500]}")
    log.info("Sent reply to …%s", to[-4:])
