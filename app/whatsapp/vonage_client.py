"""The same job as client.py, through Vonage's free WhatsApp sandbox: no Meta account needed.

Its limits: 100 messages a month, one a second, and only phones that joined the sandbox.
"""

import logging
import threading
import time
from urllib.parse import urlsplit

import httpx

from app.config import get_settings
from app.uploads.files import MAX_BYTES, UploadProblem
from app.whatsapp.client import WhatsAppError

log = logging.getLogger(__name__)

SECONDS_BETWEEN = 1.1
THEIR_HOSTS = ("nexmo.com", "vonage.com")  # Nexmo is Vonage's old name
_one_at_a_time = threading.Lock()


def send_text(to: str, body: str) -> None:
    """Send one message of up to 4096 characters."""
    s = get_settings()
    with _one_at_a_time:  # news to a group goes out in a burst, and they refuse more than one a second
        try:
            response = httpx.post(s.vonage_messages_url, auth=login(), timeout=15, json={
                "from": s.vonage_sandbox_number, "to": to, "channel": "whatsapp",
                "message_type": "text", "text": body})
        except httpx.HTTPError as e:
            raise WhatsAppError(f"could not reach Vonage: {type(e).__name__}") from e
        finally:
            time.sleep(SECONDS_BETWEEN)
    if response.status_code == 429:
        raise WhatsAppError("429 from Vonage: most likely the sandbox's 100 messages a month are used up")
    if response.status_code not in (200, 202):
        # They explain the problem in the body (wrong secret, phone hasn't joined the sandbox, ...)
        raise WhatsAppError(f"{response.status_code}: {response.text[:500]}")
    log.info("Sent reply to …%s", to[-4:])


def download(url: str) -> bytes:
    """The photo, PDF or recording at an address Vonage sent us.

    Only from Vonage itself: our key goes along, and the address came from outside.
    Raises UploadProblem if the file is too big.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not any(host == h or host.endswith(f".{h}") for h in THEIR_HOSTS):
        raise WhatsAppError(f"a file at an address that isn't Vonage's: {host!r}")
    data = bytearray()
    try:
        with httpx.stream("GET", url, auth=login(), timeout=30, follow_redirects=True) as response:
            if response.status_code != 200:
                raise WhatsAppError(f"could not fetch a file from {host}: {response.status_code}")
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise UploadProblem("file_too_big")
    except httpx.HTTPError as e:
        raise WhatsAppError(f"could not fetch a file: {type(e).__name__}") from e
    return bytes(data)


def login() -> tuple[str, str]:
    s = get_settings()
    if not (s.vonage_api_key and s.vonage_api_secret):
        raise WhatsAppError("VONAGE_API_KEY and VONAGE_API_SECRET must be set in .env")
    return s.vonage_api_key, s.vonage_api_secret
