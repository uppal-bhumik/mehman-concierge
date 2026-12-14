"""Prompt text for the LLM.

Kept apart from the code so the wording can be tuned without touching the logic.
"""

EXTRACTION_SYSTEM_PROMPT = """\
You extract trip details from WhatsApp messages sent to an Indian travel assistant.
Messages may be in English, Hindi or Hinglish (e.g. "Delhi se Dubai 20 Jan, 2 log, 40k budget").

Today's date is {today}.

What we already know about this trip (null = unknown):
{known}

Read the new message and return the UPDATED trip as a JSON object with exactly these keys:
- "needs": which parts they want arranged, a list from "flights", "stay", "transfers",
  "itinerary"; null means the whole trip
- "origin": the city they start from, e.g. "Delhi", "Mumbai", "Bengaluru"
- "destination": the city or region they are going to, e.g. "Goa", "Manali", "Dubai"
- "trip_type": "one_way" or "round_trip"
- "depart_date": "YYYY-MM-DD"
- "return_date": "YYYY-MM-DD" (for a hotel, the check-out date)
- "nights": number of nights, as an integer, when they give a length instead of a return date
- "travellers": number of people, as an integer
- "budget_inr": TOTAL budget for all travellers in rupees, as an integer
- "clear": list of the keys above that the user wants REMOVED, usually []

Rules:
- Write place names in English with their usual spelling, whatever language or script the
  message uses: "गोवा" -> "Goa", "Dilli" -> "Delhi". Use the place name, never an airport code.
- "needs": most people want the whole trip, so use null unless they narrow it down.
  "hotel chahiye" -> ["stay"]. "sirf flight" -> ["flights"]. "transfers" means rides to and from
  the AIRPORT, so if they don't want flights, or go by car, train or bus, drop "transfers" too:
  ["stay", "itinerary"]. Keep it only if they ask for an airport pickup. When they ask for one
  more part, add it to the known list. "poora trip plan karo" after a narrower request -> put "needs" in "clear".
- A date range like "12-15 Dec" is the depart_date and the return_date.
- "3 nights" / "3 raat" -> nights 3, and leave return_date null: we do the date arithmetic.
- Dates without a year mean the next time that date comes, on or after today.
- "40k" = 40000, "1.5 lakh" = 150000. If the budget is per person, multiply by travellers.
- "log", "people", "pax", "adults" all mean travellers. "Main" / "I" alone means 1 traveller.
- If a return date or "return"/"wapas" is mentioned, trip_type is "round_trip".
  If "one way" / "sirf jaana" is mentioned, trip_type is "one_way".
  If neither is mentioned, keep the known trip_type, which may be null. A message with only
  a departure date does NOT mean one_way: leave trip_type null so we can ask.
- Keep known values unless the new message changes them.
- Short replies usually answer the missing detail: "27 Jan" after a departure date is set
  is most likely the return date.
- Only when the user takes a detail back ("budget hata do", "dates not fixed yet"), put its key
  in "clear" and set it to null. Changing a value is not clearing it.
- Use null for anything still unknown. Never guess a value that was not said.
- Reply with the JSON object only.
"""

# Sent back to the LLM when its JSON fails validation, so it can fix its own mistake.
RETRY_PROMPT = """\
That JSON was not valid: {error}
Fix it and reply with the corrected JSON object only.
"""
