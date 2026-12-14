"""Chat with the bot in your terminal, no WhatsApp needed.

Run:  python cli.py
Type 'new trip' to start over, 'quit' to exit.
Send a ticket, a photo or a voice note:  send C:\\Downloads\\ticket.pdf  (add a caption after it if you like;
put the path in "quotes" if it has spaces).
Play a group: type  as rahul  to become someone else, with a separate chat, and  as me  to go back.
"""

import re
import sys
from pathlib import Path

from app.agent.conversation import handle_message, opening
from app.store import get_store

USER_ID = "cli-user"  # on WhatsApp this will be the sender's phone number


def print_news(store) -> None:
    """On WhatsApp these would arrive on the other people's phones."""
    for user_id, text in store.take_news(anyone=True):
        print(f"📲 To {user_id.removeprefix('cli-')}:\n{text}\n")


def main() -> None:
    # Windows terminals may not print ₹, ✈️ or → without this
    sys.stdout.reconfigure(encoding="utf-8")

    store = get_store()  # the same file as last time, so it remembers you
    print(f"Bot: {opening(USER_ID, store)}\n")

    user_id, name = USER_ID, None
    while True:
        try:
            text = input(f"{name or 'You'}: ").strip()
        except (EOFError, KeyboardInterrupt):  # Ctrl+D / Ctrl+C
            break
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue
        switch = re.fullmatch(r"as (\w+)", text, re.IGNORECASE)
        if switch:
            me = switch[1].lower() == "me"
            user_id, name = (USER_ID, None) if me else (f"cli-{switch[1].lower()}", switch[1].title())
            continue
        upload = None
        sending = re.match(r'send\s+("[^"]+"|\S+)\s*(.*)', text, re.IGNORECASE)
        if sending and Path(sending[1].strip('"')).is_file():
            upload, text = Path(sending[1].strip('"')).read_bytes(), sending[2]
        print(f"\nBot: {handle_message(user_id, text, store, upload=upload, name=name)}\n")
        print_news(store)

    print("Bye! ✈️")


if __name__ == "__main__":
    main()
