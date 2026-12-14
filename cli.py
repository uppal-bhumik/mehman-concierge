"""Chat with the bot in your terminal, no WhatsApp needed.

Run:  python cli.py
Type 'new trip' to start over, 'quit' to exit.
Send a ticket or a photo:  send C:\\Downloads\\ticket.pdf  (add a caption after it if you like;
put the path in "quotes" if it has spaces).
"""

import re
import sys
from pathlib import Path

from app.agent.conversation import handle_message, opening
from app.store import get_store

USER_ID = "cli-user"  # on WhatsApp this will be the sender's phone number


def main() -> None:
    # Windows terminals may not print ₹, ✈️ or → without this
    sys.stdout.reconfigure(encoding="utf-8")

    store = get_store()  # the same file as last time, so it remembers you
    print(f"Bot: {opening(USER_ID, store)}\n")

    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):  # Ctrl+D / Ctrl+C
            break
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue
        upload = None
        sending = re.match(r'send\s+("[^"]+"|\S+)\s*(.*)', text, re.IGNORECASE)
        if sending and Path(sending[1].strip('"')).is_file():
            upload, text = Path(sending[1].strip('"')).read_bytes(), sending[2]
        print(f"\nBot: {handle_message(USER_ID, text, store, upload=upload)}\n")

    print("Bye! ✈️")


if __name__ == "__main__":
    main()
