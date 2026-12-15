"""How claims and travel requests are numbered (asked for on 15/12/2026).

New ones carry the company prefix, the employee's ID (its digits only: EMP102 → 102) and that
person's own running count, three digits:

- a claim:          SIL-102-007     (given when it's first submitted; drafts have none)
- a travel request: SIL-TR-102-007  (given when it's raised)

Claims and travel requests count separately. Anything numbered before keeps its old number —
CLM-2026-0044 on the claim, TR-0011 worked out from a trip's id — so `travel_ref` / `trip_ref`
are the one way to show a trip's number. The numbers are handed out by
services/reference_numbers.py.
"""

import re

PREFIX = "SIL"

# A new-style number: SIL-102-007 (claim) or SIL-TR-102-007 (travel request).
NEW_REFERENCE = re.compile(r"\b(SIL-(?:TR-)?[0-9A-Z]+-\d{3,})\b", re.IGNORECASE)


def employee_digits(code: str | None, fallback: int | None = None) -> str:
    """The digits of an employee ID (EMP102 → 102, 1001 → 1001, 00123 → 00123). An ID with no
    digits is used as it is (upper case, letters and digits only); no ID at all falls back to the
    person's user id, so a number can always be made."""
    text = (code or "").strip()
    digits = re.sub(r"\D", "", text)
    if digits:
        return digits
    letters = re.sub(r"[^0-9A-Za-z]", "", text).upper()
    if letters:
        return letters
    return str(fallback or 0)


def claim_reference(digits: str, number: int) -> str:
    return f"{PREFIX}-{digits}-{number:03d}"


def travel_reference(digits: str, number: int) -> str:
    return f"{PREFIX}-TR-{digits}-{number:03d}"


def trip_ref(travel_request_id: int | None, reference: str | None = None) -> str:
    """A travel request's number from its id and saved number: the saved one (SIL-TR-102-007),
    else the old TR-0011 every trip raised before had."""
    if isinstance(reference, str) and reference:
        return reference
    return f"TR-{int(travel_request_id or 0):04d}"


def travel_ref(req) -> str:
    """The number of a travel request (anything with `id` and, when it has one, `reference`)."""
    return trip_ref(getattr(req, "id", None), getattr(req, "reference", None))
