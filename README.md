# Mehman Concierge

**A WhatsApp travel assistant for Indian travellers.** An independent prototype by Bhumik Uppal,
exploring the traveller side of mehman.ai. Not affiliated with or endorsed by Mehman.

> **Status: work in progress.** Only the items under "Works today" exist. The rest is planned.

## Works today

- **One message in, one plan out:** flights, stay, airport rides and a day-by-day itinerary, with a
  total and a per-person price ("Delhi se Goa 20 Jan, 3 nights, 5 log, 18k each")
- **One budget for the whole trip:** picks the best stay that fits after flights and rides, or says
  how far over the cheapest plan is
- **Plans only what you need:** "hotel chahiye" never gets asked about flights
- Times the pickup to the landing, and the drop-off to the flight home
- **An agent, not one LLM call:** a model decides which tools to use, so one message can change the
  dates *and* swap the hotel. Code checks every plan and every number before anything is sent
- **Send a ticket, get the rest of the trip:** a photo, scan or PDF of a flight ticket becomes the trip:
  cab timed to your real landing, hotel nights, day-by-day plan. Anything it can't read, it asks for
- **Send a photo of a place:** "this looks like Palolem Beach, Goa", with stays and ideas. If it isn't
  sure, it asks first
- **Plans for a group:** friends join with a code (`JOIN GOA7K2M`), each in their own chat and their own
  language. It finds dates that suit everyone (or says who can't come), plans flights from each
  person's city to one shared stay, runs a vote and splits the cost to the rupee. Nobody sees anyone
  else's budget, not even the model that answers them
- **Voice notes** in all seven languages: written down, then handled like a typed message. The reply starts
  with what it heard, so a wrong word is noticed. Booking and deleting always need a typed word
- **Visa note** for trips abroad (Indian passports), with the date it was checked and the official site
- **Checks that a plan suits the people:** a second model reviews it, so grandparents don't end up in a
  party hostel. If the better stay breaks the budget, the traveller decides
- **Books only on a clear YES:** code reads the yes, never a model. Bookings are simulated
- **Handles delays:** "wapasi ki flight 22:35 ho gayi" moves the airport cab to match, shows old and
  new times, and says if a day out no longer fits
- **Remembers people, with their say:** home city, food and past trips carry over to the next trip.
  *my details* shows what is stored and why, *forget me* deletes all of it
- **Seven languages:** asks which one you want first, keeps the whole chat in it, and remembers it for
  next time. English, Hindi, Hinglish, Gujarati, Marathi, Punjabi and Tamil. Type *language* or just ask
  to switch. Code checks that the model wrote in the right script
- Asks only for missing details, and remembers the trip between messages
- Covers Goa, Jaipur, Manali, Dubai and Bali (plus flights to Bangkok, Singapore and London)
- Runs in the terminal, and on WhatsApp through the Cloud API: text, photos, PDFs, voice notes, and a
  list to tap for the language

## Real vs simulated

| Part | Status |
|---|---|
| Understanding messages and choosing tools (LLM) | Real |
| Flights and prices | **Mock data**, in `app/travel/mock_flights.json` |
| Stays and airport rides | **Mock data**, invented hotels and prices |
| Day-by-day ideas | Hand-written list of real sights. Opening hours aren't checked |
| Translations | Real, but **not yet checked by native speakers**. Machine translated, then corrected by AI. Code fills in every price and time |
| Reading tickets and photos (vision LLM) | Real. The file goes to the LLM provider and isn't stored; we keep the flights, booking code and passenger count, no names. Tested only on made-up tickets |
| Voice notes | Real. The recording goes to the LLM provider and isn't stored. Tested only on 9 short recordings of a computer voice, **not yet on real people**, noise or strong accents |
| WhatsApp | Written to Meta's current docs and tested against a pretend WhatsApp. **Not yet tried on a real phone.** People who hide their number behind a WhatsApp username can't be answered yet |
| Visa notes | A small table checked by hand on 14 Dec 2026. Information only, not live |
| Flight delays | Told to us by the traveller. No live flight tracking |
| Booking | **Simulated.** No airline, hotel or payment is contacted |
| Group trips | A plan, a vote and a cost split. **Nothing can be booked for a group**, up to 9 people. Members message the bot privately: WhatsApp's own group chats need an Official Business Account. Anyone who has the code can join, and guessing codes isn't rate-limited yet |
| Memory | Real: SQLite file in `data/`. Survives restarts; one server process only |

## Run it

Needs Python 3.11+.

```bash
python -m venv .venv
.venv\Scripts\activate             # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env             # macOS/Linux: cp .env.example .env   (then add your LLM key)

python cli.py                      # chat in the terminal. To send a file or voice note: send C:\path\ticket.pdf
                                   # to play a group: "as rahul" to become Rahul, "as me" to go back
python eval.py                     # how accurately are tickets, photos and voice notes read? (uses the LLM)
python -m pytest -k "not live"     # offline tests, no API calls
python -m pytest                   # also runs the live LLM tests
```

### On WhatsApp

1. At [developers.facebook.com](https://developers.facebook.com) create an app, add WhatsApp, and on its
   *API Setup* page add your own phone as a test recipient.
2. Put these in `.env`: `WHATSAPP_TOKEN` and `WHATSAPP_PHONE_NUMBER_ID` (API Setup page),
   `WHATSAPP_APP_SECRET` (App settings, Basic) and `WHATSAPP_VERIFY_TOKEN` (any secret you make up).
   The token on the API Setup page stops working after about a day; for longer, make a system user token.
3. `python scripts/check_whatsapp.py` tells you if they are right. It sends nothing.
4. `uvicorn app.main:app --port 8000`, and in a second terminal
   `cloudflared tunnel --url http://localhost:8000`, which prints a public address.
5. On the app's WhatsApp *Configuration* page set the webhook to `https://<that address>/webhook` with your
   verify token, and subscribe to the **messages** field.
6. Send "hi" to the test number.

## Layout

```
cli.py               chat in the terminal
app/
  main.py            FastAPI app, connects the webhook routes
  config.py          settings from .env
  models.py          Pydantic shapes shared by every part
  language.py        the chosen language: fixed texts, and words like yes and no
  phrases/           one file per language
  store.py           memory in SQLite: chats, people, bookings, seen messages
  agent/             orchestrator (the agent loop), its tools, the three checkpoints, reply templates,
                     and group trips: joining, voting, news for the others
  uploads/           opens a photo, PDF or voice note, has a model read it, checks the result
  travel/            trip planner, group planner, places, plus mock flights, stays, rides and activities
  whatsapp/          receives and sends messages through the WhatsApp Cloud API
scripts/
  check_whatsapp.py      are the WhatsApp keys right?
  make_test_uploads.py   makes the sample tickets in tests/uploads/
  make_test_voice.py     makes the sample voice notes in tests/voice/
  translate_phrases.py   fills in missing translations, for adding texts or a language
eval.py              measures accuracy with the real model
tests/
```
