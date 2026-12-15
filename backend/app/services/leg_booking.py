"""Who books each leg of a trip (since 14/12/2026).

Every leg is booked either by the company — the flight / train agent, or the Travel Desk for a bus
(or for an agent whose email isn't set) — or by the employee themselves, who uploads its ticket
once the trip is approved (self_booked_travel_service). The traveller chooses per leg on the
request; the trip's own `booked_by` is a summary of its legs: COMPANY, SELF or MIXED.

Pure helpers: they read segments (travel_request_service._segments_for_request, which carry each
leg's `booked_by`) and change nothing in the database.
"""

from fastapi import HTTPException

BOOKED_BY_COMPANY = "COMPANY"
BOOKED_BY_SELF = "SELF"
BOOKED_BY_MIXED = "MIXED"
LEG_CHOICES = (BOOKED_BY_COMPANY, BOOKED_BY_SELF)
TRIP_CHOICES = (BOOKED_BY_COMPANY, BOOKED_BY_SELF, BOOKED_BY_MIXED)


def summary(values) -> str:
    """The trip's booked_by from its legs' choices: SELF when the employee books every leg, MIXED
    when they book some, else COMPANY (also for a trip with no legs)."""
    chosen = {str(v or BOOKED_BY_COMPANY).upper() for v in values}
    if not chosen or chosen == {BOOKED_BY_COMPANY}:
        return BOOKED_BY_COMPANY
    if chosen == {BOOKED_BY_SELF}:
        return BOOKED_BY_SELF
    return BOOKED_BY_MIXED


def leg_choice(value) -> str:
    """One leg's booked_by: COMPANY or SELF (anything else reads as COMPANY)."""
    text = str(value or "").strip().upper()
    return text if text in LEG_CHOICES else BOOKED_BY_COMPANY


def trip_default(booked_by) -> str:
    """What a leg without a choice of its own takes from its trip: the trip's booked_by when it's
    COMPANY or SELF (a MIXED trip's legs always have their own)."""
    return leg_choice(booked_by)


def clean_trip_booked_by(value) -> str:
    booked_by = (value or BOOKED_BY_COMPANY).strip().upper()
    if booked_by not in TRIP_CHOICES:
        raise HTTPException(
            status_code=422, detail="Choose who is booking the tickets: the company, you, or each leg on its own"
        )
    return booked_by


def _field(item, name: str):
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def clean_leg_booking(booked_by, leg_booking, seqs: list[int]) -> dict[int, str]:
    """{seq: COMPANY | SELF} for every leg of a new or edited trip. COMPANY or SELF applies to every
    leg; MIXED needs each leg's own choice in `leg_booking` ([{seq, booked_by}]). A MIXED choice
    that comes out all one way is simply that (the summary says COMPANY or SELF)."""
    trip = clean_trip_booked_by(booked_by)
    if trip != BOOKED_BY_MIXED:
        return {seq: trip for seq in seqs}
    sent: dict[int, str] = {}
    for item in leg_booking or []:
        try:
            seq = int(_field(item, "seq"))
        except (TypeError, ValueError):
            continue
        value = str(_field(item, "booked_by") or "").strip().upper()
        if value not in LEG_CHOICES:
            raise HTTPException(status_code=422, detail="Choose who books each leg: the company or you")
        sent[seq] = value
    out = {}
    for position, seq in enumerate(seqs, start=1):
        if seq not in sent:
            name = "the trip" if len(seqs) == 1 else f"leg {position}"
            raise HTTPException(status_code=422, detail=f"Choose who books {name}: the company or you")
        out[seq] = sent[seq]
    return out


def segment_booked_by(segment: dict) -> str:
    return leg_choice(segment.get("booked_by"))


def company_segments(segments: list[dict]) -> list[dict]:
    """The legs the company books (the agents, or the Travel Desk)."""
    return [s for s in segments if segment_booked_by(s) == BOOKED_BY_COMPANY]


def self_segments(segments: list[dict]) -> list[dict]:
    """The legs the employee books and uploads the tickets for."""
    return [s for s in segments if segment_booked_by(s) == BOOKED_BY_SELF]


def sync_booked_by(req) -> str:
    """Sets the trip's booked_by from its legs (when it has leg rows) and returns it."""
    legs = list(getattr(req, "legs", None) or [])
    if legs:
        req.booked_by = summary(_field(leg, "booked_by") for leg in legs)
    return req.booked_by or BOOKED_BY_COMPANY
