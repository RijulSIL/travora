"""One ticket for several legs of a trip.

An airline or agent often issues one ticket (one PNR, one PDF) for a round trip or a multi-leg
journey. Whoever uploads it (the travel agent, the Travel Desk, or the employee for the legs they
book) picks the file once and ticks the other legs it covers. Each leg still gets its own ticket row
and its own booked trip, since claims, booking status, trip changes and reminders all work per leg.
The rows share the one stored file (files are kept under their content hash), and each row carries
that leg's share of the fare, so the fare is counted once in total:

- the fare printed for each journey when the ticket shows one per journey;
- otherwise the one total on the leg it was uploaded on, and ₹0 on the others (the uploader can
  move part of it before saving).

Tickets that share a file are "the same ticket" wherever they're shown (same_ticket_groups).
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

# At most this many legs on one ticket (the most legs a trip can have).
MAX_LEGS_PER_TICKET = 12


def _journey_date(value) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")[:10]


def journey_matches(journey: dict, segment: dict) -> bool:
    """Whether one journey read off a ticket looks like this leg: nothing contradicts it (cities,
    date) and something positively matches (the date, or both cities)."""
    from app.services.travel_request_service import _same_city

    from_ok = _same_city(journey.get("from_city"), segment.get("from_city"))
    to_ok = _same_city(journey.get("to_city"), segment.get("to_city"))
    read_day, leg_day = _journey_date(journey.get("travel_date")), _journey_date(segment.get("travel_date"))
    date_ok = None if not read_day or not leg_day else read_day == leg_day
    if False in (from_ok, to_ok, date_ok):
        return False
    return bool(date_ok) or (from_ok is True and to_ok is True)


def legs_on_ticket(read: dict, main: dict, others: list[dict]) -> dict:
    """Which legs a ticket covers, and each one's fare, from what the reader found on it.

    `main`: the leg it's being uploaded on; `others`: the other legs this uploader could put it on.
    Returns {amount: the main leg's fare ("" when unknown), also: [{seq, label, amount}] (the other
    legs it covers), fare_split: "per_leg" (fares printed per journey) / "total" (one total, on the
    main leg) / None (just the one leg), matched_main: bool}."""
    journeys = [j for j in (read.get("journeys") or []) if isinstance(j, dict)]
    used: set[int] = set()

    def take(segment: dict) -> dict | None:
        for i, journey in enumerate(journeys):
            if i not in used and journey_matches(journey, segment):
                used.add(i)
                return journey
        return None

    main_journey = take(main)
    also = []
    for segment in others:
        journey = take(segment)
        if journey is not None:
            also.append((segment, journey))
    total = str(read.get("amount") or "")
    if not also:
        return {"amount": total, "also": [], "fare_split": None, "matched_main": main_journey is not None}

    covered = ([main_journey] if main_journey is not None else []) + [j for _, j in also]
    per_leg = main_journey is not None and all(j.get("amount") for j in covered)
    if per_leg:
        amount = main_journey["amount"]
        also_out = [{"seq": s["seq"], "label": s.get("label"), "amount": j["amount"]} for s, j in also]
        split = "per_leg"
    elif total:
        amount = total
        also_out = [{"seq": s["seq"], "label": s.get("label"), "amount": "0.00"} for s, _ in also]
        split = "total"
    else:
        # No fare read at all: the legs are still ticked, each fare is typed in.
        amount = ""
        also_out = [{"seq": s["seq"], "label": s.get("label"), "amount": ""} for s, _ in also]
        split = None
    return {
        "amount": amount,
        "also": also_out,
        "fare_split": split,
        "matched_main": main_journey is not None,
    }


def parse_leg_fare(value: object, label: str) -> Decimal:
    """A leg's share of a shared ticket's fare: ₹0 or more (the whole fare may be on another leg)."""
    text = str(value if value is not None else "").replace(",", "").replace("₹", "").strip()
    try:
        amount = Decimal(text)
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount < 0:
        raise HTTPException(
            status_code=422, detail=f"Enter the fare for {label} in rupees (0 if it's all on another leg)"
        )
    if amount >= Decimal("10000000000"):
        raise HTTPException(status_code=422, detail=f"The fare for {label} is too large — check it")
    return amount.quantize(Decimal("0.01"))


def parse_also_legs(raw: str | list | None, main_seq: int) -> list[dict]:
    """The other legs a ticket covers, as the upload form sends them: a JSON list of
    {seq, ticket_amount}. Each leg once, never the main leg. Amounts are checked later
    (parse_leg_fare), when the legs' names are known."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="The other legs on this ticket couldn't be read") from exc
    if not isinstance(raw, list):
        raise HTTPException(status_code=422, detail="The other legs on this ticket couldn't be read")
    out: list[dict] = []
    seen = {int(main_seq)}
    for item in raw:
        if not isinstance(item, dict):
            raise HTTPException(status_code=422, detail="The other legs on this ticket couldn't be read")
        try:
            seq = int(item.get("seq"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="The other legs on this ticket couldn't be read") from exc
        if seq in seen:
            continue
        seen.add(seq)
        out.append({"seq": seq, "ticket_amount": item.get("ticket_amount")})
    if len(out) + 1 > MAX_LEGS_PER_TICKET:
        raise HTTPException(status_code=422, detail="That's more legs than one ticket can cover")
    return out


def same_ticket_groups(tickets) -> dict[int, list[int]]:
    """For each leg, the legs whose current ticket is the same file (itself included, in leg
    order); a leg on a ticket of its own maps to just itself. `tickets`: the current ticket of each
    leg (objects with leg_sequence and file_sha256)."""
    by_file: dict[str, list[int]] = {}
    for t in tickets:
        digest = getattr(t, "file_sha256", None)
        seq = getattr(t, "leg_sequence", None)
        if digest and seq is not None:
            by_file.setdefault(digest, []).append(int(seq))
    out: dict[int, list[int]] = {}
    for seqs in by_file.values():
        ordered = sorted(set(seqs))
        for seq in ordered:
            out[seq] = ordered
    return out
