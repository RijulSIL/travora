"""Reads the ticket options a travel agent pastes (text) or attaches (a screenshot or PDF of their
booking screen) with Gemini, into the rows of the booking conversation's options table
(agent_conversation_service). Used when the page's own table reader can't make sense of what was
pasted — a usual table (Flight No | From | Dep Date-Time | To | Arrival | Fare Type | Duration |
Class | Fare) is read in the browser, at no cost. Same models and key as ticket reading. Stores
nothing; the agent checks every row before sending."""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Any

from google import genai
from google.genai import types

from app.core.timezone import today_ist
from app.services.invoice_gemini_extraction import _parse_json_response

logger = logging.getLogger(__name__)

MAX_OPTIONS = 25

OPTIONS_PROMPT = """\
A travel agent is offering {mode_word} options for one journey: {from_city} to {to_city} on {travel_date}.
Read every option in the {source} and return JSON:
{{
  "options": [
    {{
      "name": "airline or train name, e.g. Air India, IndiGo, Air India Express, Lucknow Mail",
      "number": "flight or train number as shown, e.g. 2499, 6E 2134, 12229",
      "from_station": "departure airport/station as written, with terminal, e.g. Delhi (T3); no country",
      "depart_date": "YYYY-MM-DD",
      "depart_time": "HH:MM, 24-hour",
      "to_station": "arrival airport/station as written, e.g. Lucknow (T3); no country",
      "arrive_date": "YYYY-MM-DD",
      "arrive_time": "HH:MM, 24-hour",
      "fare_type": "e.g. Corporate Fare, Corporate Full Flex, Saver, Tatkal",
      "duration": "HH:MM",
      "travel_class": "e.g. Economy, Business, 3A, 2A, CC",
      "fare": "fare in rupees, digits only, e.g. 10309.00"
    }}
  ]
}}
Rules:
- One entry per option, in the order shown, at most {max_options}. Skip headings, greetings and signatures.
- Copy what is written. Never invent an option, a time or a fare; use "" for anything not shown.
- A date without a year is in {year}.
- If there are no options at all, return {{"options": []}}.
"""

_FIELD_LIMITS = {
    "name": 80, "number": 32, "from_station": 80, "to_station": 80,
    "fare_type": 60, "travel_class": 40,
}


def _clock(value: Any) -> str:
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", str(value or ""))
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m and int(m.group(1)) < 24 and int(m.group(2)) < 60 else ""


def _day(value: Any) -> str:
    try:
        return date.fromisoformat(str(value or "").strip()).isoformat()
    except ValueError:
        return ""


def _fare(value: Any) -> str:
    m = re.search(r"\d[\d,]*(?:\.\d{1,2})?", str(value or ""))
    if not m:
        return ""
    text = m.group(0).replace(",", "")
    return text if 0 < float(text) < 10_000_000 else ""


def options_from_reply(data: Any) -> list[dict[str, str]]:
    """Gemini's reply -> option rows for the form (strings; '' for anything missing or unusable).
    Rows with neither a name nor a number are dropped."""
    raw = data.get("options") if isinstance(data, dict) else None
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        row = {field: " ".join(str(item.get(field) or "").split())[:limit] for field, limit in _FIELD_LIMITS.items()}
        row["from_station"] = re.sub(r",\s*india$", "", row["from_station"], flags=re.I)
        row["to_station"] = re.sub(r",\s*india$", "", row["to_station"], flags=re.I)
        row.update(
            depart_date=_day(item.get("depart_date")),
            depart_time=_clock(item.get("depart_time")),
            arrive_date=_day(item.get("arrive_date")),
            arrive_time=_clock(item.get("arrive_time")),
            duration=_clock(item.get("duration")),
            fare_inr=_fare(item.get("fare")),
        )
        if row["name"] or row["number"]:
            out.append(row)
        if len(out) == MAX_OPTIONS:
            break
    return out


def read_options_sync(
    *,
    text: str | None,
    file_bytes: bytes | None,
    content_type: str | None,
    leg: dict,
    api_key: str,
    models: list[str],
) -> list[dict[str, str]]:
    """Tries each model in turn. Raises RuntimeError if none of them can read it."""
    travel_date = leg.get("travel_date")
    prompt = OPTIONS_PROMPT.format(
        mode_word="train" if leg.get("mode") == "TRAIN" else "flight",
        from_city=leg.get("from_city") or "?",
        to_city=leg.get("to_city") or "?",
        travel_date=travel_date.isoformat() if isinstance(travel_date, date) else (travel_date or "?"),
        source="attached file" if file_bytes else "text below",
        max_options=MAX_OPTIONS,
        year=travel_date.year if isinstance(travel_date, date) else today_ist().year,
    )
    contents: list = []
    if file_bytes:
        contents.append(types.Part.from_bytes(data=file_bytes, mime_type=content_type or "application/octet-stream"))
    contents.append(types.Part.from_text(text=prompt))
    if text:
        contents.append(types.Part.from_text(text=f"<pasted>\n{text}\n</pasted>"))

    client = genai.Client(api_key=api_key)
    last_err: Exception | None = None
    for model in [m.strip() for m in models if m and m.strip()]:
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    max_output_tokens=8192,
                    response_mime_type="application/json",
                    thinking_config=types.ThinkingConfig(thinking_budget=512),
                ),
            )
            return options_from_reply(_parse_json_response(response.text or ""))
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            last_err = e
            logger.warning("Options reading returned unusable JSON for model %s: %s", model, e)
        except Exception as e:  # noqa: BLE001 — any API failure: try the next model
            last_err = e
            logger.warning("Options reading failed for model %s: %s", model, e)
    raise RuntimeError(f"Couldn't read the options: {last_err}")
