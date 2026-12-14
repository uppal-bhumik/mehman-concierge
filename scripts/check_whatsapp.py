"""Are the WhatsApp keys in .env right? Sends nothing to anyone.

    python scripts/check_whatsapp.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))  # so "app" is found when run from anywhere

from app.config import get_settings  # noqa: E402
from app.whatsapp.client import WhatsAppError, call  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    s = get_settings()
    for name in ("whatsapp_token", "whatsapp_phone_number_id", "whatsapp_verify_token", "whatsapp_app_secret"):
        print(f"{'✅' if getattr(s, name) else '❌ missing:'} {name.upper()}")  # never the value
    try:
        info = call("GET", f"{s.whatsapp_phone_number_id}?fields=display_phone_number,verified_name").json()
    except WhatsAppError as e:
        print(f"❌ It doesn't work yet: {e}")
        sys.exit(1)
    print(f"✅ WhatsApp accepts the token. The bot's number: {info.get('display_phone_number')} "
          f"({info.get('verified_name')})")


if __name__ == "__main__":
    main()
