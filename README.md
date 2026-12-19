# Mehman Concierge

**A WhatsApp travel assistant for Indian travellers.** An independent prototype by Bhumik Uppal,
exploring the traveller side of mehman.ai. Not affiliated with or endorsed by Mehman.

**[Watch the 5-minute demo](https://www.loom.com/share/5105a79129504c3aacc36522c886a098)**: on real WhatsApp, a
beach photo and a voice note become a full Goa trip, a delayed flight moves the cab, and the plan is
sent on in Gujarati.

> **Status: working prototype.** The conversation, planning and file reading are real. Flights, hotels and
> bookings are not: see [Real vs simulated](#real-vs-simulated).

## What it does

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
- Runs in the terminal, and on WhatsApp through Vonage's sandbox or Meta's Cloud API: text, photos, PDFs
  and voice notes

## How it decides

The model decides *what to do*, code decides *what is true*, the traveller decides *what gets booked*.

```
message, voice note, photo or PDF
   → turned into text, or into checked ticket details
   → agent: a model that picks tools (update the trip, search stays, report a delay...)
        tools are plain code: they search, add up prices and write the plan
   → checkpoint 1, facts (code): totals add up, rides fit the flights, every number came from a tool
   → checkpoint 2, good sense (second model): does this plan suit these people? Advice only
   → reply, in their language
   → checkpoint 3, approval: booking happens only when code reads a typed, clear yes
```

If the model's own sentence fails the checks twice, the traveller gets the code-written plan without it.

## How accurate is it?

Measured on 17 December 2026 with `gemini-3.5-flash-lite`, using `python eval.py`. Typed messages go through
the whole bot; voice notes and files measure the reading step:

| | Tried | Completely right | Details right |
|---|---|---|---|
| **First message → trip** | 21 | 19 | 129 of 131 (98%) |
| **Changing a plan** | 8 | 8 | 13 of 13 (100%) |
| **Joining a group** | 7 | 6 | 24 of 25 (96%) |
| **Voice note → text** | 9 | 7 | 44 of 47 (94%) |
| **Tickets and photos** | 17 | 17 | 154 of 154 (100%) |
| English | 9 | 7 | 31 of 33 (94%) |
| Hinglish | 9 | 8 | 37 of 38 (97%) |
| Hindi | 6 | 5 | 29 of 30 (97%) |
| Gujarati | 6 | 6 | 31 of 31 (100%) |
| Marathi | 5 | 5 | 28 of 28 (100%) |
| Punjabi | 5 | 5 | 28 of 28 (100%) |
| Tamil | 5 | 4 | 26 of 28 (93%) |

A language row counts everything typed or spoken in that language. Every miss is listed in `results/`. They are:

- "Sometime in March" became 1 March instead of a question about the day.
- A Hindi "husband and wife" wasn't counted as 2 people (the bot then asks).
- Someone joining a group "with my wife" was also noted as wanting a private room.
- The Tamil voice note came back with "Goa" and "February" in English letters.
- A voice note that tries to give the bot orders lost its first words. The trip in it was still right.

How far to trust this:

- **The set is small and made up by us:** clean tickets, a computer voice, messages we wrote ourselves.
  Real people, noisy streets and crumpled tickets will do worse.
- **It is not a blind test.** The right answers were written before the first run, but that run's mistakes
  were used to fix the bot and two faults in the measuring. First results were lower. First messages and
  voice notes were measured again after those fixes. One rule was added after all runs, for "3 nights,
  between 20 and 28 January".
- Some things are tested but not scored here: the quality of the wording, and translations, which still
  need native speakers.
- The model is a small free-tier one. The same message can come out differently another day.

## Real vs simulated

| Part | Status |
|---|---|
| Understanding messages and choosing tools (LLM) | Real |
| Flights and prices | **Mock data**, in `app/travel/mock_flights.json` |
| Stays and airport rides | **Mock data**, invented hotels and prices |
| Day-by-day ideas | Hand-written list of real sights. Opening hours aren't checked |
| Translations | Real, but **not yet checked by native speakers**. Machine translated, then corrected by AI. Code fills in every price and time |
| Reading tickets and photos (vision LLM) | Real. The file goes to the LLM provider and isn't stored; we keep the flights, booking code and passenger count, no names. Tested only on made-up tickets |
| Voice notes | Real. The recording goes to the LLM provider and isn't stored. Scored only on 9 short recordings of a computer voice. Real voice notes from one person worked in the demo, but **other voices, noise and strong accents are untested** |
| WhatsApp | Through Vonage's sandbox or straight to Meta. The Vonage route works on a real phone, as in the demo. **The Meta route was only tested against a pretend WhatsApp.** People who hide their number behind a WhatsApp username can't be answered yet |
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
python eval.py                     # measure accuracy with the real model; carries on where it stopped
python eval.py --table             # only show the last results
python -m pytest -k "not live"     # offline tests, no API calls
python -m pytest                   # also runs the live LLM tests
```

### On WhatsApp

**The quick way: Vonage's free sandbox.** 100 messages a month, and only for phones that joined it.

1. Put `VONAGE_API_KEY` and `VONAGE_API_SECRET` in `.env` and leave `WHATSAPP_TOKEN` empty.
   `python scripts/check_whatsapp.py` tells you if they are right. It sends nothing.
2. On Vonage's [Sandbox page](https://dashboard.nexmo.com/messages/sandbox), join with your phone.
3. `uvicorn app.main:app --port 8000`, and in a second terminal
   `cloudflared tunnel --url http://localhost:8000`, which prints a public address.
4. On the Sandbox page set the inbound webhook to `https://<that address>/vonage/inbound` and the status
   webhook to `https://<that address>/vonage/status`. The address changes each time the tunnel restarts.
5. Send "hi" to the sandbox number.

**Straight to Meta**, with a list to tap for the language and "typing…":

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
  whatsapp/          receives and sends messages, through Meta or Vonage's sandbox
scripts/
  check_whatsapp.py      are the WhatsApp keys right?
  make_test_uploads.py   makes the sample tickets in tests/uploads/
  make_test_voice.py     makes the sample voice notes in tests/voice/
  translate_phrases.py   fills in missing translations, for adding texts or a language
eval.py              measures accuracy with the real model
results/             what eval.py found, per model, with every miss
tests/
```
