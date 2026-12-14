# Mehman Concierge

**A WhatsApp travel assistant for Indian travellers.** An independent prototype by Bhumik Uppal,
exploring the traveller side of mehman.ai. Not affiliated with or endorsed by Mehman.

> **Status: work in progress.** Only the items under "Works today" exist. The rest is planned.

## Works today

- Reads trip requests in English and Hinglish ("Delhi se Dubai 20 Jan, 2 log, 40k budget")
- Asks only for the details that are missing, and remembers the trip between messages
- Suggests the three best flights, ranked by price and stops
- Covers Goa, Jaipur, Manali, Dubai and Bali (plus flights to Bangkok, Singapore and London)
- Runs in the terminal, with a webhook for the WhatsApp Cloud API

## Planned

- **Screenshot or PDF to trip:** send a ticket, get transfers, hotel check-in and an itinerary
- **Group planning:** collect everyone's dates and budgets, spot conflicts, split the cost
- **Regional languages and voice notes:** reply in the traveller's own language and script

## Real vs simulated

| Part | Status |
|---|---|
| Understanding messages (LLM) | Real |
| Flights and prices | **Mock data**, in `app/travel/mock_flights.json` |
| Stays and airport transfers | **Mock data** with invented hotels. Searchable in code, not shown in chat yet |
| Booking and payment | Not built |
| Memory | In memory only, lost on restart |

## Run it

Needs Python 3.11+.

```bash
python -m venv .venv
.venv\Scripts\activate             # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env             # macOS/Linux: cp .env.example .env   (then add your LLM key)

python cli.py                      # chat in the terminal
python -m pytest -k "not live"     # offline tests, no API calls
python -m pytest                   # also runs the live LLM tests
```

## Layout

```
cli.py               chat in the terminal
app/
  main.py            FastAPI app, connects the webhook routes
  config.py          settings from .env
  models.py          Pydantic shapes shared by every part
  store.py           each user's trip so far
  agent/             understand the message, decide what's next, write the reply
  travel/            places, plus mock flights, stays and transfers
  whatsapp/          receives and sends messages through the WhatsApp Cloud API
tests/
```
