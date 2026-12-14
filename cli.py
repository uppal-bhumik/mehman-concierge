"""Chat with the bot in your terminal, no WhatsApp needed.

Run:  python cli.py
Type 'new trip' to start over, 'quit' to exit.
"""

import sys

from app.agent.conversation import handle_message
from app.agent.replies import WELCOME
from app.store import get_store

USER_ID = "cli-user"  # on WhatsApp this will be the sender's phone number


def main() -> None:
    # Windows terminals may not print ₹, ✈️ or → without this
    sys.stdout.reconfigure(encoding="utf-8")

    store = get_store()  # the same file as last time, so it remembers you
    print(f"Bot: {WELCOME}\n")

    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):  # Ctrl+D / Ctrl+C
            break
        if text.lower() in {"quit", "exit"}:
            break
        if not text:
            continue
        print(f"\nBot: {handle_message(USER_ID, text, store)}\n")

    print("Bye! ✈️")


if __name__ == "__main__":
    main()
