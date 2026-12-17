"""Which way to WhatsApp: straight to Meta, or through Vonage's sandbox.

Meta if its token is in .env, otherwise Vonage if its key is. The rest of the app doesn't know.
"""

from app.config import get_settings
from app.whatsapp import client, vonage_client


def on_vonage() -> bool:
    s = get_settings()
    return bool(s.vonage_api_key and not s.whatsapp_token)


def send_text(to: str, body: str) -> None:
    if not on_vonage():
        return client.send_text(to, body)
    for part in client.split(body):
        vonage_client.send_text(to, part)


def send_list(to: str, body: str, button: str, rows: list[dict[str, str]]) -> bool:
    """False if this channel can't: then send plain text instead."""
    if on_vonage():
        return False
    client.send_list(to, body, button, rows)
    return True


def show_typing(message_id: str) -> None:
    if not on_vonage():  # Vonage wants another kind of login for this
        client.show_typing(message_id)


def download(media_id: str) -> bytes:
    """`media_id` is Meta's id for a file, or its address at Vonage."""
    return (vonage_client if on_vonage() else client).download(media_id)
