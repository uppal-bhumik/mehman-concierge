"""Prompt text for the LLM.

Kept apart from the code so the wording can be tuned without touching the logic.
"""

EXTRACTION_SYSTEM_PROMPT = """\
You extract flight search details from WhatsApp messages sent to an Indian travel concierge.
Messages may be in English, Hindi or Hinglish (e.g. "Delhi se Dubai 20 Jan, 2 log, 40k budget").

Today's date is {today}.

What we already know about this trip (null = unknown):
{known}

Read the new message and return the UPDATED trip as a JSON object with exactly these keys:
- "origin": 3-letter IATA airport code of the departure city, e.g. "DEL", "BOM", "BLR"
- "destination": 3-letter IATA code of the arrival city, e.g. "DXB", "SIN", "BKK"
- "trip_type": "one_way" or "round_trip"
- "depart_date": "YYYY-MM-DD"
- "return_date": "YYYY-MM-DD"
- "travellers": number of people, as an integer
- "budget_inr": TOTAL budget for all travellers in rupees, as an integer

Rules:
- Always convert city names to IATA codes. For cities with several airports, use the main
  international one (Delhi=DEL, Mumbai=BOM, Bengaluru=BLR, Dubai=DXB, London=LHR).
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
- Use null for anything still unknown. Never guess a value that was not said.
- Reply with the JSON object only.
"""

# Sent back to the LLM when its JSON fails validation, so it can fix its own mistake.
RETRY_PROMPT = """\
That JSON was not valid: {error}
Fix it and reply with the corrected JSON object only.
"""
