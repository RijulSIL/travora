"""API JSON: every time the API sends is labelled as IST.

The backend keeps times as naive IST (now_ist, and the database's own clock — see
app/core/database.py), and JSON showed them without a zone: "2026-12-02T14:56:22". A browser reads
that as its own local time, so anyone whose computer isn't on IST (travelling, or a machine set to
UTC) saw every time shifted. Each such value now goes out as "2026-12-02T14:56:22+05:30", which
every browser reads as the right moment; the frontend shows it in IST (utils/formatters.js).

Dates without a time ("2026-12-02") and values that already carry a zone are left as they are. Only
whole string values that are exactly a date-time are touched, never text that contains one.

A train or bus leg's Leave after / Reach by ("2027-01-20T09:00", a leg's choice of travel) is a
time on the traveller's clock, not a moment: it goes out exactly as it was entered, so the forms
can read it back and send it again unchanged (the frontend's isJourneyTime wants no zone).
"""

from __future__ import annotations

import re
from typing import Any

from fastapi.responses import JSONResponse

IST_SUFFIX = "+05:30"
# Keys whose values are wall-clock entries, sent as they were entered (see above).
_AS_ENTERED = frozenset({"leave_after", "reach_by"})
_NAIVE_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?")


def label_ist(value: Any) -> Any:
    """`value` (decoded JSON) with each zone-less date-time string marked as IST."""
    if isinstance(value, str):
        return value + IST_SUFFIX if _NAIVE_DATETIME.fullmatch(value) else value
    if isinstance(value, list):
        return [label_ist(v) for v in value]
    if isinstance(value, dict):
        return {k: v if k in _AS_ENTERED and isinstance(v, str) else label_ist(v) for k, v in value.items()}
    return value


class ISTJSONResponse(JSONResponse):
    """The app's default response class (app/main.py)."""

    def render(self, content: Any) -> bytes:
        return super().render(label_ist(content))
