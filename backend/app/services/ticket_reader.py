"""Reads a travel ticket (PDF or image) with Gemini, for the Travel Desk's upload form: the PNR or
booking reference, who it's with, the route and date it's for, and the fare paid — and every
journey on it, since one ticket often covers a round trip or several legs. Same models and
key as invoice extraction (invoice_gemini_extraction)."""

from __future__ import annotations

import json
import logging
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from google import genai
from google.genai import types

from app.services.invoice_gemini_extraction import _parse_json_response

logger = logging.getLogger(__name__)

TICKET_PROMPT = """\
You are reading a travel ticket or booking confirmation (flight, train or bus) from the attached file.
Return JSON with exactly these keys:
{
  "pnr": "the PNR / booking reference / ticket number the traveller would quote, or empty string",
  "provider": "who the journey is with, e.g. IndiGo, Air India, Indian Railways (IRCTC), a bus operator, or empty",
  "mode": "FLIGHT, TRAIN, BUS or empty",
  "from_city": "city the journey starts in (city name, not the station or airport code), or empty",
  "to_city": "city the journey ends in (city name), or empty",
  "travel_date": "YYYY-MM-DD date of departure, or empty",
  "amount": "total fare paid as printed on the ticket, digits only like 1850.00, or empty",
  "currency": "currency of that amount, e.g. INR, or empty",
  "journeys": [
    {
      "mode": "FLIGHT, TRAIN, BUS or empty",
      "from_city": "city this journey starts in, or empty",
      "to_city": "city this journey ends in, or empty",
      "travel_date": "YYYY-MM-DD date this journey departs, or empty",
      "amount": "the fare printed for THIS journey only, digits only, or empty"
    }
  ],
  "confidence": 0-100
}
Rules:
- Indian Railways tickets: the 10-digit PNR is the pnr; provider is "Indian Railways (IRCTC)".
- Flights: use the airline's booking reference (PNR, usually 6 letters/digits), not the e-ticket number.
- If the document has several journeys (a round trip, onward + return, or several legs), the top-level
  from_city, to_city, travel_date and mode describe the first one, and "journeys" lists every one
  in order, the first included. A connecting flight with a change of plane on the way to one
  destination is ONE journey (from where it starts to where it finally ends), not two.
- A journey's amount: only when the document prints a separate fare for that journey. When it
  shows one fare for all of them, leave every journey's amount empty (the total goes in "amount").
- amount: the total fare paid for the whole ticket (including taxes and fees), as printed — the grand
  total when there is one. Never work it out yourself.
- The rupee sign is sometimes drawn as a box or another odd character when the PDF's font lacks it:
  the number next to it is still the fare. Give it, with currency "INR" if the booking is Indian.
- Use empty strings for anything you can't see. Never guess a PNR or an amount.
"""


_RUPEE_WORDS = {"INR", "RS", "RS.", "₹", "RUPEE", "RUPEES"}
# Signs of a fare in another currency. Anything else around the number (a ₹ the PDF's font drew as
# a box "■", "/-", "Rs", "INR") is taken as rupees.
_FOREIGN_SIGN = re.compile(r"[$€£¥₩₽฿₫₱]|\b(?!INR\b)[A-Z]{3}\b")
_RUPEE_MARK = re.compile(r"(?i)\b(?:inr|rs\b\.?|rupees?)|₹|/-\s*$")
# Leading symbols other than a minus sign ("■", "~"), and trailing symbols.
_EDGE_JUNK = re.compile(r"^[^\w\-.]+|[^\w.]+$")


def ticket_amount_from_reply(amount: Any, currency: Any) -> str:
    """The fare as a plain rupee amount ("1850.00"), or "" when the ticket didn't show one we can use:
    missing, not one positive number, or in another currency (the desk types those in)."""
    cur = str(currency or "").strip().upper()
    if cur and cur not in _RUPEE_WORDS and _FOREIGN_SIGN.search(cur):
        return ""
    raw = str(amount or "").strip()
    if _FOREIGN_SIGN.search(raw.upper()):
        return ""
    text = _EDGE_JUNK.sub("", _RUPEE_MARK.sub(" ", raw).strip()).replace(",", "")
    try:
        value = Decimal(text)
    except InvalidOperation:
        return ""
    if not value.is_finite() or value <= 0 or value >= Decimal("10000000000"):
        return ""
    return str(value.quantize(Decimal("0.01")))


MAX_JOURNEYS = 12


def _journeys_from_reply(raw: Any, currency: Any) -> list[dict[str, str]]:
    """Every journey the ticket lists (at most MAX_JOURNEYS), cleaned up. A journey's amount only
    when the ticket printed one for it, in rupees (ticket_amount_from_reply)."""
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:MAX_JOURNEYS]:
        if not isinstance(item, dict):
            continue
        journey = {
            "mode": str(item.get("mode") or "").strip().upper()[:16],
            "from_city": str(item.get("from_city") or "").strip()[:128],
            "to_city": str(item.get("to_city") or "").strip()[:128],
            "travel_date": str(item.get("travel_date") or "").strip()[:10],
            "amount": ticket_amount_from_reply(item.get("amount"), currency),
        }
        if journey["from_city"] or journey["to_city"] or journey["travel_date"]:
            out.append(journey)
    return out


def ticket_fields_from_reply(data: dict[str, Any]) -> dict[str, Any]:
    """The fields the desk's form uses, cleaned up from Gemini's JSON reply. `journeys`: every
    journey on the ticket (a round trip or multi-leg booking is often one ticket), at least the
    top-level one when the reply didn't list them."""
    journeys = _journeys_from_reply(data.get("journeys"), data.get("currency"))
    first = {
        "mode": str(data.get("mode") or "").strip().upper()[:16],
        "from_city": str(data.get("from_city") or "").strip()[:128],
        "to_city": str(data.get("to_city") or "").strip()[:128],
        "travel_date": str(data.get("travel_date") or "").strip()[:10],
        "amount": "",
    }
    if not journeys and (first["from_city"] or first["to_city"] or first["travel_date"]):
        journeys = [first]
    return {
        "journeys": journeys,
        "pnr": str(data.get("pnr") or "").strip()[:128],
        "provider": str(data.get("provider") or "").strip()[:64],
        "mode": str(data.get("mode") or "").strip().upper()[:16],
        "from_city": str(data.get("from_city") or "").strip()[:128],
        "to_city": str(data.get("to_city") or "").strip()[:128],
        "travel_date": str(data.get("travel_date") or "").strip()[:10],
        "amount": ticket_amount_from_reply(data.get("amount"), data.get("currency")),
        "confidence": int(data.get("confidence") or 0),
    }


def read_ticket_sync(file_bytes: bytes, content_type: str, *, api_key: str, models: list[str]) -> dict[str, Any]:
    """Tries each model in turn. Raises if none of them can read the ticket."""
    client = genai.Client(api_key=api_key)
    last_err: Exception | None = None
    for model in [m.strip() for m in models if m and m.strip()]:
        try:
            response = client.models.generate_content(
                model=model,
                contents=[
                    types.Part.from_bytes(data=file_bytes, mime_type=content_type),
                    types.Part.from_text(text=TICKET_PROMPT),
                ],
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    max_output_tokens=2048,
                    response_mime_type="application/json",
                    thinking_config=types.ThinkingConfig(thinking_budget=512),
                ),
            )
            return ticket_fields_from_reply(_parse_json_response(response.text or ""))
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            last_err = e
            logger.warning("Ticket reading returned unusable JSON for model %s: %s", model, e)
        except Exception as e:  # noqa: BLE001 — any API failure: try the next model
            last_err = e
            logger.warning("Ticket reading failed for model %s: %s", model, e)
    raise RuntimeError(f"Couldn't read the ticket: {last_err}")
