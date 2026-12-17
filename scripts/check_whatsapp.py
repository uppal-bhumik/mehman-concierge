"""Are the WhatsApp keys in .env right? Sends nothing to anyone.

    python scripts/check_whatsapp.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))  # so "app" is found when run from anywhere

import httpx  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.whatsapp.channel import on_vonage  # noqa: E402
from app.whatsapp.client import WhatsAppError, call  # noqa: E402
from app.whatsapp.vonage_client import login  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    s = get_settings()
    if on_vonage():
        return check_vonage()
    for name in ("whatsapp_token", "whatsapp_phone_number_id", "whatsapp_verify_token", "whatsapp_app_secret"):
        print(f"{'✅' if getattr(s, name) else '❌ missing:'} {name.upper()}")  # never the value
    try:
        info = call("GET", f"{s.whatsapp_phone_number_id}?fields=display_phone_number,verified_name").json()
    except WhatsAppError as e:
        print(f"❌ It doesn't work yet: {e}")
        sys.exit(1)
    print(f"✅ WhatsApp accepts the token. The bot's number: {info.get('display_phone_number')} "
          f"({info.get('verified_name')})")


def check_vonage() -> None:
    print("Using Vonage's sandbox")
    try:
        answer = httpx.get("https://rest.nexmo.com/account/get-balance", auth=login(), timeout=15)
    except (WhatsAppError, httpx.HTTPError) as e:
        print(f"❌ It doesn't work yet: {e}")
        sys.exit(1)
    if answer.status_code != 200:
        print(f"❌ Vonage refused the key or secret ({answer.status_code})")
        sys.exit(1)
    print(f"✅ Vonage accepts the keys. The bot's number: +{get_settings().vonage_sandbox_number}")


if __name__ == "__main__":
    main()
