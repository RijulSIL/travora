"""Travel Request + Travel Desk ticket upload (Phase 1).

Lead validation uses IST calendar dates (the business's own timezone — see app.core.timezone)
and counts Mon–Fri as working days.
Minimum lead: first travel date >= today + N working days (exclusive of today: we advance until N weekdays counted).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import and_, asc, case, distinct, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import storage as file_storage
from app.core.config import settings
from app.core.references import travel_ref
from app.core.timezone import format_date, format_time, format_weekday_date, now_ist, today_ist
from app.models.auth import Delegation, Role, User
from app.models.employee import AuditLog, Employee
from app.models.policy import CityGroup, CityGroupTier, ImpactLevel
from app.models.reimbursement import ClaimTrip
from app.models.travel_booking import TravelMode, TravelTrip, TripStatus
from app.models.travel_request import (
    ProjectNotificationRecipient,
    TravelOptionType,
    TravelRequest,
    TravelRequestLeg,
    TravelRequestMode,
    TravelRequestOption,
    TravelRequestStatus,
    TravelRequestSupportingDocument,
    TravelRequestTicket,
    TravelRequestTravelType,
    TripType,
)

# Re-use entitlement lookups from booking service
from app.services.travel_booking_service import (
    FLIGHT_ALLOWED_CLASSES,
    LEVELS_REQUIRING_AIR_UNLOCK,
    TRAIN_ALLOWED_CLASSES,
    _file_kind,
    _get_user_impact_level_code,
    _normalize_level,
)

_TICKET_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".pdf"}
_TICKET_CONTENT_TYPES = {
    "image/jpeg",
    "image/png",
    "image/heic",
    "application/pdf",
}
MAX_TICKET_BYTES = 10 * 1024 * 1024


def _today_ist() -> date:
    return today_ist()


def earliest_travel_date_without_exception(today: date, notice_days: int) -> date:
    """The first travel date a request raised today can have without a short-notice exception:
    `notice_days` calendar days from today."""
    return today + timedelta(days=max(notice_days, 0))


def _validate_ticket_file(
    filename: str, content_type: str, content: bytes, *, kind: str = "Ticket"
) -> tuple[str, str]:
    suffix = Path(filename).suffix.lower()
    if suffix not in _TICKET_EXTENSIONS or content_type not in _TICKET_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Supported {kind.lower()} formats are JPEG, PNG, HEIC and PDF",
        )
    if len(content) > MAX_TICKET_BYTES:
        raise HTTPException(status_code=413, detail=f"{kind} file exceeds 10 MB")
    if not content:
        raise HTTPException(status_code=422, detail=f"The {kind.lower()} file is empty")
    # The name and declared type are the uploader's word; the bytes must really be one of these.
    if _file_kind(content) is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"This file isn't a real JPEG, PNG, HEIC or PDF — upload the {kind.lower()} itself",
        )
    digest = hashlib.sha256(content).hexdigest()
    return digest, suffix


def parse_ticket_amount(value: object) -> Decimal:
    """The ticket's fare in rupees as the Travel Desk confirmed it. Required, and more than ₹0:
    it's what the travel spend reports add up for desk bookings."""
    text = str(value if value is not None else "").replace(",", "").replace("₹", "").strip()
    try:
        amount = Decimal(text)
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount <= 0:
        raise HTTPException(status_code=422, detail="Enter the ticket amount in rupees (more than ₹0)")
    if amount >= Decimal("10000000000"):
        raise HTTPException(status_code=422, detail="That ticket amount is too large — check it")
    return amount.quantize(Decimal("0.01"))


async def _policy_impact_level(user_id: int, db: AsyncSession) -> ImpactLevel | None:
    """The traveller's impact level in the policy version in effect today — the same row My
    limits shows (ImpactLevel rows are cloned per version, so their own impact_level_id may
    point at an older one). Their own row when no version covers today; None without one."""
    from app.services.me_service import _current_policy_and_level

    user = await db.get(User, user_id)
    employee = await db.get(Employee, user.employee_id) if user and user.employee_id else None
    own = await db.get(ImpactLevel, employee.impact_level_id) if employee and employee.impact_level_id else None
    if own is None:
        return None
    _, level = await _current_policy_and_level(own, db)
    return level or own


def travel_entitlement_from_level(level_code: str, impact: ImpactLevel | None) -> dict:
    """What a level may book, from its policy row (air_eligibility / air_class_allowed /
    train_classes_allowed); the built-in tables only fill in what the policy leaves unset.
    Train classes use the policy's codes (1A, 2A, 3A, CC, SL — not 1AC/2AC/3AC)."""
    from app.models.policy import AirEligibility
    from app.services.travel_booking_service import _canonical_train_class

    if impact is not None and impact.air_class_allowed is not None:
        top = _FLIGHT_CLASS_ORDER.index(impact.air_class_allowed.value)
        flight_classes = _FLIGHT_CLASS_ORDER[: top + 1]
    else:
        flight_classes = [c for c in _FLIGHT_CLASS_ORDER if c in FLIGHT_ALLOWED_CLASSES.get(level_code, {"ECONOMY"})]
    configured = list(impact.train_classes_allowed or []) if impact is not None else []
    train_codes = configured or sorted(TRAIN_ALLOWED_CLASSES.get(level_code, {"3AC", "CC", "SL"}))
    air = impact.air_eligibility.value if impact is not None and impact.air_eligibility else None
    if air is None:
        locked = level_code in LEVELS_REQUIRING_AIR_UNLOCK
        air = AirEligibility.CONDITIONAL.value if locked else AirEligibility.YES.value
    return {
        "impact_level": level_code,
        "air_eligibility": air,
        "flight_classes": flight_classes,
        "train_classes": sorted({_canonical_train_class(str(c)) for c in train_codes}),
    }


async def travel_entitlement(user_id: int, db: AsyncSession) -> dict:
    """The policy in effect's travel entitlement for this person (see travel_entitlement_from_level)."""
    impact = await _policy_impact_level(user_id, db)
    if impact is not None:
        level_code = _normalize_level(impact.level_code)
    else:
        level_code = await _get_user_impact_level_code(user_id, db)
    return travel_entitlement_from_level(level_code, impact)


def entitlement_note_text(entitlement: dict, mode: str | None = None) -> str:
    """'Impact level L2; Eligible flight cabins: Economy, Premium Economy; Eligible train classes:
    1A, 2A, 3A, CC.' — the Travel Requests page shows each part as a chip. `mode` FLIGHT / TRAIN
    keeps only that mode's line (what the flight or the train agent books)."""
    air = entitlement["air_eligibility"]
    if air == "NO":
        flights = "Not eligible"
    else:
        flights = ", ".join(_FLIGHT_CLASS_LABEL.get(c, c) for c in entitlement["flight_classes"])
        if air == "CONDITIONAL":
            flights += " (with approval)"
    parts = [f"Impact level {entitlement['impact_level']}"]
    if mode in (None, TravelRequestMode.FLIGHT.value):
        parts.append(f"Eligible flight cabins: {flights}")
    if mode in (None, TravelRequestMode.TRAIN.value):
        parts.append(f"Eligible train classes: {', '.join(entitlement['train_classes'])}")
    return "; ".join(parts) + "."


async def entitlement_note_for_user(user_id: int, db: AsyncSession) -> dict[str, str]:
    """Plain-language policy summary for the Travel Requests page — from the policy in effect,
    the same as My limits and the option search."""
    entitlement = await travel_entitlement(user_id, db)
    return {"impact_level": entitlement["impact_level"], "text": entitlement_note_text(entitlement)}


# --- Choosing a flight/train/bus for each leg -------------------------------------------------

_FLIGHT_CLASS_ORDER = ["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS"]
_FLIGHT_CLASS_LABEL = {"ECONOMY": "Economy", "PREMIUM_ECONOMY": "Premium Economy", "BUSINESS": "Business"}
_TRAIN_CLASS_LABEL = {
    "1A": "First AC (1A)", "2A": "AC 2 Tier (2A)", "3A": "AC 3 Tier (3A)", "3E": "AC 3 Economy (3E)",
    "EC": "Executive Chair Car (EC)", "CC": "AC Chair Car (CC)", "SL": "Sleeper (SL)", "2S": "Second Sitting (2S)",
}
# Words a search result may use for a train class, mapped to its code (checked in this order).
_TRAIN_CLASS_WORDS = [
    ("EC", ("executive",)), ("1A", ("1a", "first ac", "1ac", "ac first")), ("2A", ("2a", "2ac", "2 tier", "two tier")),
    ("3E", ("3e", "economy")), ("3A", ("3a", "3ac", "3 tier", "three tier")), ("CC", ("cc", "chair car")),
    ("SL", ("sl", "sleeper")), ("2S", ("2s", "second sitting")),
]
OPTION_SEARCH_KEEP_HOURS = 12


async def allowed_travel_classes(user_id: int, mode: str, db: AsyncSession) -> list[str]:
    """The classes this person may book for a mode, as codes (trains: 3A, CC, …; flights:
    ECONOMY, …). Empty for buses, which have no class rule. From the policy in effect, like the
    entitlement note. (Flights keep their cabins even when air travel needs an exception: the
    search still shows what they'd fly if it's approved.)"""
    if mode == TravelRequestMode.BUS.value:
        return []
    entitlement = await travel_entitlement(user_id, db)
    if mode == TravelRequestMode.TRAIN.value:
        return entitlement["train_classes"]
    return entitlement["flight_classes"]


def _class_code(mode: str, text: str) -> str | None:
    lowered = f" {text.lower()} "
    if mode == TravelRequestMode.FLIGHT.value:
        if "business" in lowered:
            return "BUSINESS"
        if "premium" in lowered:
            return "PREMIUM_ECONOMY"
        if "economy" in lowered:
            return "ECONOMY"
        return None
    for code, words in _TRAIN_CLASS_WORDS:
        if any(re.search(rf"(^|[^a-z0-9]){re.escape(w)}([^a-z0-9]|$)", lowered) for w in words):
            return code
    return None


def _class_labels(mode: str, codes: list[str]) -> list[str]:
    labels = _FLIGHT_CLASS_LABEL if mode == TravelRequestMode.FLIGHT.value else _TRAIN_CLASS_LABEL
    return [labels.get(c, c) for c in codes]


TIME_WINDOWS = {
    # code: (label, first minute of the day, last minute of the day)
    "NIGHT": ("12 AM–6 AM", 0, 6 * 60 - 1),
    "MORNING": ("6 AM–12 PM", 6 * 60, 12 * 60 - 1),
    "AFTERNOON": ("12 PM–6 PM", 12 * 60, 18 * 60 - 1),
    "EVENING": ("6 PM–12 AM", 18 * 60, 24 * 60 - 1),
}


def clean_time_windows(windows) -> list[str]:
    """Known window codes, in the day's order, each once."""
    wanted = {str(w or "").strip().upper() for w in (windows or [])}
    return [code for code in TIME_WINDOWS if code in wanted]


# Train and bus legs (since 08/12/2026, in place of the 6-hour windows): the earliest the traveller
# can leave and/or the latest they must arrive, each a date AND a time, so an overnight journey can't
# be misread. Stored as "YYYY-MM-DDTHH:MM" (IST). At least one is needed, either will do (user,
# 08/12/2026). Leave after is on the leg's date or the day after; Reach by is later than Leave after
# and within JOURNEY_MAX_DAYS of it (the longest trains take about 3 days) — or, on its own, within
# JOURNEY_MAX_DAYS of the leg's date.
JOURNEY_TIME_FORMAT = "%Y-%m-%dT%H:%M"
JOURNEY_MAX_DAYS = 4
# What the form sends for a field left without a time: its date (the form fills that in) or nothing.
_NO_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})?T?$")


def parse_journey_time(value) -> datetime | None:
    """'2026-12-23T19:00' → that datetime; None when it isn't a full date and time."""
    try:
        return datetime.strptime(str(value or "").strip()[:16], JOURNEY_TIME_FORMAT)
    except ValueError:
        return None


def journey_time_text(value) -> str:
    """'2026-12-23T19:00' → 'Wed, 23/12/2026, 7:00 pm' ('' when it isn't a full date and time)."""
    when = parse_journey_time(value)
    return f"{format_weekday_date(when)}, {format_time(when)}" if when else ""


def _as_day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _journey_value(raw, label: str, leg_name: str) -> datetime | None:
    """One of a leg's journey times: None when it wasn't filled in (no time given), else the date and time."""
    text = str(raw or "").strip()
    if _NO_TIME.match(text):
        return None
    when = parse_journey_time(text)
    if when is None:
        raise HTTPException(status_code=422, detail=f"Give {label} a date and a time for {leg_name}")
    return when


def _journey_times(pick: dict, leg_name: str, leg_day: date | None) -> dict:
    """A train or bus leg's Leave after / Reach by (one or both), checked; {leave_after, reach_by} to
    store, each "YYYY-MM-DDTHH:MM" or None."""
    leave = _journey_value(pick.get("leave_after"), "Leave after", leg_name)
    reach = _journey_value(pick.get("reach_by"), "Reach by", leg_name)
    if leave is None and reach is None:
        raise HTTPException(
            status_code=422, detail=f"Fill in Leave after or Reach by (or both) for {leg_name}"
        )
    if leave is not None and leg_day is not None and not leg_day <= leave.date() <= leg_day + timedelta(days=1):
        raise HTTPException(
            status_code=422,
            detail=f"Leave after for {leg_name} should be on {format_weekday_date(leg_day)} (its travel date) "
            "or the day after",
        )
    if leave is not None and reach is not None:
        if reach <= leave:
            raise HTTPException(
                status_code=422,
                detail=f"Reach by must be later than Leave after for {leg_name}. For an overnight journey, choose "
                "the next day's date",
            )
        if reach - leave > timedelta(days=JOURNEY_MAX_DAYS):
            raise HTTPException(
                status_code=422,
                detail=f"Reach by is more than {JOURNEY_MAX_DAYS} days after Leave after for {leg_name}. "
                "Check the dates",
            )
    elif reach is not None and leg_day is not None:
        last = leg_day + timedelta(days=JOURNEY_MAX_DAYS)
        if not leg_day <= reach.date() <= last:
            raise HTTPException(
                status_code=422,
                detail=f"Reach by for {leg_name} should be between {format_weekday_date(leg_day)} (its travel "
                f"date) and {format_weekday_date(last)}",
            )
    return {
        "leave_after": leave.strftime(JOURNEY_TIME_FORMAT) if leave else None,
        "reach_by": reach.strftime(JOURNEY_TIME_FORMAT) if reach else None,
    }


def _minutes(clock: str) -> int | None:
    """'06:10' / '6:10 AM' / '18:35' → minutes after midnight, or None if it can't be read."""
    match = re.match(r"^\s*(\d{1,2})[:.](\d{2})\s*([AaPp][Mm])?\s*$", clock or "")
    if not match:
        return None
    hours, minutes, half = int(match.group(1)), int(match.group(2)), (match.group(3) or "").upper()
    if half == "PM" and hours < 12:
        hours += 12
    if half == "AM" and hours == 12:
        hours = 0
    if hours > 23 or minutes > 59:
        return None
    return hours * 60 + minutes


_VAGUE_NAMES = {"", "bus", "buses", "train", "flight", "unknown", "n/a", "na", "various", "private bus", "other"}


def _vague_option(mode: str, option: dict) -> bool:
    """Too vague to look up or book: no train/flight number, or a bus with no real operator name."""
    if mode in (TravelRequestMode.TRAIN.value, TravelRequestMode.FLIGHT.value):
        return not (option.get("number") or "").strip()
    names = {(option.get(k) or "").strip().lower() for k in ("name", "operator")}
    return names <= _VAGUE_NAMES


def _same_service_key(option: dict) -> str:
    """Train/flight number, or (buses) operator + departure: the same service listed twice shares it."""
    number = (option.get("number") or "").replace(" ", "").upper()
    if number:
        return number
    return f"{(option.get('operator') or option.get('name') or '').strip().lower()}|{option.get('depart_time') or ''}"


def _in_window(clock: str, window: str) -> bool:
    minute = _minutes(clock)
    _, start, end = TIME_WINDOWS[window]
    return minute is not None and start <= minute <= end


_TIMETABLE_LOCKS: dict[str, asyncio.Lock] = {}
# After the train timetable or flight schedules say the month's requests are used up or the key
# isn't accepted, that mode goes straight to the Gemini search until this time, instead of asking
# again on every search.
TIMETABLE_PAUSE_MINUTES = 60
_paused_until: dict[str, object] = {TravelRequestMode.TRAIN.value: None, TravelRequestMode.FLIGHT.value: None}


class TimetableUnavailable(Exception):
    """The train timetable / flight schedules can't answer this search (failed, paused, or a city
    with no station/airport we know): search_travel_options falls back to the Gemini search."""


def _provider_paused(mode: str) -> bool:
    until = _paused_until.get(mode)
    return until is not None and now_ist() < until


def _pause_provider(mode: str) -> None:
    _paused_until[mode] = now_ist() + timedelta(minutes=TIMETABLE_PAUSE_MINUTES)


async def _saved_search(key: str, fetch, *, mode: str, from_label: str, to_label: str, travel_date: date,
                        note: str, db: AsyncSession) -> tuple[list, object]:
    """The saved results for `key` if fresh (OPTION_SEARCH_KEEP_HOURS), else `await fetch()` and save
    them. A lock per key makes searches arriving together (the form asks once per time window) wait
    for the first one's results instead of each spending a request."""
    from app.models.travel_request import TravelOptionSearch

    async with _TIMETABLE_LOCKS.setdefault(key, asyncio.Lock()):
        # End this request's read transaction first: MySQL would otherwise keep showing it the
        # database as it was before it waited, without the search another request just saved —
        # and it would spend a request searching again.
        await db.commit()
        row = (
            await db.execute(select(TravelOptionSearch).where(TravelOptionSearch.cache_key == key))
        ).scalar_one_or_none()
        if row is not None and row.created_at >= now_ist() - timedelta(hours=OPTION_SEARCH_KEEP_HOURS):
            return row.results, row.created_at
        results = await fetch()
        if row is not None:
            await db.delete(row)
            await db.flush()
        db.add(
            TravelOptionSearch(
                cache_key=key, mode=mode, from_city=from_label[:128], to_city=to_label[:128],
                travel_date=travel_date, classes=note[:128], results=results,
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()  # saved meanwhile by another server process: we have the results anyway
        return results, now_ist()


# --- Places the searches don't know: their nearest airports / railway stations ------------------
# A place with no airport in flight_schedule's list or no station in rail_timetable's (e.g.
# Paradeep) is searched from and to its nearest ones instead: up to NEARBY_LIMIT, no further than
# NEARBY_MAX_KM. Each extra one costs requests: per airport on the "from" side for flights (the "to"
# side costs nothing: departures list every destination), per station pair for trains.
NEARBY_LIMIT = 2
NEARBY_MAX_KM = {TravelRequestMode.FLIGHT.value: 250, TravelRequestMode.TRAIN.value: 150}
# Trains are searched one station pair at a time, so a train leg starts from only the nearest
# station to the start, and goes to the (up to two) nearest the destination: at most two timetable
# requests per route and date.
TRAIN_FROM_STATIONS = 1
# Airports and stations rarely change: a place's nearest ones are looked up again only after this
# long — sooner when none was found, in case that answer was wrong.
NEARBY_KEEP_DAYS = 180
NOTHING_NEARBY_KEEP_DAYS = 7


def _place_key(place: str) -> str:
    return re.sub(r"\s+", " ", (place or "").strip().lower())[:128]


async def nearby_stations(mode: str, place: str, db: AsyncSession) -> list[dict]:
    """The airports (FLIGHT) or railway stations (TRAIN) nearest `place`, nearest first (see
    NearbyStations): saved from an earlier lookup, else found by Gemini with Google Search and saved.
    A lock per place makes searches arriving together (one per time window) wait for the first one's
    answer instead of each asking Gemini. Raises TimetableUnavailable when they can't be looked up."""
    from app.models.travel_request import NearbyStations
    from app.services.travel_option_finder import find_nearby_stations_sync

    key = f"{mode}|{_place_key(place)}"
    async with _TIMETABLE_LOCKS.setdefault(f"nearby|{key}", asyncio.Lock()):
        await db.commit()  # see the answer another request may just have saved (as in _saved_search)
        row = (await db.execute(select(NearbyStations).where(NearbyStations.cache_key == key))).scalar_one_or_none()
        if row is not None:
            keep_days = NEARBY_KEEP_DAYS if row.stations else NOTHING_NEARBY_KEEP_DAYS
            if row.created_at >= now_ist() - timedelta(days=keep_days):
                return row.stations
        if not settings.gemini_api_key:
            raise TimetableUnavailable(f"no Gemini key to find what's near {place!r}")
        try:
            found = await asyncio.to_thread(
                find_nearby_stations_sync,
                mode=mode,
                place=place.strip(),
                max_km=NEARBY_MAX_KM[mode],
                limit=NEARBY_LIMIT,
                api_key=settings.gemini_api_key,
                models=[settings.gemini_invoice_model_primary, settings.gemini_invoice_model_fallback],
            )
        except Exception as e:  # noqa: BLE001 — any failure: search with Gemini instead
            raise TimetableUnavailable(f"couldn't find what's near {place!r}: {e}") from e
        if row is not None:
            await db.delete(row)
            await db.flush()
        db.add(NearbyStations(cache_key=key, mode=mode, place=place.strip()[:128], stations=found))
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()  # saved meanwhile by another server process: we have the answer anyway
        return found


async def _codes_for(
    mode: str, side: str, city: str, known: str | list | None, nearby: dict, db: AsyncSession, *, use: int | None = None
) -> list[str]:
    """The airport/station codes to search for one end of a leg: the city's own from the built-in
    list, else its nearest ones — the first `use` of them, if given (recorded in `nearby[side]` for
    the reply)."""
    if known:
        return [known] if isinstance(known, str) else list(known)
    found = (await nearby_stations(mode, city, db))[:use]
    nearby[side] = {"place": city, "stations": found, "within_km": NEARBY_MAX_KM[mode]}
    return [s["code"] for s in found]


def _same_place_error(mode: str, from_city: str, to_city: str, code: str, nearby: dict) -> HTTPException:
    what = "airport" if mode == TravelRequestMode.FLIGHT.value else "station"
    if not nearby:
        return HTTPException(status_code=422, detail=f"From and to are the same {what}")
    shared = next((s for side in nearby.values() for s in side["stations"] if s["code"] == code), {})
    name = shared.get("name") or shared.get("city") or code
    return HTTPException(
        status_code=422,
        detail=f"{from_city} and {to_city} are both nearest to the same {what}, {name} ({code})",
    )


async def _search_trains_in_timetable(
    *, from_city: str, to_city: str, travel_date: date, windows: list[str], allowed: list[str], labels: list[str],
    db: AsyncSession,
) -> dict:
    """Every train between the two cities that day, from the railway timetable (rail_timetable.py):
    one request per route and date, saved and filtered here for each time window. No fares: the
    timetable has none. A city with no station in the list is searched from its nearest station /
    to its two nearest (nearby_stations, listed in the reply's "nearby"; see TRAIN_FROM_STATIONS):
    one request per pair of stations, nearest first. Raises TimetableUnavailable when the timetable
    can't answer."""
    from app.services import rail_timetable

    nearby: dict[str, dict] = {}
    from_codes = await _codes_for(
        TravelRequestMode.TRAIN.value, "from", from_city, rail_timetable.station_code(from_city), nearby, db,
        use=TRAIN_FROM_STATIONS,
    )
    to_codes = await _codes_for(TravelRequestMode.TRAIN.value, "to", to_city, rail_timetable.station_code(to_city), nearby, db)
    result = {"classes": labels, "windows": windows, "failed_windows": [], "source": "timetable", "nearby": nearby}
    if not from_codes or not to_codes:
        # No station within reach of one of them: nothing to search.
        return {**result, "options": [], "searched_at": now_ist()}
    if from_codes[0] == to_codes[0]:
        raise _same_place_error(TravelRequestMode.TRAIN.value, from_city, to_city, from_codes[0], nearby)

    trains: list = []
    searched: list = []
    failures: list[TimetableUnavailable] = []
    pairs = [(f, t) for f in from_codes for t in to_codes if f != t]
    for from_code, to_code in pairs:

        async def fetch(from_code: str = from_code, to_code: str = to_code) -> list:
            try:
                payload = await rail_timetable.fetch_trains_between(
                    from_code, to_code, travel_date, api_key=settings.rapidapi_key, host=settings.rapidapi_irctc_host
                )
            except rail_timetable.RailSearchError as e:
                if e.pause:
                    _pause_provider(TravelRequestMode.TRAIN.value)
                raise TimetableUnavailable(str(e)) from e
            return rail_timetable.parse_trains(payload, travel_date)

        key = hashlib.sha256(f"TRAIN|timetable|{from_code}|{to_code}|{travel_date}".encode()).hexdigest()
        try:
            found, at = await _saved_search(
                key, fetch, mode=TravelRequestMode.TRAIN.value,
                from_label=from_code if "from" in nearby else from_city,
                to_label=to_code if "to" in nearby else to_city,
                travel_date=travel_date, note=f"timetable|{from_code}|{to_code}", db=db,
            )
        except TimetableUnavailable as e:
            # With nearby stations, a pair that can't be searched leaves the others.
            logger.warning("Train timetable for %s → %s unavailable: %s", from_code, to_code, e)
            failures.append(e)
            if _provider_paused(TravelRequestMode.TRAIN.value):
                break  # out of requests (or the key's refused): the other pairs would fail too
            continue
        trains += found
        searched.append(at)
    if not searched:
        raise failures[0]
    # A train found between two pairs of stations is shown once, from the nearer pair (searched first).
    seen: set[str] = set()
    unique = []
    for train in trains:
        number = (train.get("number") or "").replace(" ", "")
        if number in seen:
            continue
        seen.add(number)
        unique.append(train)
    return {
        **result,
        "options": timetable_options(unique, windows=windows, allowed=allowed),
        "searched_at": min(searched),
    }


def timetable_options(trains: list[dict], *, windows: list[str], allowed: list[str]) -> list[dict]:
    """The saved timetable trains leaving in one of `windows` with at least one in-policy class,
    in departure order, without prices. `travel_class` names the in-policy classes the train has."""
    options = []
    for train in trains:
        codes = train.get("classes") or []
        usable = [c for c in codes if c in allowed] if allowed else codes
        if allowed and not usable:
            continue  # no class they may book
        window = next((w for w in windows if _in_window(train.get("depart_time", ""), w)), None)
        if window is None:
            continue
        # (A search saved while fares were briefly estimated may still carry "fares": not shown.)
        option = {k: v for k, v in train.items() if k not in ("classes", "fares")}
        option["travel_class"] = _class_labels("TRAIN", usable)[0] if len(usable) == 1 else " / ".join(usable)
        option["fare_inr"] = None
        option["time_window"] = window
        options.append(option)
    options.sort(key=lambda o: _minutes(o.get("depart_time", "")) or 0)
    return options


async def _search_flights_in_schedule(
    *, from_city: str, to_city: str, travel_date: date, windows: list[str], labels: list[str], db: AsyncSession,
) -> dict:
    """Every flight from the origin city's airport to the destination city that day, from airline
    schedules (flight_schedule.py). Departures are fetched per half-day per airport — every
    destination at once — and saved, so other routes from that airport and date reuse them. No
    fares. A city with no airport in the list is flown from/to its nearest airports (nearby_stations,
    listed in the reply's "nearby"). Raises TimetableUnavailable when the schedules can't answer."""
    from app.services import flight_schedule

    flight = TravelRequestMode.FLIGHT.value
    nearby: dict[str, dict] = {}
    origins = await _codes_for(flight, "from", from_city, flight_schedule.origin_airport(from_city), nearby, db)
    destinations = await _codes_for(flight, "to", to_city, flight_schedule.destination_airports(to_city), nearby, db)
    result = {"classes": labels, "windows": windows, "failed_windows": [], "source": "schedule", "nearby": nearby}
    if not origins or not destinations:
        # No airport with regular flights within reach of one of them: nothing to fly.
        return {**result, "options": [], "searched_at": now_ist()}
    if origins[0] == destinations[0]:
        raise _same_place_error(flight, from_city, to_city, origins[0], nearby)
    # An airport on both sides has no flights to itself: don't spend requests on its departures.
    origins = [code for code in origins if code not in destinations] or origins

    flights: list = []
    searched: list = []
    failures: list[TimetableUnavailable] = []
    answered = 0
    for airport in origins:
        found_here: list = []
        searched_here: list = []
        try:
            for half in sorted({flight_schedule.HALF_OF_WINDOW[w] for w in windows}):

                async def fetch(airport: str = airport, half: str = half) -> list:
                    try:
                        payload = await flight_schedule.fetch_departures(
                            airport, travel_date, half, api_key=settings.rapidapi_key,
                            host=settings.rapidapi_aerodatabox_host,
                        )
                    except flight_schedule.FlightSearchError as e:
                        if e.pause:
                            _pause_provider(TravelRequestMode.FLIGHT.value)
                        raise TimetableUnavailable(str(e)) from e
                    return flight_schedule.parse_departures(payload, airport)

                key = hashlib.sha256(f"FLIGHT|schedule|{airport}|{travel_date}|{half}".encode()).hexdigest()
                found, at = await _saved_search(
                    key, fetch, mode=TravelRequestMode.FLIGHT.value, from_label=airport, to_label="(all departures)",
                    travel_date=travel_date, note=f"schedule|{airport}|{half}", db=db,
                )
                found_here += found
                searched_here.append(at)
        except TimetableUnavailable as e:
            # With two airports near the starting point, one that can't be searched leaves the other.
            logger.warning("Flight schedules for %s unavailable: %s", airport, e)
            failures.append(e)
            if _provider_paused(TravelRequestMode.FLIGHT.value):
                break  # out of requests (or the key's refused): the other airport would fail too
            continue
        flights += found_here
        searched += searched_here
        answered += 1
    if not answered:
        raise failures[0]
    return {
        **result,
        "options": schedule_options(flights, destinations=destinations, windows=windows, labels=labels),
        "searched_at": min(searched),
    }


def schedule_options(flights: list[dict], *, destinations, windows: list[str], labels: list[str]) -> list[dict]:
    """The saved departures going to one of `destinations` and leaving in one of `windows`, in
    departure order, each flight number once. `travel_class` names the classes their policy allows."""
    options = []
    seen: set[str] = set()
    for flight in sorted(flights, key=lambda f: _minutes(f.get("depart_time", "")) or 0):
        if flight.get("to_airport") not in destinations or flight.get("number") in seen:
            continue
        window = next((w for w in windows if _in_window(flight.get("depart_time", ""), w)), None)
        if window is None:
            continue
        seen.add(flight["number"])
        option = {k: v for k, v in flight.items() if k != "to_airport"}
        option["travel_class"] = " / ".join(labels)
        option["time_window"] = window
        options.append(option)
    return options


async def search_travel_options(
    *, user_id: int, mode: str, from_city: str, to_city: str, travel_date: date, time_windows, db: AsyncSession
) -> dict:
    """Real options for one leg leaving in the chosen time windows, in this person's allowed
    classes only. Each window is searched (and saved for OPTION_SEARCH_KEEP_HOURS) on its own,
    so adding a window only searches that window; results are merged in departure order."""
    import asyncio
    import hashlib as _hashlib

    from app.models.travel_request import TravelOptionSearch
    from app.services.travel_option_finder import check_option_sync, find_options_sync

    mode = str(mode or "").upper()
    if mode not in {m.value for m in TravelRequestMode}:
        raise HTTPException(status_code=422, detail="Choose flight, train or bus")
    from_city, to_city = (from_city or "").strip(), (to_city or "").strip()
    if not from_city or not to_city:
        raise HTTPException(status_code=422, detail="Enter where you're travelling from and to")
    if travel_date < today_ist():
        raise HTTPException(status_code=422, detail="The travel date is in the past")
    windows = clean_time_windows(time_windows)
    if not windows:
        raise HTTPException(status_code=422, detail="Choose when you want to leave")
    if mode == TravelRequestMode.BUS.value:
        # Buses aren't searched (no reliable source): the traveler picks a time and bus type.
        raise HTTPException(status_code=422, detail="Buses aren't searched — choose a time and bus type instead")

    allowed = await allowed_travel_classes(user_id, mode, db)
    classes_text = ",".join(allowed)
    labels = _class_labels(mode, allowed)

    # Trains from the railway timetable and flights from airline schedules when RapidAPI is set up;
    # Gemini searches the web when they can't answer (and for buses).
    if settings.rapidapi_key and mode != TravelRequestMode.BUS.value and not _provider_paused(mode):
        try:
            if mode == TravelRequestMode.TRAIN.value:
                return await _search_trains_in_timetable(
                    from_city=from_city, to_city=to_city, travel_date=travel_date, windows=windows,
                    allowed=allowed, labels=labels, db=db,
                )
            return await _search_flights_in_schedule(
                from_city=from_city, to_city=to_city, travel_date=travel_date, windows=windows, labels=labels, db=db,
            )
        except TimetableUnavailable as e:
            logger.warning("%s schedules unavailable (%s): searching with Gemini instead", mode.title(), e)

    def key_for(window: str) -> str:
        # "checked": results saved before every option was looked up again aren't reused.
        raw = f"{mode}|{from_city.lower()}|{to_city.lower()}|{travel_date}|{classes_text}|{window}|checked"
        return _hashlib.sha256(raw.encode()).hexdigest()

    keys = {w: key_for(w) for w in windows}
    rows = (
        await db.execute(select(TravelOptionSearch).where(TravelOptionSearch.cache_key.in_(list(keys.values()))))
    ).scalars().all()
    saved = {row.cache_key: row for row in rows}
    fresh_after = now_ist() - timedelta(hours=OPTION_SEARCH_KEEP_HOURS)
    results: dict[str, list] = {}
    searched_at = []
    for window, key in keys.items():
        row = saved.get(key)
        if row is not None and row.created_at >= fresh_after:
            results[window] = row.results
            searched_at.append(row.created_at)

    missing = [w for w in windows if w not in results]
    failed: list[str] = []
    if missing:
        if not settings.gemini_api_key:
            raise HTTPException(status_code=503, detail="Searching isn't set up yet — describe what you want instead")

        models = [settings.gemini_invoice_model_primary, settings.gemini_invoice_model_fallback]

        async def find(window: str) -> list[dict]:
            label, start, end = TIME_WINDOWS[window]
            found = await asyncio.to_thread(
                find_options_sync,
                mode=mode,
                from_city=from_city,
                to_city=to_city,
                day=travel_date,
                classes=labels,
                window=(label, f"{start // 60:02d}:{start % 60:02d}", f"{end // 60:02d}:{end % 60:02d}"),
                api_key=settings.gemini_api_key,
                models=models,
            )
            candidates = []
            seen: set[str] = set()
            for option in found:
                if _vague_option(mode, option) or _same_service_key(option) in seen:
                    continue
                seen.add(_same_service_key(option))
                if allowed:
                    code = _class_code(mode, option["travel_class"])
                    if code not in allowed:
                        continue  # out of policy: hidden
                    option["travel_class"] = _class_labels(mode, [code])[0]
                candidates.append(option)
            # Look every candidate up again; keep only what the timetable confirms, with its times.
            checks = await asyncio.gather(
                *(
                    asyncio.to_thread(
                        check_option_sync, mode=mode, option=option, from_city=from_city, to_city=to_city,
                        day=travel_date, api_key=settings.gemini_api_key, models=models,
                    )
                    for option in candidates
                ),
                return_exceptions=True,
            )
            options = []
            for option, checked in zip(candidates, checks, strict=True):
                if isinstance(checked, Exception) or checked is None:
                    continue  # doesn't run this route that day, or couldn't be confirmed
                option.update({k: v for k, v in checked.items() if v})
                if not _in_window(option["depart_time"], window):
                    continue  # really leaves outside the chosen time
                option["time_window"] = window
                options.append(option)
            return options

        outcomes = await asyncio.gather(*(find(w) for w in missing), return_exceptions=True)
        for window, options in zip(missing, outcomes, strict=True):
            if isinstance(options, Exception):
                failed.append(window)
                continue
            results[window] = options
            old = saved.get(keys[window])
            if old is not None:
                await db.delete(old)
                await db.flush()
            db.add(
                TravelOptionSearch(
                    cache_key=keys[window], mode=mode, from_city=from_city[:128], to_city=to_city[:128],
                    travel_date=travel_date, classes=f"{classes_text}|{window}"[:128], results=options,
                )
            )
        await db.commit()
        searched_at.append(now_ist())
        if len(failed) == len(windows):
            raise HTTPException(status_code=502, detail="Couldn't search right now — describe what you want instead")

    merged = [option for window in windows for option in results.get(window, [])]
    merged.sort(key=lambda o: _minutes(o.get("depart_time", "")) or 0)
    # Two windows' searches can both return the same service: keep the first.
    seen_keys: set[str] = set()
    unique = []
    for option in merged:
        if _same_service_key(option) in seen_keys:
            continue
        seen_keys.add(_same_service_key(option))
        unique.append(option)
    merged = unique
    if mode == TravelRequestMode.TRAIN.value:
        # Trains are shown without prices (Gemini's fare guesses aren't reliable enough).
        merged = [{**option, "fare_inr": None} for option in merged]
    return {
        "options": merged,
        "classes": labels,
        "windows": windows,
        "failed_windows": failed,
        "searched_at": min(searched_at) if searched_at else now_ist(),
    }


def _expected_leg_count(trip_type: str, return_date: date | None, legs: list | None) -> int:
    if trip_type == TripType.MULTI_CITY.value and legs:
        return len(legs)
    if trip_type == TripType.ROUND_TRIP.value and return_date:
        return 2
    return 1


def leg_rows_for_shape(
    *, trip_type: str, mode: str, from_city, to_city, travel_date, return_date, legs: list | None
) -> list[dict]:
    """A trip shape from the form as leg rows, numbered 1..N: one-way → 1 leg, round trip → onward
    + return (when there's a return date), multi-city → one per leg given. Each: seq, travel_mode,
    from_city, to_city, travel_date, preferred_time."""

    def value(leg, key):
        return leg.get(key) if isinstance(leg, dict) else getattr(leg, key, None)

    def clean(text) -> str:
        return " ".join(str(text or "").split())

    mode_text = str(getattr(mode, "value", mode) or "").upper()
    if trip_type == TripType.MULTI_CITY.value:
        return [
            {
                "seq": i,
                "travel_mode": str(getattr(value(leg, "travel_mode"), "value", value(leg, "travel_mode")) or mode_text)
                .upper(),
                "from_city": clean(value(leg, "from_city")),
                "to_city": clean(value(leg, "to_city")),
                "travel_date": value(leg, "travel_date"),
                "preferred_time": value(leg, "preferred_time"),
            }
            for i, leg in enumerate(legs or [], start=1)
        ]
    rows = [
        {
            "seq": 1,
            "travel_mode": mode_text,
            "from_city": clean(from_city),
            "to_city": clean(to_city),
            "travel_date": travel_date,
            "preferred_time": None,
        }
    ]
    if trip_type == TripType.ROUND_TRIP.value and return_date:
        rows.append(
            {
                "seq": 2,
                "travel_mode": mode_text,
                "from_city": clean(to_city),
                "to_city": clean(from_city),
                "travel_date": return_date,
                "preferred_time": None,
            }
        )
    return rows


# Bus types a traveler can ask for on a bus leg (buses aren't searched: the desk books them).
BUS_TYPES = ("AC_SLEEPER", "AC_SEATER", "NON_AC_SLEEPER", "NON_AC_SEATER", "VOLVO")


def clean_bus_types(types) -> list[str]:
    """Known bus type codes, in BUS_TYPES order, each once."""
    wanted = {str(t or "").strip().upper() for t in (types or [])}
    return [code for code in BUS_TYPES if code in wanted]


# A traveller can pick up to this many flights for a flight leg, best first (since 01/12/2026).
MAX_FLIGHT_CHOICES = 3


def pick_options(pick: dict | None) -> list[dict]:
    """A flight leg's picked flights, best first: `options` (up to MAX_FLIGHT_CHOICES), or the
    single `option` of a request from before ranked choices."""
    if not isinstance(pick, dict):
        return []
    options = [o for o in (pick.get("options") or []) if isinstance(o, dict)]
    if not options and isinstance(pick.get("option"), dict):
        options = [pick["option"]]
    return options


def _leg_mode(seq: int, *, trip_type: str, mode: str | None, legs: list | None) -> str:
    """The travel mode of ticketable leg `seq` (multi-city legs carry their own)."""
    mode_text = str(getattr(mode, "value", mode) or "").upper()
    if trip_type == TripType.MULTI_CITY.value and legs and 1 <= seq <= len(legs):
        leg = legs[seq - 1]
        own = leg.get("travel_mode") if isinstance(leg, dict) else getattr(leg, "travel_mode", None)
        return str(getattr(own, "value", own) or mode_text).upper()
    return mode_text


def _leg_days(trip_type: str, travel_date, return_date, legs: list | None, count: int) -> dict[int, date | None]:
    """Each ticketable leg's travel date, by seq (None when it isn't known)."""
    if trip_type == TripType.MULTI_CITY.value and legs:
        days = {}
        for i, leg in enumerate(legs[:count]):
            value = leg.get("travel_date") if isinstance(leg, dict) else getattr(leg, "travel_date", None)
            days[i + 1] = _as_day(value)
        return days
    return {1: _as_day(travel_date), 2: _as_day(return_date)}


def validate_leg_picks(
    picks: list | None,
    *,
    trip_type: str,
    return_date: date | None,
    legs: list | None,
    mode: str | None = None,
    travel_date: date | None = None,
    only_seqs: set[int] | None = None,
) -> list[dict]:
    """One choice per ticketable leg is required: for a flight leg a picked option, or a short note
    saying what they'd like instead; for a train leg (not searched since 2026-11-23) when they can
    leave and/or when they must arrive — at least one — each a date and time (since 2026-12-08;
    before, 6-hour windows);
    for a bus leg (never searched) the same, and what kind of bus. Returns the cleaned list to store.

    Legs are numbered 1..N in the order given (a new trip's). `only_seqs`: just those legs need (and
    keep) a choice — the ones the company books; a leg the employee books themselves has none."""
    from app.services.travel_option_finder import _clean

    count = _expected_leg_count(trip_type, return_date, legs)
    leg_days = _leg_days(trip_type, travel_date, return_date, legs, count)
    by_seq: dict[int, dict] = {}
    for raw in picks or []:
        pick = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw or {})
        try:
            seq = int(pick.get("seq"))
        except (TypeError, ValueError):
            continue
        if 1 <= seq <= count:
            by_seq[seq] = pick
    cleaned = []
    for seq in range(1, count + 1):
        if only_seqs is not None and seq not in only_seqs:
            continue
        pick = by_seq.get(seq)
        leg_name = "the trip" if count == 1 else f"leg {seq}"
        if pick is None:
            raise HTTPException(status_code=422, detail=f"Choose a flight, train or bus for {leg_name}")
        windows = clean_time_windows(pick.get("time_windows"))
        leg_mode = _leg_mode(seq, trip_type=trip_type, mode=mode, legs=legs)
        if leg_mode == TravelRequestMode.TRAIN.value:
            # Trains aren't searched: the traveller says when they can leave and when they must
            # arrive, and whoever books finds a train in between, in a class their level allows.
            times = _journey_times(pick, leg_name, leg_days.get(seq))
            cleaned.append({"seq": seq, "choice": "times", "option": None, "note": None, "time_windows": [], **times})
        elif leg_mode == TravelRequestMode.BUS.value:
            times = _journey_times(pick, leg_name, leg_days.get(seq))
            bus_types = clean_bus_types(pick.get("bus_types"))
            if not bus_types:
                raise HTTPException(status_code=422, detail=f"Choose a bus type for {leg_name}")
            cleaned.append(
                {"seq": seq, "choice": "bus", "option": None, "note": None, "time_windows": [], **times,
                 "bus_types": bus_types}
            )
        elif pick.get("choice") == "own":
            note = str(pick.get("note") or "").strip()
            if len(note) < 5:
                raise HTTPException(status_code=422, detail=f"Say what you'd like for {leg_name}")
            cleaned.append({"seq": seq, "choice": "own", "option": None, "note": note[:500], "time_windows": windows})
        elif pick.get("choice") == "option" and pick_options(pick):
            # Up to MAX_FLIGHT_CHOICES flights, best first; the same flight picked twice counts once.
            raw_options = pick_options(pick)
            if len(raw_options) > MAX_FLIGHT_CHOICES:
                raise HTTPException(
                    status_code=422, detail=f"Pick up to {MAX_FLIGHT_CHOICES} flights for {leg_name}"
                )
            options, seen = [], set()
            for raw_option in raw_options:
                option = _clean(raw_option)
                if not option["name"] and not option["number"]:
                    raise HTTPException(status_code=422, detail=f"Choose a flight, train or bus for {leg_name}")
                key = (option["number"] or option["name"], option.get("depart_time"))
                if key in seen:
                    continue
                seen.add(key)
                options.append(option)
            searched_at = str(pick.get("searched_at") or "")[:32] or None
            cleaned.append(
                {
                    "seq": seq,
                    "choice": "option",
                    # The 1st choice, for anything that reads a single pick.
                    "option": options[0],
                    "options": options,
                    "note": None,
                    "searched_at": searched_at,
                    "time_windows": windows,
                }
            )
        else:
            raise HTTPException(status_code=422, detail=f"Choose a flight, train or bus for {leg_name}")
    return cleaned


async def list_travel_options(db: AsyncSession, *, include_inactive: bool = False) -> list[TravelRequestOption]:
    stmt = select(TravelRequestOption).order_by(
        TravelRequestOption.option_type.asc(), func.lower(TravelRequestOption.label).asc(), TravelRequestOption.id.asc()
    )
    if not include_inactive:
        stmt = stmt.where(TravelRequestOption.is_active.is_(True))
    return list((await db.execute(stmt)).scalars().all())


# Audit actions that can carry a rename of an option's value (old/new row snapshots).
_OPTION_RENAME_ACTIONS = ("travel_option_renamed", "travel_option_updated")


async def find_travel_option(
    option_type: TravelOptionType, value: str | None, db: AsyncSession
) -> TravelRequestOption | None:
    """The option a stored value means, active or not: the option with that value now, or else
    the option that was renamed away from it. Renaming an option doesn't rewrite the requests and
    claims that already carry the old text (they keep what they were raised with), so an old value
    is traced through the renames in the audit log — the newest rename from it wins."""
    stored = (value or "").strip()
    if not stored:
        return None
    row = await db.scalar(
        select(TravelRequestOption).where(
            TravelRequestOption.option_type == option_type.value, TravelRequestOption.value == stored
        )
    )
    if row is not None:
        return row
    renames = (
        await db.execute(
            select(AuditLog.entity_id, AuditLog.old_value, AuditLog.new_value)
            .where(AuditLog.entity_type == "travel_option", AuditLog.action.in_(_OPTION_RENAME_ACTIONS))
            .order_by(AuditLog.id.desc())
        )
    ).all()
    for entity_id, old, new in renames:
        old, new = old or {}, new or {}
        if (
            old.get("option_type") == option_type.value
            and old.get("value") == stored
            and new.get("value") != stored
            and str(entity_id).isdigit()
        ):
            option = await db.get(TravelRequestOption, int(entity_id))
            if option is not None and option.option_type == option_type.value:
                return option
    return None


async def _require_active_option(option_type: TravelOptionType, value: str, field_label: str, db: AsyncSession) -> str:
    """Returns the option's current `value`; 422 when it isn't an active admin-configured option.
    A value an option was renamed from (an old request's) gives the option's new value."""
    stored = value.strip()
    row = await find_travel_option(option_type, stored, db)
    if row is None or not row.is_active:
        raise HTTPException(status_code=422, detail=f"{field_label} '{stored}' is not an available option")
    return row.value


async def _validate_request_details(
    *,
    travel_type: TravelRequestTravelType | str | None,
    project_code: str | None,
    purpose: str | None,
    db: AsyncSession,
) -> dict:
    """Validates the project / purpose part of a request against the admin-managed options and
    returns the normalized column values to persist."""
    type_val = (
        travel_type.value if isinstance(travel_type, TravelRequestTravelType) else str(travel_type or "").upper()
    ) or TravelRequestTravelType.NON_PROJECT.value
    if type_val not in {t.value for t in TravelRequestTravelType}:
        raise HTTPException(status_code=422, detail="Invalid travel_type")

    resolved_project: str | None = None
    if type_val == TravelRequestTravelType.PROJECT.value:
        if not project_code or not project_code.strip():
            raise HTTPException(status_code=422, detail="Project code is required for project travel")
        resolved_project = await _require_active_option(TravelOptionType.PROJECT_CODE, project_code, "Project code", db)

    if not purpose or not purpose.strip():
        raise HTTPException(status_code=422, detail="Trip purpose is required")
    # "Relocation" belongs to the Travel Claim form (it starts the relocation reimbursement flow),
    # not to travel requests.
    if (purpose or "").strip().lower() == "relocation":
        raise HTTPException(
            status_code=422,
            detail="Relocation isn't a travel request purpose — claim relocation expenses from New Claim → Travel Claim",
        )
    resolved_purpose = await _require_active_option(TravelOptionType.TRIP_PURPOSE, purpose, "Trip purpose", db)

    return {
        "travel_type": type_val,
        "project_code": resolved_project,
        "purpose": resolved_purpose,
    }


def _trip_route_and_dates(request: TravelRequest) -> tuple[str, str, date | None, date | None]:
    """(from_city, to_city, start_date, end_date) across ONE_WAY/ROUND_TRIP (plain columns) and
    MULTI_CITY (per-leg) shapes — the single range a stakeholder notification can show."""
    legs = list(request.legs or [])
    if legs:
        leg_dates = [leg.travel_date for leg in legs if leg.travel_date]
        return (
            legs[0].from_city,
            legs[-1].to_city,
            min(leg_dates) if leg_dates else None,
            max(leg_dates) if leg_dates else None,
        )
    return (
        request.from_city or "",
        request.to_city or "",
        request.travel_date,
        request.return_date or request.travel_date,
    )


def _render_template_text(text: str, context: dict[str, str]) -> str:
    for key, value in context.items():
        text = text.replace("{{" + key + "}}", value)
    return text


logger = logging.getLogger(__name__)


async def _notify_stakeholders_once_booked(request: TravelRequest, db: AsyncSession) -> None:
    """Site visit email, sent once the request has just become fully BOOKED (every leg
    ticketed) — so stakeholders only hear about trips that are definitely
    happening. Called after the booking is committed; a failure here never undoes the booking."""
    try:
        # Reload with legs eagerly: the email's route/dates come from them, and a lazy load here
        # would fail under async (silently, since this is wrapped) after the caller's refresh.
        fresh = (
            await db.execute(
                select(TravelRequest).options(selectinload(TravelRequest.legs)).where(TravelRequest.id == request.id)
            )
        ).scalar_one()
        await notify_project_stakeholders_if_applicable(fresh, db)
    except Exception as e:  # noqa: BLE001 — notification failures must never surface as booking errors
        logger.exception("Failed to notify project stakeholders for travel request %s: %s", request.id, e)


async def notify_project_stakeholders_if_applicable(request: TravelRequest, db: AsyncSession) -> None:
    """Fires once a PROJECT-type request is fully booked by the Travel Desk (see
    _notify_stakeholders_once_booked) with a trip purpose that's been marked
    notify_project_stakeholders (admin-configured per TRIP_PURPOSE option — on by default for the
    seeded "Project Site Visit" purpose). Emails every address configured for this request's
    project_code (ProjectNotificationRecipient, admin-managed in Admin -> Travel Options) — plain
    emails, no account required on either end. Content comes from the "project_site_visit"
    NotificationTemplate row (Admin -> Notification Templates), with a hardcoded fallback if that
    row is ever missing. Caller wraps this in try/except — a notification failure must never
    block the booking itself."""
    if request.travel_type != TravelRequestTravelType.PROJECT.value or not request.project_code:
        return

    # The request keeps the purpose / project code it was raised with; if either has been renamed
    # since, the option (and the recipients, which move with a renamed code) are under the new name.
    option = await find_travel_option(TravelOptionType.TRIP_PURPOSE, request.purpose, db)
    if option is None or not option.notify_project_stakeholders:
        return
    project = await find_travel_option(TravelOptionType.PROJECT_CODE, request.project_code, db)
    project_code = project.value if project is not None else request.project_code

    recipients = (
        await db.execute(
            select(ProjectNotificationRecipient).where(
                ProjectNotificationRecipient.project_code == project_code
            )
        )
    ).scalars().all()
    if not recipients:
        return

    from app.models.claim_workflow import NotificationTemplate
    from app.services.notification_service import send_group_email_in_background

    employee = await db.get(User, request.employee_user_id)
    employee_name = (employee.full_name if employee else None) or (employee.email if employee else "An employee")

    from_city, to_city, start_date, end_date = _trip_route_and_dates(request)
    context = {
        "employee_name": employee_name,
        "project_code": request.project_code,
        "from_city": from_city or "—",
        "to_city": to_city or "—",
        "start_date": format_date(start_date, "—"),
        "end_date": format_date(end_date, "—"),
        "purpose": option.label or option.value,
    }

    template = await db.scalar(
        select(NotificationTemplate).where(NotificationTemplate.template_key == "project_site_visit")
    )
    subject_tpl = template.subject if template else "Upcoming site visit — {{project_code}}"
    body_tpl = (
        template.body_text
        if template
        else (
            "{{employee_name}} is visiting {{to_city}} for project {{project_code}} "
            "from {{start_date}} to {{end_date}}."
        )
    )
    subject = _render_template_text(subject_tpl, context)
    body = _render_template_text(body_tpl, context)

    # One email with everyone set up for the project in To.
    addresses = [recipient.email for recipient in recipients]
    try:
        send_group_email_in_background(addresses, f"[Travora] {subject}", body)
    except Exception as e:
        print(f"Failed to notify project stakeholders {', '.join(addresses)}: {e}")


async def expense_limits_for_city(
    user_id: int, city: str, travel_date: date | None, db: AsyncSession
) -> dict:
    """The travel policy's expense caps for `city` at the requester's impact level — the same
    city-group + policy-version resolution claims use, so what a traveler sees here is what the
    claim check will later enforce. `has_limits` is False when no policy version covers the date
    or no limit row is configured for this level / city-group."""
    from app.services.policy_engine import get_active_policy_version, get_expense_limits, resolve_city_group

    on_date = travel_date or _today_ist()
    group_code = await resolve_city_group(city_name=city, travel_date=on_date, db=db)
    tier = (await db.execute(select(CityGroupTier).where(CityGroupTier.code == group_code))).scalar_one_or_none()
    level_code = await _get_user_impact_level_code(user_id, db)

    out: dict = {
        "city": city.strip(),
        "city_group": group_code,
        "city_group_name": tier.display_name if tier else None,
        "impact_level": level_code,
        "has_limits": False,
    }
    try:
        policy = await get_active_policy_version(on_date, db)
    except HTTPException:
        return out

    # ImpactLevel rows are cloned per policy version (new ids), so the employee's own
    # impact_level_id may point at an older version's row — match on level_code within the
    # version that governs this date instead.
    level = (
        await db.execute(
            select(ImpactLevel).where(
                ImpactLevel.policy_version_id == policy.id,
                func.upper(ImpactLevel.level_code) == level_code.upper(),
            )
        )
    ).scalars().first()
    if level is None:
        return out
    limit_row = await get_expense_limits(policy.id, level.id, group_code, db)
    if limit_row is None:
        return out

    for field in ("hotel", "food", "incidental", "day_visit"):
        out[f"{field}_cap"] = getattr(limit_row, f"{field}_cap")
        out[f"{field}_is_hard_block"] = getattr(limit_row, f"{field}_is_hard_block")
    out["has_limits"] = True
    return out


async def city_suggestions(prefix: str, limit: int, db: AsyncSession) -> list[str]:
    q = prefix.strip().lower()
    if len(q) < 1:
        return []
    stmt = (
        select(distinct(CityGroup.city_name))
        .where(func.lower(CityGroup.city_name).like(f"%{q}%"))
        .order_by(CityGroup.city_name.asc())
        .limit(limit)
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [str(r) for r in rows]


def _same_city_name(a: str | None, b: str | None) -> bool:
    return bool(a and b) and " ".join(a.split()).lower() == " ".join(b.split()).lower()


def validate_trip_shape(
    *,
    trip_type: str | None,
    from_city: str | None,
    to_city: str | None,
    travel_date: date | None,
    return_date: date | None,
    legs: list | None,
    today: date,
) -> str:
    """The route and dates make a real trip: a known trip type; for one-way / round trip a from
    and to city that differ and a travel date (and, for a round trip, a return date not before
    it); for multi-city at least 2 legs in date order. No date may be in the past — a short-notice
    exception only covers future dates inside the notice window. Returns the trip type code."""
    trip = str(getattr(trip_type, "value", trip_type) or "").strip().upper()
    if trip not in {t.value for t in TripType}:
        raise HTTPException(status_code=422, detail="Choose one way, round trip or multi-city")

    if trip == TripType.MULTI_CITY.value:
        if not legs or len(legs) < 2:
            raise HTTPException(status_code=422, detail="Add at least 2 legs for a multi-city trip")
        previous: date | None = None
        for i, leg in enumerate(legs, start=1):
            if not (leg.from_city or "").strip() or not (leg.to_city or "").strip():
                raise HTTPException(status_code=422, detail=f"Enter where leg {i} goes from and to")
            if _same_city_name(leg.from_city, leg.to_city):
                raise HTTPException(status_code=422, detail=f"Leg {i} starts and ends in the same city")
            if leg.travel_date < today:
                raise HTTPException(status_code=422, detail=f"The date of leg {i} is in the past")
            if previous is not None and leg.travel_date < previous:
                raise HTTPException(
                    status_code=422, detail=f"Leg {i} is before leg {i - 1} — put the legs in date order"
                )
            previous = leg.travel_date
        return trip

    if not (from_city or "").strip() or not (to_city or "").strip():
        raise HTTPException(status_code=422, detail="Enter where you're travelling from and to")
    if _same_city_name(from_city, to_city):
        raise HTTPException(status_code=422, detail="From and to are the same city")
    if travel_date is None:
        raise HTTPException(status_code=422, detail="Choose a travel date")
    if travel_date < today:
        raise HTTPException(status_code=422, detail="The travel date is in the past")
    if trip == TripType.ROUND_TRIP.value:
        if return_date is None:
            raise HTTPException(status_code=422, detail="Choose a return date for a round trip")
        if return_date < travel_date:
            raise HTTPException(status_code=422, detail="The return date is before the departure date")
    return trip


async def _validate_common_travel_request_fields(
    *, user_id: int, travel_mode: TravelRequestMode | str, travel_date: date | None, legs: list | None, db: AsyncSession
) -> tuple[object, str]:
    """Shared, non-exception-related validation. Returns (user, normalized mode_val)."""
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not user.employee_id:
        raise HTTPException(status_code=422, detail="Travel requests require your profile to link to an employee id")

    mode_val = travel_mode.value if isinstance(travel_mode, TravelRequestMode) else str(travel_mode).upper()
    if mode_val not in {m.value for m in TravelRequestMode}:
        raise HTTPException(status_code=422, detail="Invalid travel_mode")

    return user, mode_val


async def _determine_blocking_exceptions(
    *, user_id: int, mode_val: str, impact_level: str, travel_date: date | None, legs: list | None, db: AsyncSession
) -> list[tuple[str, str]]:
    """Returns every (exception_type, message) this request needs a policy exception for.

    A single request can trip more than one check at once (e.g. a short-notice flight for
    someone whose level also has air travel locked) — all of them are collected and later
    rolled into one combined ExceptionRequest, not just the first match.

    Checks the primary trip fields plus every MULTI_CITY leg individually — a flight (or train)
    buried in leg 2 or 3 of a mixed-mode trip must trigger the same checks as a single-leg request.

    None for the CEO: they have no limits, so nothing on their trips needs an exception.
    """
    from app.services.workflow_service import is_ceo_user

    if await is_ceo_user(user_id, db):
        return []
    flight_dates: list[date] = []
    train_dates: list[date] = []
    # Any mode with no dedicated advance-booking rule of its own (currently just BUS) still
    # needs *some* minimum-notice floor — see the TRAVEL_REQUEST_LEAD_TIME_OVERRIDE block below.
    other_dates: list[date] = []
    if mode_val == "FLIGHT" and travel_date:
        flight_dates.append(travel_date)
    elif mode_val == "TRAIN" and travel_date:
        train_dates.append(travel_date)
    elif travel_date:
        other_dates.append(travel_date)
    for leg in legs or []:
        leg_mode = leg.travel_mode.upper() if leg.travel_mode else mode_val
        if leg_mode == "FLIGHT" and leg.travel_date:
            flight_dates.append(leg.travel_date)
        elif leg_mode == "TRAIN" and leg.travel_date:
            train_dates.append(leg.travel_date)
        elif leg.travel_date:
            other_dates.append(leg.travel_date)

    if not flight_dates and not train_dates and not other_dates:
        return []

    from app.services.workflow_service import get_workflow_config, is_exception_enabled, travel_notice_days

    cfg = await get_workflow_config(db)
    today = _today_ist()
    blocking: list[tuple[str, str]] = []
    # Every check here is scoped to THIS request: an exception approved for an earlier trip
    # never exempts a new one (each short-notice / air-locked request needs its own approval).

    if flight_dates and is_exception_enabled(cfg, "FLIGHT_ADVANCE_BOOKING_OVERRIDE"):
        earliest_flight_date = min(flight_dates)
        min_days = travel_notice_days(cfg, "FLIGHT_ADVANCE_BOOKING_OVERRIDE")
        days_in_advance = (earliest_flight_date - today).days
        if days_in_advance < min_days:
            blocking.append((
                "FLIGHT_ADVANCE_BOOKING_OVERRIDE",
                f"Flights need at least {min_days} days' notice.",
            ))

    if train_dates and is_exception_enabled(cfg, "TRAIN_ADVANCE_BOOKING_OVERRIDE"):
        # Separate from TRAIN_TATKAL (self-declared/invoice-detected, claims side) — this is
        # purely date-driven, same as the flight check above: fewer than N calendar days away.
        earliest_train_date = min(train_dates)
        min_train_days = travel_notice_days(cfg, "TRAIN_ADVANCE_BOOKING_OVERRIDE")
        if (earliest_train_date - today).days < min_train_days:
            blocking.append((
                "TRAIN_ADVANCE_BOOKING_OVERRIDE",
                f"Trains need at least {min_train_days} days' notice.",
            ))

    if other_dates and is_exception_enabled(cfg, "TRAVEL_REQUEST_LEAD_TIME_OVERRIDE"):
        # Any mode without its own check (flight and train are covered above): fewer than N
        # calendar days away, the same rule.
        min_lead_days = travel_notice_days(cfg, "TRAVEL_REQUEST_LEAD_TIME_OVERRIDE")
        earliest_allowed = earliest_travel_date_without_exception(today, min_lead_days)
        if min(other_dates) < earliest_allowed:
            blocking.append((
                "TRAVEL_REQUEST_LEAD_TIME_OVERRIDE",
                f"Trips need at least {min_lead_days} days' notice. "
                f"The earliest travel date without an exception is {format_date(earliest_allowed)}.",
            ))

    if flight_dates and impact_level in LEVELS_REQUIRING_AIR_UNLOCK and is_exception_enabled(cfg, "AIR_TRAVEL_UNLOCK"):
        # Scoped to this specific request, not a standing unlock for the employee: a prior
        # AIR_TRAVEL_UNLOCK approval covered only the trip it was raised for, so every new
        # flight booking needs its own fresh exception approval. Gated on flight_dates since a
        # pure train trip never needs air-travel unlock regardless of impact level.
        blocking.append((
            "AIR_TRAVEL_UNLOCK",
            # Who approves is the exception route set in the Approval Matrix — never named here,
            # so this can't disagree with the real route.
            "Your level doesn't include air travel, so this flight needs an approved exception.",
        ))

    return blocking


async def _traveller_details(user_id: int, traveller_id: dict | None, db: AsyncSession) -> tuple[dict, bool]:
    """The new request's traveller columns, cleaned (travel_id_proof_service): the ID (required),
    the meal preference for this trip (required — the profile's when the form doesn't send one) and
    the optional passport number + expiry. Also whether to save this ID as their profile's."""
    from app.services.travel_id_proof_service import clean_meal_preference, clean_passport, clean_traveller_id

    t = traveller_id or {}
    ident = await clean_traveller_id(
        user_id, t.get("id_name"), t.get("id_type"), t.get("id_proof_ref"), t.get("id_proof_filename")
    )
    meal = t.get("meal_preference")
    if not meal:
        user = await db.get(User, user_id)
        meal = user.meal_preference if user else None
    columns = {
        **ident,
        "meal_preference": clean_meal_preference(meal),
        **clean_passport(t.get("passport_number"), t.get("passport_expiry")),
    }
    return columns, bool(t.get("save_id_to_profile"))


async def _save_id_to_profile(user_id: int, ident: dict, db: AsyncSession) -> None:
    """"Save this as my ID for next time" on the form: the request's ID becomes the profile's."""
    from app.services.travel_id_proof_service import save_traveller_id_to_profile

    user = await db.get(User, user_id)
    if user is not None:
        save_traveller_id_to_profile(user, ident)


async def create_travel_request(
    *,
    user_id: int,
    trip_type: str,
    travel_mode: TravelRequestMode | str,
    from_city: str | None,
    to_city: str | None,
    travel_date: date | None,
    return_date: date | None,
    travel_type: TravelRequestTravelType | str | None,
    project_code: str | None,
    purpose: str | None,
    notes: str | None,
    legs: list | None,
    leg_picks: list | None = None,
    traveller_id: dict | None = None,
    booked_by: str | None = None,
    leg_booking: list | None = None,
    db: AsyncSession,
) -> TravelRequest:
    """`traveller_id`: {id_name, id_type, id_proof_ref, id_proof_filename} — all required — plus
    meal_preference, the optional passport_number / passport_expiry, and save_id_to_profile.
    Who books the tickets (`booked_by`): COMPANY or SELF for every leg, or MIXED with each leg's own
    choice in `leg_booking` ([{seq, booked_by}]). The employee books a SELF leg themselves and
    uploads its ticket once the trip is approved (self_booked_travel_service)."""
    user, mode_val = await _validate_common_travel_request_fields(
        user_id=user_id, travel_mode=travel_mode, travel_date=travel_date, legs=legs, db=db
    )
    trip_type = validate_trip_shape(
        trip_type=trip_type, from_city=from_city, to_city=to_city, travel_date=travel_date,
        return_date=return_date, legs=legs, today=_today_ist(),
    )
    details = await _validate_request_details(
        travel_type=travel_type,
        project_code=project_code,
        purpose=purpose,
        db=db,
    )
    booking, picks = _clean_booking_and_picks(
        booked_by, leg_booking, leg_picks, trip_type=trip_type, return_date=return_date, legs=legs,
        mode=mode_val, travel_date=travel_date,
    )
    ident, save_id = await _traveller_details(user_id, traveller_id, db)

    impact_level = await _get_user_impact_level_code(user_id, db)
    blocking = await _determine_blocking_exceptions(
        user_id=user_id, mode_val=mode_val, impact_level=impact_level, travel_date=travel_date, legs=legs, db=db
    )
    if blocking:
        combined_message = " ".join(message for _, message in blocking)
        # 403/409 (never 422) signal to the frontend that this block is exception-eligible —
        # i.e. the employee can resubmit via create_travel_request_with_exception instead of
        # this failing outright. A plain 422 stays reserved for genuine hard-validation errors
        # (invalid travel_mode, missing employee link, ...) that have no override path.
        status_code = (
            status.HTTP_403_FORBIDDEN
            if any(exc_type == "AIR_TRAVEL_UNLOCK" for exc_type, _ in blocking)
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(status_code=status_code, detail=combined_message)

    row = await _insert_travel_request_row(
        user_id=user_id,
        trip_type=trip_type,
        mode_val=mode_val,
        from_city=from_city,
        to_city=to_city,
        travel_date=travel_date,
        return_date=return_date,
        notes=notes,
        legs=legs,
        status_value=TravelRequestStatus.PENDING.value,
        leg_picks=picks,
        ident=ident,
        leg_booking=booking,
        db=db,
        **details,
    )
    if save_id:
        await _save_id_to_profile(user_id, ident, db)

    # Build the (possibly multi-stage, admin-configured) approval chain and notify its first
    # approver(s), then save the request, its legs and its chain together in one commit: quicker
    # than committing each, and if the chain can't be built nothing is saved (the traveler sees the
    # error and can retry) instead of a request being left with no approvers.
    from app.services.workflow_service import init_travel_request_approval_chain

    await init_travel_request_approval_chain(row, db)
    await db.commit()

    # The site visit email (notify_project_stakeholders_if_applicable) goes out once the Travel
    # Desk has fully booked the trip — not here at submission, while it could still be rejected.
    return await _reload_travel_request_with_legs(row.id, db)


async def _insert_travel_request_row(
    *,
    user_id: int,
    trip_type: str,
    mode_val: str,
    from_city: str | None,
    to_city: str | None,
    travel_date: date | None,
    return_date: date | None,
    travel_type: str,
    project_code: str | None,
    purpose: str | None,
    notes: str | None,
    legs: list | None,
    leg_picks: list | None = None,
    ident: dict | None = None,
    leg_booking: dict[int, str] | None = None,
    status_value: str,
    db: AsyncSession,
) -> TravelRequest:
    """Adds the request and its legs without committing: the caller commits them together with
    what goes with them (its approval chain, or its exception request). Every trip gets its legs
    as rows (one-way and round trips too), numbered 1..N, each with who books it (`leg_booking`,
    {seq: COMPANY | SELF}; COMPANY when left out)."""
    from app.services.leg_booking import BOOKED_BY_COMPANY, summary

    rows = leg_rows_for_shape(
        trip_type=trip_type, mode=mode_val, from_city=from_city, to_city=to_city,
        travel_date=travel_date, return_date=return_date, legs=legs,
    )
    booking = {r["seq"]: (leg_booking or {}).get(r["seq"], BOOKED_BY_COMPANY) for r in rows}
    from app.services.reference_numbers import new_travel_reference

    row = TravelRequest(
        **(ident or {}),
        reference=await new_travel_reference(user_id, db),  # SIL-TR-102-007
        booked_by=summary(booking.values()),
        next_leg_seq=len(rows) + 1,
        employee_user_id=user_id,
        trip_type=trip_type,
        travel_mode=mode_val,
        from_city=(from_city.strip() if from_city else None),
        to_city=(to_city.strip() if to_city else None),
        travel_date=travel_date,
        return_date=return_date,
        travel_type=travel_type,
        project_code=project_code,
        purpose=purpose,
        notes=notes,
        leg_picks=leg_picks or None,
        status=status_value,
    )
    db.add(row)
    await db.flush()  # gives it its id
    await db.refresh(row)  # and loads what the database fills in (created_at, ...) for what follows

    for leg in rows:
        if not leg["from_city"] or not leg["to_city"] or leg["travel_date"] is None:
            continue  # validate_trip_shape already refused this; only defensive
        db.add(TravelRequestLeg(
            travel_request_id=row.id,
            leg_sequence=leg["seq"],
            travel_mode=leg["travel_mode"] or mode_val,
            from_city=leg["from_city"],
            to_city=leg["to_city"],
            travel_date=leg["travel_date"],
            preferred_time=leg["preferred_time"],
            booked_by=booking[leg["seq"]],
        ))
    await db.flush()
    # So what follows in this session (the approval chain, its notifications) sees the legs.
    await db.refresh(row, ["legs"])
    return row


def _clean_booking_and_picks(
    booked_by, leg_booking, leg_picks, *, trip_type: str, return_date, legs, mode: str, travel_date
) -> tuple[dict[int, str], list[dict]]:
    """Who books each leg of a new trip ({seq: COMPANY | SELF}, legs numbered 1..N) and the choices
    of travel for the legs the company books (a leg the employee books themselves has none)."""
    from app.services.leg_booking import BOOKED_BY_COMPANY, clean_leg_booking

    count = _expected_leg_count(trip_type, return_date, legs)
    booking = clean_leg_booking(booked_by, leg_booking, list(range(1, count + 1)))
    company = {seq for seq, who in booking.items() if who == BOOKED_BY_COMPANY}
    picks = (
        validate_leg_picks(
            leg_picks, trip_type=trip_type, return_date=return_date, legs=legs, mode=mode,
            travel_date=travel_date, only_seqs=company,
        )
        if company
        else []
    )
    return booking, picks


async def _reload_travel_request_with_legs(request_id: int, db: AsyncSession) -> TravelRequest:
    # populate_existing: the request may still be in this session from saving it (the session keeps
    # objects after commit), so load what the database now has rather than what was in memory.
    stmt = (
        select(TravelRequest)
        .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
        .where(TravelRequest.id == request_id)
        .execution_options(populate_existing=True)
    )
    return (await db.execute(stmt)).scalar_one()


async def create_travel_request_with_exception(
    *,
    user_id: int,
    trip_type: str,
    travel_mode: TravelRequestMode | str,
    from_city: str | None,
    to_city: str | None,
    travel_date: date | None,
    return_date: date | None,
    travel_type: TravelRequestTravelType | str | None,
    project_code: str | None,
    purpose: str | None,
    notes: str | None,
    legs: list | None,
    leg_picks: list | None = None,
    traveller_id: dict | None = None,
    booked_by: str | None = None,
    leg_booking: list | None = None,
    justification: str,
    db: AsyncSession,
) -> TravelRequest:
    """Same validation as create_travel_request, but when the request is only blocked by a
    policy exception, creates it anyway in PENDING_EXCEPTION status and raises the exception
    request instead of rejecting the submission outright."""
    await _validate_common_travel_request_fields(
        user_id=user_id, travel_mode=travel_mode, travel_date=travel_date, legs=legs, db=db
    )
    trip_type = validate_trip_shape(
        trip_type=trip_type, from_city=from_city, to_city=to_city, travel_date=travel_date,
        return_date=return_date, legs=legs, today=_today_ist(),
    )
    mode_val =travel_mode.value if isinstance(travel_mode, TravelRequestMode) else str(travel_mode).upper()
    details = await _validate_request_details(
        travel_type=travel_type,
        project_code=project_code,
        purpose=purpose,
        db=db,
    )
    booking, picks = _clean_booking_and_picks(
        booked_by, leg_booking, leg_picks, trip_type=trip_type, return_date=return_date, legs=legs,
        mode=mode_val, travel_date=travel_date,
    )
    ident, save_id = await _traveller_details(user_id, traveller_id, db)

    impact_level = await _get_user_impact_level_code(user_id, db)
    blocking = await _determine_blocking_exceptions(
        user_id=user_id, mode_val=mode_val, impact_level=impact_level, travel_date=travel_date, legs=legs, db=db
    )

    if not blocking:
        # Nothing actually blocks this — no exception needed, submit normally.
        return await create_travel_request(
            user_id=user_id,
            trip_type=trip_type,
            travel_mode=travel_mode,
            from_city=from_city,
            to_city=to_city,
            travel_date=travel_date,
            return_date=return_date,
            travel_type=travel_type,
            project_code=project_code,
            purpose=purpose,
            notes=notes,
            legs=legs,
            leg_picks=leg_picks,
            traveller_id=traveller_id,
            booked_by=booked_by,
            leg_booking=leg_booking,
            db=db,
        )

    exception_types = [exc_type for exc_type, _ in blocking]

    row = await _insert_travel_request_row(
        user_id=user_id,
        trip_type=trip_type,
        mode_val=mode_val,
        from_city=from_city,
        to_city=to_city,
        travel_date=travel_date,
        return_date=return_date,
        notes=notes,
        legs=legs,
        status_value=TravelRequestStatus.PENDING_EXCEPTION.value,
        leg_picks=picks,
        ident=ident,
        leg_booking=booking,
        db=db,
        **details,
    )
    if save_id:
        await _save_id_to_profile(user_id, ident, db)

    from app.services.workflow_service import create_travel_exception_request

    # One combined ExceptionRequest for every type this submission tripped, not one per type —
    # its approval chain is the union of each type's required-approver roles.
    await create_travel_exception_request(row.id, user_id, exception_types, justification, db)

    # Once every exception approver signs off, this request is approved straight away (no normal
    # approval stages after the exception chain); the site visit email goes out once it's booked.
    return await _reload_travel_request_with_legs(row.id, db)


_TICKETED_STATUSES = (TravelRequestStatus.BOOKED.value, TravelRequestStatus.PARTIALLY_BOOKED.value)


def rescheduling_seqs(req: TravelRequest) -> set[int]:
    """Legs whose ticket an approved trip change is having rescheduled (an OPEN RESCHEDULE
    travel_ticket_task): not booked again until the new ticket is in."""
    from app.services.travel_ticket_task_service import loaded_tasks

    return {task.leg_sequence for task in loaded_tasks(req) if task.kind == "RESCHEDULE" and task.status == "OPEN"}


def _compute_booking_status(
    req: TravelRequest,
    *,
    newly_ticketed_seq: int | None = None,
    rescheduling: set[int] | None = None,
    newly_ticketed_seqs: Sequence[int] = (),
) -> tuple[str, int]:
    """BOOKED once every segment has a ticket; PARTIALLY_BOOKED once any has. Additional
    documents don't count, and nor does a ticket a trip change is having rescheduled (its leg is
    booked again once the new ticket is in). Returns (status, legs_pending).

    newly_ticketed_seq(s) cover the tickets just added in this session, and `rescheduling` the
    reschedules just asked for, which req's viewonly relationships don't see until commit."""
    segment_seqs = {s["seq"] for s in _segments_for_request(req)}
    ticketed = {t.leg_sequence for t in (req.tickets or [])}
    ticketed -= rescheduling_seqs(req) | set(rescheduling or ())
    if newly_ticketed_seq is not None:
        ticketed.add(newly_ticketed_seq)
    ticketed.update(newly_ticketed_seqs)

    legs_pending = len(segment_seqs - ticketed)
    if not legs_pending:
        status = TravelRequestStatus.BOOKED.value
    elif segment_seqs & ticketed:
        status = TravelRequestStatus.PARTIALLY_BOOKED.value
    else:
        status = TravelRequestStatus.APPROVED.value
    return status, legs_pending


def _latest_ticket(req: TravelRequest) -> TravelRequestTicket | None:
    """Most recently uploaded ticket, if this request has any (kept for callers that only
    want a single preview ticket — `build_segments_out` is the source of truth for per-leg
    ticket status)."""
    if req.status not in _TICKETED_STATUSES:
        return None
    # Not a ticket of a leg a trip change removed (kept for the record, cancelled).
    live = {s["seq"] for s in _segments_for_request(req)}
    tickets = [t for t in (req.tickets or []) if t.leg_sequence in live]
    return max(tickets, key=lambda t: t.uploaded_at) if tickets else None


def _ticket_for_leg(req: TravelRequest, leg_sequence: int) -> TravelRequestTicket | None:
    """The ticket on this leg (the newest, if an older upload left several)."""
    tickets = [t for t in (req.tickets or []) if t.leg_sequence == leg_sequence]
    return max(tickets, key=lambda t: (str(t.uploaded_at or ""), t.id or 0)) if tickets else None


async def list_travel_requests_for_employee(user_id: int, db: AsyncSession) -> list[tuple[TravelRequest, TravelRequestTicket | None]]:
    reqs = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.employee_user_id == user_id)
            .order_by(TravelRequest.requested_at.desc())
        )
    ).scalars().all()
    return [(r, _latest_ticket(r)) for r in reqs]


async def get_latest_exceptions_for_requests(request_ids: Sequence[int], db: AsyncSession) -> dict[int, dict]:
    """Latest exception chain (if any) per travel_request_id, keyed for TravelExceptionSummaryOut."""
    if not request_ids:
        return {}

    from app.models.claim_workflow import ExceptionApproval, ExceptionRequest

    exc_rows = (
        await db.execute(
            select(ExceptionRequest)
            .where(ExceptionRequest.travel_request_id.in_(list(request_ids)))
            .order_by(ExceptionRequest.created_at.desc())
        )
    ).scalars().all()
    latest_by_request: dict[int, ExceptionRequest] = {}
    for exc in exc_rows:
        latest_by_request.setdefault(exc.travel_request_id, exc)
    if not latest_by_request:
        return {}

    exc_ids = [exc.id for exc in latest_by_request.values()]
    approvals = (
        await db.execute(
            select(ExceptionApproval)
            .where(ExceptionApproval.exception_request_id.in_(exc_ids))
            .order_by(ExceptionApproval.id.asc())
        )
    ).scalars().all()
    approvals_by_exc: dict[int, list[ExceptionApproval]] = {}
    for a in approvals:
        approvals_by_exc.setdefault(a.exception_request_id, []).append(a)

    out: dict[int, dict] = {}
    for req_id, exc in latest_by_request.items():
        out[req_id] = {
            "id": exc.id,
            "exception_type": exc.exception_type,
            "exception_types": exc.exception_types or [exc.exception_type],
            "status": exc.status,
            "description": exc.description,
            "decision_comment": exc.decision_comment,
            "approvals": [
                {
                    "required_role": a.required_role,
                    "status": a.status,
                    "acted_at": a.acted_at,
                    "comment": a.comment,
                }
                for a in approvals_by_exc.get(exc.id, [])
            ],
        }
    return out


async def _employee_impact_bundle(employee_ids: Sequence[str], db: AsyncSession) -> dict[str, tuple[str, ImpactLevel | None]]:
    """Map employee_id -> (employee full_name, ImpactLevel optional)."""
    if not employee_ids:
        return {}
    emps = (await db.execute(select(Employee).where(Employee.employee_id.in_(set(employee_ids))))).scalars().all()
    impacts: dict[int, ImpactLevel] = {}
    lvl_ids = {e.impact_level_id for e in emps if e.impact_level_id}
    if lvl_ids:
        for il in (
            await db.execute(select(ImpactLevel).where(ImpactLevel.id.in_(lvl_ids)))
        ).scalars().all():
            impacts[il.id] = il

    bundle: dict[str, tuple[str, ImpactLevel | None]] = {}
    for e in emps:
        il = impacts.get(e.impact_level_id) if e.impact_level_id else None
        bundle[e.employee_id] = (e.full_name, il)
    return bundle


async def _ticket_linked_to_viewable_claim(
    ticket: TravelRequestTicket, viewer_user_id: int, db: AsyncSession
) -> bool:
    if not ticket.travel_request_id:
        return False
    trip_ids = (
        await db.execute(
            select(TravelTrip.id).where(TravelTrip.travel_request_id == ticket.travel_request_id)
        )
    ).scalars().all()
    if not trip_ids:
        return False
    from app.services.workflow_service import assert_user_can_view_claim_workflow

    for trip_id in trip_ids:
        claim_ids = (
            await db.execute(select(ClaimTrip.claim_id).where(ClaimTrip.trip_id == int(trip_id)))
        ).scalars().all()
        for cid in claim_ids:
            try:
                await assert_user_can_view_claim_workflow(int(cid), viewer_user_id, db)
                return True
            except HTTPException:
                continue
    return False


async def viewer_can_download_ticket(
    *,
    viewer_user_id: int,
    viewer_role: Role,
    ticket: TravelRequestTicket,
    db: AsyncSession,
) -> bool:
    """Owner, HRBP, reporting manager, or finance/payroll viewer of a linked claim."""
    req = (await db.execute(select(TravelRequest).options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets)).where(TravelRequest.id == ticket.travel_request_id))).scalar_one_or_none()
    if req is None:
        return False
    if req.employee_user_id == viewer_user_id or viewer_role == Role.HRBP_HR:
        return True

    from app.services.permission_config_service import get_effective_permission_matrix

    matrix = await get_effective_permission_matrix(db)
    allowed = matrix.get(viewer_role, set())
    if {"view_reports", "process_payments"} & allowed and await _ticket_linked_to_viewable_claim(
        ticket, viewer_user_id, db
    ):
        return True
    # The traveller's manager, whatever their role.
    if await _actor_is_reporting_manager_for(
        manager_user_id=viewer_user_id, subordinate_user_id=req.employee_user_id, db=db
    ):
        return True
    # Anyone who can see the traveller's ID on it — the Travel Desk and everyone on its approval
    # route — e.g. HRBP and the CEO checking the tickets on a self-booked request before approving.
    try:
        await assert_can_view_id_proof(req, viewer_user_id, viewer_role, db)
        return True
    except HTTPException:
        return False




def company_legs_to_book(req: TravelRequest) -> list[dict]:
    """The company-booked legs that have no ticket yet — what the agents / Travel Desk still book.
    A leg the employee books themselves never counts (they upload its ticket)."""
    ticketed = {t.leg_sequence for t in (req.tickets or [])}
    return [s for s in company_segments_of(req) if s["seq"] not in ticketed]


def company_tasks_open(req: TravelRequest) -> list:
    """The company tickets an approved trip change left to cancel or reschedule (by the agents, or
    the Travel Desk for them)."""
    from app.services.travel_ticket_task_service import open_tasks

    return open_tasks(req, booker="COMPANY")


async def _desk_queue_requests(db: AsyncSession, *, order=None) -> list[TravelRequest]:
    """APPROVED / PARTIALLY_BOOKED trips with a company-booked leg still to book, and trips (booked
    ones too) with a company ticket a change left to cancel or reschedule."""
    from app.models.travel_change import TravelTicketTask

    with_tasks = select(TravelTicketTask.travel_request_id).where(
        TravelTicketTask.status == "OPEN", TravelTicketTask.booker == "COMPANY"
    )
    stmt = (
        select(TravelRequest)
        .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
        .where(
            or_(
                and_(
                    TravelRequest.status.in_(
                        [TravelRequestStatus.APPROVED.value, TravelRequestStatus.PARTIALLY_BOOKED.value]
                    ),
                    TravelRequest.booked_by != "SELF",
                ),
                and_(
                    TravelRequest.status.in_(
                        [
                            TravelRequestStatus.APPROVED.value,
                            TravelRequestStatus.PARTIALLY_BOOKED.value,
                            TravelRequestStatus.BOOKED.value,
                        ]
                    ),
                    TravelRequest.id.in_(with_tasks),
                ),
            )
        )
    )
    if order is not None:
        stmt = stmt.order_by(*order)
    rows = (await db.execute(stmt)).scalars().all()
    return [r for r in rows if company_legs_to_book(r) or company_tasks_open(r)]


async def count_pending_travel_requests_for_desk(db: AsyncSession) -> int:
    """The Travel Desk nav badge: approved trips with a company-booked leg still to book (no
    employee/impact-level enrichment)."""
    return len(await _desk_queue_requests(db))


async def list_pending_travel_requests_for_desk(db: AsyncSession) -> list[dict]:
    """Queue: APPROVED or PARTIALLY_BOOKED (some but not all legs ticketed) — stays actionable
    until every segment has a ticket. Manager approval happens before Travel Desk ever sees it.

    Default order surfaces PARTIALLY_BOOKED requests first (they're mid-booking and easiest to
    finish), then APPROVED ones — each group oldest-first. Only trips with a company-booked leg still
    to book: a leg the employee books themselves isn't the desk's (they upload its ticket —
    self_booked_travel_service), so a trip whose company legs are all booked leaves the queue."""
    status_priority = case(
        (TravelRequest.status == TravelRequestStatus.PARTIALLY_BOOKED.value, 0),
        else_=1,
    )
    rows = await _desk_queue_requests(db, order=(status_priority, TravelRequest.requested_at.asc()))

    user_ids = {r.employee_user_id for r in rows}
    users_map = {}
    if user_ids:
        for u in (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all():
            users_map[u.id] = u
    emp_ids = [u.employee_id for u in users_map.values() if u.employee_id]
    bundles = await _employee_impact_bundle([e for e in emp_ids if e], db)

    enriched: list[dict] = []
    for req in rows:
        u = users_map.get(req.employee_user_id)
        nm, impact = "", None
        if u and u.employee_id and u.employee_id in bundles:
            nm, impact = bundles[u.employee_id]
        lvl_code = _normalize_level(impact.level_code) if impact else "L5A"
        enriched.append(
            {
                "request": req,
                "employee_display_name": nm or (u.full_name if u else "") or "",
                "impact_level_code": lvl_code,
            }
        )
    return enriched


async def list_pending_travel_requests_for_approver(actor_user_id: int, db: AsyncSession) -> list[TravelRequest]:
    """Every PENDING travel request whose currently active approval stage this actor can act
    on — stage-aware (see init_travel_request_approval_chain / approve_travel_request_stage),
    so it correctly surfaces requests routed to a pooled role (HRBP, Finance, CEO, ...), not
    just ones where the actor is specifically the employee's reporting manager (or an active
    delegate of one). Replaces the old reporting-manager-only query, which silently returned
    nothing for any other stage role once the approval chain became admin-configurable.
    """
    from app.models.travel_request import TravelRequestApprovalStage
    from app.services.workflow_service import _user_matches_required_role

    actor = await db.get(User, actor_user_id)
    if actor is None:
        return []

    stmt = (
        select(TravelRequest, TravelRequestApprovalStage)
        .join(
            TravelRequestApprovalStage,
            and_(
                TravelRequestApprovalStage.travel_request_id == TravelRequest.id,
                TravelRequestApprovalStage.stage_number == TravelRequest.current_approval_stage,
            ),
        )
        .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
        .where(
            TravelRequest.status == TravelRequestStatus.PENDING.value,
            TravelRequestApprovalStage.status == "PENDING",
        )
        .order_by(TravelRequest.requested_at.desc())
    )
    candidates = (await db.execute(stmt)).all()

    rows: list[TravelRequest] = []
    passed_over: dict[int, list[str]] = {}
    for req, stage in candidates:
        subject_user = await db.get(User, req.employee_user_id)
        subject_employee_id = subject_user.employee_id if subject_user else None
        if await _user_matches_required_role(actor, stage.required_role, subject_employee_id, db):
            rows.append(req)
            # Earlier stages whose approver missed the SLA, so the request was passed on to here.
            passed_over[req.id] = list(
                (
                    await db.execute(
                        select(TravelRequestApprovalStage.stage_label)
                        .where(
                            TravelRequestApprovalStage.travel_request_id == req.id,
                            TravelRequestApprovalStage.status == "SLA_SKIPPED",
                            TravelRequestApprovalStage.stage_number < stage.stage_number,
                        )
                        .order_by(TravelRequestApprovalStage.stage_number)
                    )
                ).scalars().all()
            )

    user_ids = {r.employee_user_id for r in rows}
    users_map = {}
    if user_ids:
        for u in (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all():
            users_map[u.id] = u
    emp_ids = [u.employee_id for u in users_map.values() if u.employee_id]
    
    from app.services.travel_request_service import _employee_impact_bundle
    bundles = await _employee_impact_bundle([e for e in emp_ids if e], db)

    enriched: list[dict] = []
    for req in rows:
        u = users_map.get(req.employee_user_id)
        nm, impact = "", None
        if u and u.employee_id and u.employee_id in bundles:
            nm, impact = bundles[u.employee_id]
        lvl_code = _normalize_level(impact.level_code) if impact else "L5A"
        enriched.append(
            {
                "request": req,
                "employee_display_name": nm or (u.full_name if u else "") or "",
                "impact_level_code": lvl_code,
                "sla_passed_over": passed_over.get(req.id, []),
            }
        )
    return enriched


def _primary_travel_date(req: TravelRequest) -> date | None:
    if req.trip_type == "MULTI_CITY" and req.legs:
        leg_dates = [leg.travel_date for leg in req.legs if leg.travel_date]
        return min(leg_dates) if leg_dates else None
    return req.travel_date


def leg_label(from_city: str | None, to_city: str | None, travel_date: date | None) -> str:
    """How a leg is named everywhere: where from and to, and its date — "Delhi → Goa · 04/12/2026"."""
    route = f"{from_city or '—'} → {to_city or '—'}"
    return f"{route} · {format_date(travel_date)}" if travel_date else route


def _segments_for_request(req: TravelRequest) -> list[dict]:
    """Independently-ticketable legs of a request, in travel order: one per TravelRequestLeg row.

    Since 14/12/2026 every trip keeps its legs as rows (one-way and round trips too). A leg's
    `seq` is its number for good — tickets, choices of travel and agent messages refer to it — and
    numbers are never reused, so they can have gaps once a leg is removed; legs are listed by date,
    then number. Each carries `booked_by`: COMPANY or SELF for that leg (leg_booking).

    A trip with no leg rows (only ever an odd old one) is worked out from its own columns, as
    before: one-way → leg 1, round trip → onward (1) + return (2)."""
    from app.services.leg_booking import leg_choice, trip_default

    trip_booking = trip_default(getattr(req, "booked_by", None))
    legs = list(req.legs or [])
    if legs:
        ordered = sorted(legs, key=lambda leg: (leg.travel_date or date.min, leg.leg_sequence))
        return [
            {
                "seq": leg.leg_sequence,
                "label": leg_label(leg.from_city, leg.to_city, leg.travel_date),
                "mode": leg.travel_mode or req.travel_mode,
                "from_city": leg.from_city,
                "to_city": leg.to_city,
                "travel_date": leg.travel_date,
                "booked_by": leg_choice(getattr(leg, "booked_by", None) or trip_booking),
            }
            for leg in ordered
        ]
    if req.trip_type == TripType.ROUND_TRIP.value and req.return_date:
        return [
            {
                "seq": 1,
                "label": leg_label(req.from_city, req.to_city, req.travel_date),
                "mode": req.travel_mode,
                "from_city": req.from_city,
                "to_city": req.to_city,
                "travel_date": req.travel_date,
                "booked_by": trip_booking,
            },
            {
                "seq": 2,
                "label": leg_label(req.to_city, req.from_city, req.return_date),
                "mode": req.travel_mode,
                "from_city": req.to_city,
                "to_city": req.from_city,
                "travel_date": req.return_date,
                "booked_by": trip_booking,
            },
        ]
    return [
        {
            "seq": 1,
            "label": leg_label(req.from_city, req.to_city, req.travel_date) if req.from_city else "Ticket",
            "mode": req.travel_mode,
            "from_city": req.from_city,
            "to_city": req.to_city,
            "travel_date": req.travel_date,
            "booked_by": trip_booking,
        }
    ]


async def ticket_details(ticket: TravelRequestTicket, db: AsyncSession) -> dict:
    """What the ticket preview shows beside the file: the trip leg the ticket was uploaded for
    (as booked), its booking details, and who uploaded it. Access is checked by the caller."""
    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == ticket.travel_request_id)
        )
    ).scalar_one_or_none()
    segment = None
    employee_name = None
    if req is not None:
        segment = next((s for s in _segments_for_request(req) if s["seq"] == ticket.leg_sequence), None)
        owner = await db.get(User, req.employee_user_id)
        employee_name = (owner.full_name or owner.email) if owner else None
    uploader = await db.get(User, ticket.uploaded_by_user_id)
    return {
        "id": ticket.id,
        "leg_sequence": ticket.leg_sequence,
        "original_filename": ticket.original_filename,
        "content_type": ticket.content_type,
        "file_size_bytes": ticket.file_size_bytes,
        "pnr_or_booking_ref": ticket.pnr_or_booking_ref,
        "ticket_amount": str(ticket.ticket_amount) if ticket.ticket_amount is not None else None,
        "ticket_travel_class": ticket.ticket_travel_class,
        "external_booking_source": ticket.external_booking_source,
        "notes_for_employee": ticket.notes_for_employee,
        "uploaded_at": ticket.uploaded_at,
        "uploaded_by_name": (uploader.full_name or uploader.email) if uploader else None,
        "request": (
            {
                "id": req.id,
                "reference": travel_ref(req),
                "employee_name": employee_name,
                "trip_type": req.trip_type,
                "travel_mode": req.travel_mode,
                "purpose": req.purpose,
                "segment_count": len(_segments_for_request(req)),
            }
            if req is not None
            else None
        ),
        "segment": (
            {
                "label": segment["label"],
                "mode": segment["mode"],
                "from_city": segment["from_city"],
                "to_city": segment["to_city"],
                "travel_date": segment["travel_date"],
            }
            if segment
            else None
        ),
    }


def build_segments_out(req: TravelRequest) -> list[dict]:
    """Segment descriptors merged with whichever ticket (if any) covers each one.

    Returns plain dicts (each with a raw `TravelRequestTicket | None` under "ticket") so the
    service layer stays schema-agnostic; callers convert to `TravelRequestSegmentOut` /
    `TravelRequestTicketAttachmentOut` themselves.
    """
    return [{**seg, "ticket": _ticket_for_leg(req, seg["seq"])} for seg in _segments_for_request(req)]


def desk_request_matches_text(
    req: TravelRequest, needle: str | None, *, employee_name: str | None, email: str | None
) -> bool:
    """The desk's 'All requests' search: a city on the request or any of its legs, the
    traveller's name or email. Multi-city requests keep their cities on the legs only."""
    if not needle:
        return True
    cities = [req.from_city, req.to_city]
    for leg in req.legs or []:
        cities += [leg.from_city, leg.to_city]
    return any(text and needle in text.lower() for text in (*cities, employee_name, email))


async def list_all_travel_requests_for_desk(
    *,
    db: AsyncSession,
    status_filter: str | None = None,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    impact_level: str | None = None,
    limit: int = 500,
) -> list[dict]:
    stmt = select(TravelRequest).options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
    if status_filter:
        stmt = stmt.where(TravelRequest.status == status_filter)
    stmt = stmt.order_by(TravelRequest.requested_at.desc()).limit(limit)
    reqs = list((await db.execute(stmt)).scalars().all())

    user_ids = {r.employee_user_id for r in reqs}
    users_map: dict[int, User] = {}
    if user_ids:
        users_map = {
            u.id: u
            for u in (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()
        }
    emp_ids = [u.employee_id for u in users_map.values() if u.employee_id]
    bundles = await _employee_impact_bundle([e for e in emp_ids if e], db)

    needle = q.strip().lower() if q and q.strip() else None
    wanted_level = impact_level.strip().upper() if impact_level and impact_level.strip() else None

    def matches_text(req: TravelRequest, u: User | None, employee_name: str) -> bool:
        return desk_request_matches_text(req, needle, employee_name=employee_name, email=u.email if u else None)

    out: list[dict] = []
    for req in reqs:
        u = users_map.get(req.employee_user_id)
        nm, impact = "", None
        if u and u.employee_id and u.employee_id in bundles:
            nm, impact = bundles[u.employee_id]
        display_name = nm or (u.full_name if u else "") or ""
        lvl_code = _normalize_level(impact.level_code) if impact else "L5A"

        if not matches_text(req, u, display_name):
            continue
        if wanted_level and lvl_code != wanted_level:
            continue

        travel_date = _primary_travel_date(req)
        if date_from and (travel_date is None or travel_date < date_from):
            continue
        if date_to and (travel_date is None or travel_date > date_to):
            continue

        out.append(
            {
                "request": req,
                "employee_display_name": display_name,
                "impact_level_code": lvl_code,
            }
        )
    return out


async def get_travel_request_for_viewer(
    request_id: int, viewer_user_id: int, viewer_role: Role, db: AsyncSession
) -> tuple[TravelRequest, TravelRequestTicket | None]:
    req = (await db.execute(select(TravelRequest).options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets)).where(TravelRequest.id == request_id))).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if req.employee_user_id == viewer_user_id:
        return req, _latest_ticket(req)
    if viewer_role == Role.HRBP_HR:
        return req, _latest_ticket(req)
    # The traveller's manager, whatever their role.
    if await _actor_is_reporting_manager_for(
        manager_user_id=viewer_user_id, subordinate_user_id=req.employee_user_id, db=db
    ):
        return req, _latest_ticket(req)
    # The department head asked to approve this request may open it too.
    from app.models.travel_request import TravelRequestApprovalStage
    from app.services.workflow_service import DEPARTMENT_HEAD, is_department_head_for

    has_head_step = (
        await db.execute(
            select(TravelRequestApprovalStage.id).where(
                TravelRequestApprovalStage.travel_request_id == req.id,
                TravelRequestApprovalStage.required_role == DEPARTMENT_HEAD,
            )
        )
    ).scalars().first()
    if has_head_step:
        owner = await db.get(User, req.employee_user_id)
        if await is_department_head_for(viewer_user_id, owner.employee_id if owner else None, db):
            return req, _latest_ticket(req)
    raise HTTPException(status_code=403, detail="Not allowed to view this travel request")


async def _actor_is_reporting_manager_for(
    *, manager_user_id: int, subordinate_user_id: int, db: AsyncSession
) -> bool:
    mgr = await db.get(User, manager_user_id)
    sub_user = await db.get(User, subordinate_user_id)
    if mgr is None or sub_user is None or not mgr.employee_id or not sub_user.employee_id:
        return False
    sub_emp = await db.get(Employee, sub_user.employee_id)
    if sub_emp is None or not sub_emp.reporting_manager_id:
        return False
        
    if sub_emp.reporting_manager_id == mgr.employee_id:
        return True

    from app.services.delegation_service import is_delegation_enabled

    if not await is_delegation_enabled(db):
        return False

    now = now_ist()
    delegators_q = select(Delegation.delegator_id).where(
        Delegation.delegatee_id == manager_user_id,
        Delegation.is_active,
        Delegation.start_date <= now,
        Delegation.end_date >= now
    )
    delegator_user_ids = (await db.execute(delegators_q)).scalars().all()
    if delegator_user_ids:
        delegator_emp_ids = (await db.execute(select(User.employee_id).where(User.id.in_(delegator_user_ids)))).scalars().all()
        if sub_emp.reporting_manager_id in delegator_emp_ids:
            return True

    return False


async def approve_travel_request(
    request_id: int, actor_user_id: int, role: Role, db: AsyncSession, *, comment: str | None = None
) -> TravelRequest:
    """Approves whichever stage of the configured approval chain is currently active for this
    request — a single-stage chain (today's default) behaves identically to the old
    hardcoded "reporting manager approves" flow; a multi-stage chain just advances one step at
    a time instead of jumping straight to APPROVED. Authorization is enforced per-stage inside
    approve_travel_request_stage (via the stage's own required_role), not by this function —
    unlike the old assert_can_approve_or_reject, that correctly lets a non-reporting-manager
    role (e.g. HRBP) act on a stage actually routed to them.
    """
    from app.services.workflow_service import approve_travel_request_stage

    return await approve_travel_request_stage(request_id, actor_user_id, comment, db)


async def reject_travel_request(
    request_id: int, actor_user_id: int, role: Role, reason: str, db: AsyncSession
) -> TravelRequest:
    from app.services.workflow_service import reject_travel_request_stage

    return await reject_travel_request_stage(request_id, actor_user_id, reason, db)


async def cancel_travel_request(request_id: int, owner_user_id: int, db: AsyncSession) -> TravelRequest:
    req = (
        await db.execute(
            select(TravelRequest).options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets)).where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if req.employee_user_id != owner_user_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    if req.status not in (TravelRequestStatus.PENDING.value, TravelRequestStatus.PENDING_EXCEPTION.value):
        raise HTTPException(status_code=409, detail="Only PENDING requests can be cancelled")

    # Whoever's turn it was on a still-open exception: told it's been withdrawn (after commit).
    to_tell: list[tuple[int, str]] = []
    if req.status == TravelRequestStatus.PENDING_EXCEPTION.value:
        from app.models.claim_workflow import ExceptionApproval, ExceptionRequest, ExceptionRequestStatus
        from app.services.workflow_service import _exception_label, _user_ids_for_exception_role_for_travel

        pending_exceptions = (
            await db.execute(
                select(ExceptionRequest).where(
                    ExceptionRequest.travel_request_id == req.id,
                    ExceptionRequest.status == ExceptionRequestStatus.PENDING.value,
                )
            )
        ).scalars().all()
        now = now_ist()
        for exc in pending_exceptions:
            # Closed without a decision — not a rejection (the exception log lists it as Cancelled).
            exc.status = ExceptionRequestStatus.CANCELLED.value
            exc.decided_at = now
            exc.decision_comment = "Travel request cancelled by employee."
            approvals = (
                await db.execute(
                    select(ExceptionApproval).where(ExceptionApproval.exception_request_id == exc.id)
                )
            ).scalars().all()
            for a in approvals:
                if a.status == ExceptionRequestStatus.PENDING.value:
                    for uid in await _user_ids_for_exception_role_for_travel(req, a.required_role, db):
                        to_tell.append((uid, _exception_label(exc)))
                if a.status in (ExceptionRequestStatus.PENDING.value, "AWAITING"):
                    a.status = ExceptionRequestStatus.CANCELLED.value

    req.status = TravelRequestStatus.CANCELLED.value
    await db.commit()
    await db.refresh(req)

    if to_tell:
        try:
            from app.models.claim_workflow import NotificationCategory
            from app.services.notification_service import create_notification

            for uid, label in dict.fromkeys(to_tell):
                await create_notification(
                    user_id=uid,
                    title=f"Exception Cancelled: {travel_ref(req)}",
                    body=f"The {label} exception for {travel_ref(req)} no longer needs your review — "
                    "the traveller cancelled the travel request.",
                    link="/hr/exceptions",
                    category=NotificationCategory.EXCEPTION.value,
                    db=db,
                )
            await db.commit()
        except Exception as e:  # noqa: BLE001 — a notification failure never undoes the cancellation
            logger.exception("Failed to tell approvers TR-%s was cancelled: %s", req.id, e)
            await db.rollback()
        await db.refresh(req)
    return req


# Approved = with the travel agent (or waiting on the desk to send it); see cancel_booked_trip.
_DESK_CANCELLABLE_STATUSES = (
    TravelRequestStatus.APPROVED.value,
    TravelRequestStatus.PARTIALLY_BOOKED.value,
    TravelRequestStatus.BOOKED.value,
)


def trip_start_date(req: TravelRequest) -> date | None:
    """The first day of the trip: its earliest leg (or its travel date)."""
    dates = [s["travel_date"] for s in _segments_for_request(req) if s.get("travel_date")]
    if req.travel_date:
        dates.append(req.travel_date)
    return min(dates) if dates else None


async def cancel_booked_trip(request_id: int, actor_user_id: int, reason: str | None, db: AsyncSession) -> TravelRequest:
    """The Travel Desk cancels a trip that hasn't started yet: one still with the travel agent
    (approved, not booked — since 07/12/2026), partly booked, or booked. The request becomes
    CANCELLED and every booked ticket's trip is marked cancelled, so it can't be claimed; the
    agents' booking links and the admins' conversation links stop working with it (they only open
    approved / booked trips). The traveller sees it greyed out under Past and gets an in-app
    notification with the reason; nobody is emailed (the user's rule), and the audit log records
    it with the reason. Cancelling tickets already bought, with the airline / railway / bus
    operator or the agent, stays with the desk. A self-booked trip still waiting on the employee's
    tickets isn't the desk's to cancel."""
    from app.services.audit_service import log_event
    from app.services.reimbursement_service import trip_ids_on_claims

    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if req.status not in _DESK_CANCELLABLE_STATUSES:
        raise HTTPException(status_code=409, detail="Only approved or booked trips can be cancelled here")
    if req.status == TravelRequestStatus.APPROVED.value and getattr(req, "booked_by", None) == "SELF":
        raise HTTPException(
            status_code=409,
            detail="The employee is booking this trip themselves and hasn't uploaded the tickets yet, "
            "so it can't be cancelled here",
        )
    start = trip_start_date(req)
    if start is not None and start < _today_ist():
        raise HTTPException(status_code=409, detail="This trip has already started, so it can't be cancelled")

    trips = list(
        (
            await db.execute(
                select(TravelTrip).where(
                    TravelTrip.travel_request_id == req.id, TravelTrip.status != TripStatus.CANCELLED
                )
            )
        ).scalars().all()
    )
    on_claims = await trip_ids_on_claims([t.id for t in trips], db)
    if on_claims:
        raise HTTPException(
            status_code=409, detail=f"This trip is on {next(iter(on_claims.values()))}, so it can't be cancelled"
        )

    reason = " ".join((reason or "").split())[:500] or None
    now = now_ist()
    for trip in trips:
        trip.status = TripStatus.CANCELLED
        trip.cancellation_reason = reason or "Cancelled by the travel desk"
        trip.cancelled_at = now
    previous = req.status
    req.status = TravelRequestStatus.CANCELLED.value
    req.current_approval_stage = None
    req.desk_cancelled_at = now
    # A change the traveller asked for that was still waiting goes with it.
    from app.services.travel_change_service import cancel_open_changes

    await cancel_open_changes(req, "The travel desk cancelled the trip.", db)
    # And the ticket changes an approved change left (the desk cancels the tickets as a whole).
    from app.services.travel_ticket_task_service import void_open_tasks

    void_open_tasks(req, "The travel desk cancelled the trip.")
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="travel_request_cancelled_by_desk",
        actor_id=actor_user_id,
        old={"status": previous},
        new={"status": req.status, "trips_cancelled": len(trips), "comment": reason},
        db=db,
    )
    await db.commit()

    try:
        from app.models.claim_workflow import NotificationCategory
        from app.services.notification_service import create_notification

        first = (_segments_for_request(req) or [{}])[0]
        what = f"{first.get('from_city') or req.from_city or ''} → {first.get('to_city') or req.to_city or ''}".strip(" →")
        when = f" on {format_date(start)}" if start else ""
        booked = previous != TravelRequestStatus.APPROVED.value
        trip = "booked trip" if booked else "trip"
        await create_notification(
            user_id=req.employee_user_id,
            title=f"Trip cancelled: {travel_ref(req)}",
            body=f"The travel desk cancelled your {trip}{f' ({what})' if what else ''}{when}"
            + ("." if booked else " before it was booked.")
            + (f" Reason: {reason.rstrip('.')}." if reason else "")
            + " It can't be claimed.",
            link="/travel-requests",
            category=NotificationCategory.SYSTEM.value,
            db=db,
            # In the app only — nobody is emailed about a cancelled trip (the user's rule).
            send_email=False,
        )
        await db.commit()
    except Exception as e:  # noqa: BLE001 — a notification failure never undoes the cancellation
        logger.exception("Failed to tell the traveller TR-%s was cancelled: %s", req.id, e)
        await db.rollback()
    return await _reload_travel_request_with_legs(req.id, db)


async def upload_ticket_for_request(
    *,
    request_id: int,
    uploader_user_id: int,
    file: UploadFile,
    payload: dict,
    leg_sequence: int = 1,
    db: AsyncSession,
    booking_source: str | None = None,
    agent_mode: str | None = None,
    agent_email: str | None = None,
    rescheduled: bool = False,
    also_legs: list[dict] | None = None,
) -> tuple[TravelRequest, TravelRequestTicket, TravelTrip]:
    """HRBP uploads a ticket PDF/image for one segment of the request (the whole trip for
    ONE_WAY, or one of the onward/return/multi-city legs). The request becomes PARTIALLY_BOOKED
    once at least one segment is ticketed, and BOOKED once every segment has one — then the
    admins are emailed the tickets (admin_travel_email). `booking_source`: "agent" for the travel
    agent's upload (upload_ticket_via_agent), with `agent_mode` / `agent_email` (their link's).

    `also_legs` ([{seq, ticket_amount}]): the other legs the same ticket covers (shared_ticket — a
    round trip or multi-leg booking is often one ticket). The file is stored once and goes on every
    one of them, each with its own ticket row, booked trip and share of the fare
    (`payload["ticket_amount"]` is then the main leg's share; each may be ₹0, the total can't be).

    A leg whose ticket an approved trip change is having rescheduled takes its new ticket only from
    the reschedule (travel_ticket_task_service.reschedule_company_ticket — `rescheduled`), which
    records the charges with it.

    Emails (ticket_upload_email): the traveller gets the ticket attached; when the agent uploaded
    it, every HRBP and the agent are told it's booked and uploaded. Nobody else. One set of emails
    per upload, however many legs the ticket covers."""
    from app.services.shared_ticket import parse_leg_fare

    req = (
        await db.execute(
            select(TravelRequest).options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets)).where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")

    also_legs = list(also_legs or [])
    if also_legs and rescheduled:
        raise HTTPException(status_code=422, detail="A rescheduled ticket goes on its own leg")
    segments = _segments_for_request(req)
    seqs = [leg_sequence] + [int(a["seq"]) for a in also_legs]
    moving = rescheduling_seqs(req)
    chosen: list[dict] = []
    for seq in seqs:
        segment = next((s for s in segments if s["seq"] == seq), None)
        if segment is not None and segment.get("booked_by") == "SELF":
            raise HTTPException(
                status_code=409,
                detail="The employee books this leg themselves, so they upload its ticket"
                if len(segments) > 1 else "The employee booked this trip themselves, so they upload its tickets",
            )
        if seq in moving and not rescheduled:
            raise HTTPException(
                status_code=409,
                detail="This leg's ticket is being rescheduled. Upload the new ticket with its charges under "
                "Changes to make.",
            )
        chosen.append(segment)
    # A leg that already has a ticket gets this one instead (a corrected or re-issued ticket):
    # the same ticket row and trip are updated, so each leg keeps one ticket and one trip.
    replacing_by_seq = {seq: _ticket_for_leg(req, seq) for seq in seqs}
    replacing = replacing_by_seq[leg_sequence]
    allowed_statuses = (TravelRequestStatus.APPROVED.value, TravelRequestStatus.PARTIALLY_BOOKED.value)
    if all(t is not None for t in replacing_by_seq.values()):
        allowed_statuses += (TravelRequestStatus.BOOKED.value,)
    if req.status not in allowed_statuses:
        raise HTTPException(status_code=409, detail="Travel request must be APPROVED before ticket upload")
    for seq, segment in zip(seqs, chosen, strict=True):
        if segment is None:
            raise HTTPException(status_code=422, detail=f"leg_sequence {seq} is not a valid segment for this request")
    segment = chosen[0]
    if also_legs:
        # One fare for the whole ticket, shared out across its legs: ₹0 is fine on a leg, not on all.
        fares = [parse_leg_fare(payload.get("ticket_amount"), segment["label"])] + [
            parse_leg_fare(a.get("ticket_amount"), seg["label"]) for a, seg in zip(also_legs, chosen[1:], strict=True)
        ]
        if sum(fares) <= 0:
            raise HTTPException(status_code=422, detail="Enter the ticket's fare in rupees (more than ₹0)")
    else:
        fares = [parse_ticket_amount(payload.get("ticket_amount"))]
    ticket_amount = sum(fares, Decimal("0.00"))
    # Same required fields as the ticket form (Travel Desk and the agent's page): a ticket without
    # its booking reference or who it's with can't be checked or used by the traveller.
    missing = [
        name
        for key, name in (("pnr_or_booking_ref", "PNR / booking reference"), ("provider", "provider"))
        if not str(payload.get(key) or "").strip()
    ]
    if missing:
        raise HTTPException(status_code=422, detail=f"Fill in the {' and '.join(missing)} before saving the ticket")

    owner = await db.get(User, req.employee_user_id)
    if owner is None or not owner.employee_id:
        raise HTTPException(status_code=422, detail="Request owner employee record incomplete")

    content = await file.read()
    digest, suffix = _validate_ticket_file(file.filename or "ticket.pdf", file.content_type or "application/octet-stream", content)

    path = Path(settings.travel_ticket_storage_dir) / str(request_id) / f"{digest}{suffix}"
    await file_storage.save(path, content, file.content_type or None)

    pnr = payload.get("pnr_or_booking_ref")
    notes_emp = payload.get("notes_for_employee")
    provider = str(payload.get("provider") or "Travel Desk")
    was_booked = req.status == TravelRequestStatus.BOOKED.value

    async def book_leg(seg: dict, fare: Decimal) -> tuple[TravelRequestTicket, TravelTrip]:
        seq = seg["seq"]
        mode_str = seg["mode"] or req.travel_mode
        try:
            mode_enum = TravelMode[mode_str]
        except KeyError as exc:
            raise HTTPException(status_code=500, detail="Invalid travel_mode on request") from exc
        meta = {"travel_request_id": request_id, "leg_sequence": seq, "source": "travel_desk_upload", "parsed": payload}
        if len(seqs) > 1:
            meta["shared_ticket_legs"] = seqs
        old = replacing_by_seq[seq]
        trip = None
        if old is not None and old.travel_trip_id is not None:
            trip = await db.get(TravelTrip, old.travel_trip_id)
        if trip is None:
            trip = TravelTrip(
                employee_user_id=req.employee_user_id,
                travel_request_id=request_id,
                travel_request_reference=getattr(req, "reference", None),  # read-only: so its number shows right away
                booked_by_travel_desk=True,
                assigned_to_employee_id=owner.employee_id,
                reference_id=f"DESK-{request_id}-{seq}-{uuid4().hex[:8].upper()}"[:64],
                travel_class=None,
                amount=Decimal("0.00"),
                gst_invoice_requested=False,
            )
            db.add(trip)
        # (Kept on a replaced trip: its id and reference, so claims already linked to it still are.)
        trip.mode = mode_enum
        trip.from_city = seg["from_city"]
        trip.to_city = seg["to_city"]
        trip.travel_date = seg["travel_date"]
        trip.provider = provider[:64]
        trip.booking_metadata = meta
        trip.status = TripStatus.CONFIRMED
        trip.boarding_pass_path = str(path).replace("\\", "/") if mode_enum == TravelMode.FLIGHT else None
        # This leg's share of the fare the desk confirmed: travel spend reports add up trip amounts.
        trip.amount = fare
        new_trip = trip.id is None
        await db.flush()
        if new_trip:
            # A leg a trip change added goes on the trip's claims not submitted yet (a claim covers
            # every leg of one trip).
            from app.services.travel_change_apply import link_new_leg_to_open_claims

            await link_new_leg_to_open_claims(trip, db)

        row = old or TravelRequestTicket(travel_request_id=request_id, leg_sequence=seq)
        row.travel_trip_id = trip.id
        row.uploaded_by_user_id = uploader_user_id
        row.file_sha256 = digest
        row.original_filename = (file.filename or "ticket.bin")[:255]
        row.storage_path = str(path)
        row.content_type = (file.content_type or "application/octet-stream")[:128]
        row.file_size_bytes = len(content)
        row.pnr_or_booking_ref = pnr.strip()[:128] if isinstance(pnr, str) and pnr.strip() else None
        row.ticket_amount = fare
        row.notes_for_employee = notes_emp if isinstance(notes_emp, str) else None
        if booking_source:
            row.external_booking_source = booking_source
        if old is not None:
            row.uploaded_at = now_ist()
        else:
            db.add(row)
        return row, trip

    booked = [await book_leg(seg, fare) for seg, fare in zip(chosen, fares, strict=True)]
    ticket_row, trip = booked[0]

    req.status, legs_pending = _compute_booking_status(req, newly_ticketed_seqs=seqs)
    fully_booked = req.status == TravelRequestStatus.BOOKED.value
    # For the emails, worked out before the commit expires the request's relationships.
    from app.services.ticket_upload_email import email_ticket_uploaded, leg_name

    def email_leg(seg: dict) -> dict:
        index = next(i for i, s in enumerate(segments) if s["seq"] == seg["seq"])
        return {
            "name": leg_name(index, len(segments)),
            "mode": seg["mode"] or req.travel_mode,
            "from_city": seg["from_city"],
            "to_city": seg["to_city"],
            "travel_date": seg["travel_date"],
        }

    email_legs = [email_leg(seg) for seg in chosen]
    ticketed_now = {t.leg_sequence for t in (req.tickets or [])} | set(seqs)
    agent_legs_left = (
        sum(1 for s in agent_segments(req, agent_mode) if s["seq"] not in ticketed_now) if agent_mode else 0
    )
    labels = " and ".join(seg["label"] for seg in chosen)

    # Create notification for employee
    try:
        from app.services.notification_service import create_notification
        if replacing is not None:
            title = "Ticket Updated"
            body = f"The Travel Desk replaced your ticket for {labels}."
        elif fully_booked:
            title = "Travel Booked"
            body = (
                f"Your ticket for {req.from_city} -> {req.to_city} has been booked and uploaded by the Travel Desk."
                if len(segments) == 1
                else "All legs of your trip have been ticketed and uploaded by the Travel Desk."
            )
        else:
            title = "Travel Partially Booked"
            ticketed_text = (
                f"{labels} have been ticketed, on one ticket." if len(chosen) > 1 else f"{labels} has been ticketed."
            )
            body = f"{ticketed_text} {legs_pending} leg(s) still pending."
        if rescheduled:
            title = "Ticket rescheduled"
            body = f"Your ticket for {segment['label']} was rescheduled. The new ticket is in Travora and your email."
        # In Travora only: the traveller's email is the one with the ticket attached (below).
        await create_notification(
            user_id=req.employee_user_id,
            title=title,
            body=body,
            link="/travel-requests",
            category="CLAIM_UPDATE",
            db=db,
            send_email=False,
        )
    except Exception as e:
        print(f"Failed to create notification: {e}")

    await db.commit()
    await db.refresh(req)
    for row, leg_trip in booked:
        await db.refresh(row)
        await db.refresh(leg_trip)
    await email_ticket_uploaded(
        request_id=req.id,
        request_reference=getattr(req, "reference", None),
        traveller_name=(getattr(owner, "full_name", None) or getattr(owner, "email", None) or "The traveller"),
        traveller_email=getattr(owner, "email", None),
        leg=email_legs[0],
        more_legs=email_legs[1:],
        pnr=ticket_row.pnr_or_booking_ref,
        provider=provider,
        amount=ticket_amount,
        notes=ticket_row.notes_for_employee,
        file_name=file.filename,
        content=content,
        legs_left=legs_pending,
        replaced=replacing is not None,
        agent_mode=agent_mode,
        agent_email=agent_email,
        agent_legs_left=agent_legs_left,
        db=db,
    )
    if fully_booked and not was_booked:
        await _notify_stakeholders_once_booked(req, db)
        from app.services.admin_travel_email import email_admins_trip_booked

        await email_admins_trip_booked(req.id, db)
    return req, ticket_row, trip


def _city_words(name: str | None) -> set[str]:
    """Words in a city/station name, lower-case, for loose matching ("NEW DELHI (NDLS)" ~ "Delhi")."""
    import re

    return {w for w in re.findall(r"[a-z]+", (name or "").lower()) if len(w) >= 3}


def _same_city(a: str | None, b: str | None) -> bool | None:
    """True/False when both are known, None when either is missing."""
    wa, wb = _city_words(a), _city_words(b)
    if not wa or not wb:
        return None
    return bool(wa & wb)


def ticket_leg_mismatch(read: dict, segment: dict) -> str | None:
    """A plain-words warning when a ticket's route or date doesn't look like this leg's, else None."""
    from_ok = _same_city(read.get("from_city"), segment.get("from_city"))
    to_ok = _same_city(read.get("to_city"), segment.get("to_city"))
    leg_date = segment.get("travel_date")
    leg_date_text = leg_date.isoformat() if leg_date else ""
    date_ok = None if not read.get("travel_date") or not leg_date_text else read["travel_date"] == leg_date_text
    if from_ok is not False and to_ok is not False and date_ok is not False:
        return None

    def when(value: str) -> str:
        try:
            return format_date(date.fromisoformat(value))
        except ValueError:
            return value

    says = " → ".join(x.title() if x.isupper() else x for x in (read.get("from_city"), read.get("to_city")) if x)
    says = says or "another route"
    if read.get("travel_date"):
        says += f" on {when(read['travel_date'])}"
    leg = f"{segment.get('from_city')} → {segment.get('to_city')}"
    if leg_date_text:
        leg += f" on {when(leg_date_text)}"
    return f"This ticket may be for a different leg. It says {says}, but this leg is {leg}."


def shareable_legs(req: TravelRequest, main_seq: int, eligible: list[dict]) -> list[dict]:
    """The other legs a ticket uploaded on `main_seq` could also go on (shared_ticket): of the
    `eligible` legs (the ones this uploader books), those without a ticket yet, or on the same
    ticket as the main leg now (a corrected round-trip ticket replaces it on both), and not being
    rescheduled by a trip change."""
    current = _ticket_for_leg(req, main_seq)
    same_file = getattr(current, "file_sha256", None)
    moving = rescheduling_seqs(req)
    out = []
    for seg in eligible:
        if seg["seq"] == main_seq or seg["seq"] in moving:
            continue
        ticket = _ticket_for_leg(req, seg["seq"])
        if ticket is None or (same_file and ticket.file_sha256 == same_file):
            out.append(seg)
    return out


def ticket_read_result(read: dict, main: dict, others: list[dict]) -> dict:
    """What the upload forms get back from reading a ticket: the reader's fields, a warning if it
    doesn't look like this leg's ticket, and the other legs it covers with each one's fare
    (`also_legs`, `fare_split` — shared_ticket.legs_on_ticket). `amount` is then this leg's fare."""
    from app.services.shared_ticket import legs_on_ticket

    covers = legs_on_ticket(read, main, others)
    out = {**read, "also_legs": covers["also"], "fare_split": covers["fare_split"]}
    out["amount"] = covers["amount"]
    out["mismatch"] = None if covers["matched_main"] else ticket_leg_mismatch(read, main)
    return out


async def read_ticket_for_leg(
    *,
    request_id: int,
    leg_sequence: int,
    file: UploadFile,
    db: AsyncSession,
    eligible: Callable[[TravelRequest], list[dict]] | None = None,
) -> dict:
    """Reads a ticket the Travel Desk is about to upload, so its form can fill in the PNR and
    provider, warn if the ticket looks like it's for another leg, and suggest the other legs the
    same ticket covers (a round trip is often one ticket). `eligible`: the legs this uploader books
    (default: every leg the company books). Stores nothing."""
    import asyncio

    from app.services.ticket_reader import read_ticket_sync

    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    segment = next((s for s in _segments_for_request(req) if s["seq"] == leg_sequence), None)
    if segment is None:
        raise HTTPException(status_code=422, detail=f"Leg {leg_sequence} isn't part of this request")

    content = await file.read()
    content_type = file.content_type or "application/octet-stream"
    _validate_ticket_file(file.filename or "ticket.pdf", content_type, content)
    if not settings.gemini_api_key:
        raise HTTPException(status_code=503, detail="Ticket reading isn't set up — type the details in")
    try:
        read = await asyncio.to_thread(
            read_ticket_sync,
            content,
            content_type,
            api_key=settings.gemini_api_key,
            models=[settings.gemini_invoice_model_primary, settings.gemini_invoice_model_fallback],
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="Couldn't read this ticket — type it in") from exc
    others = shareable_legs(req, leg_sequence, (eligible or company_segments_of)(req))
    return ticket_read_result(read, segment, others)


_SUPPORTING_DOC_STATUSES = (
    TravelRequestStatus.APPROVED.value,
    TravelRequestStatus.PARTIALLY_BOOKED.value,
    TravelRequestStatus.BOOKED.value,
)


async def upload_supporting_document(
    *,
    request_id: int,
    uploader_user_id: int,
    file: UploadFile,
    description: str | None,
    db: AsyncSession,
) -> tuple[TravelRequestSupportingDocument, str]:
    """Travel Desk attaches an optional additional document (hotel voucher, itinerary, ...) to an
    approved request. It doesn't change the request's status. Returns (document, status)."""
    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if req.status not in _SUPPORTING_DOC_STATUSES:
        raise HTTPException(status_code=409, detail="Travel request must be APPROVED before documents can be uploaded")

    content = await file.read()
    digest, suffix = _validate_ticket_file(
        file.filename or "document.pdf", file.content_type or "application/octet-stream", content, kind="Document"
    )

    path = Path(settings.travel_ticket_storage_dir) / str(request_id) / "supporting" / f"{digest}{suffix}"
    await file_storage.save(path, content, file.content_type or None)

    note = description.strip()[:255] if isinstance(description, str) and description.strip() else None
    doc = TravelRequestSupportingDocument(
        travel_request_id=request_id,
        uploaded_by_user_id=uploader_user_id,
        file_sha256=digest,
        original_filename=(file.filename or "document.bin")[:255],
        storage_path=str(path),
        content_type=(file.content_type or "application/octet-stream")[:128],
        file_size_bytes=len(content),
        description=note,
    )
    db.add(doc)

    try:
        from app.services.notification_service import create_notification

        await create_notification(
            user_id=req.employee_user_id,
            title="Travel Desk Added a Document",
            body=f"The Travel Desk added “{note}” to your travel request."
            if note
            else "The Travel Desk added a document to your travel request.",
            link="/travel-requests",
            category="CLAIM_UPDATE",
            db=db,
            send_email=False,  # in Travora only (the user, 08/12/2026), like a removed document
        )
    except Exception as e:
        print(f"Failed to create notification: {e}")

    await db.commit()
    await db.refresh(doc)
    return doc, req.status


async def remove_supporting_document(*, document_id: int, actor_user_id: int, db: AsyncSession) -> None:
    """Travel Desk removes an additional document — one added by mistake, so the right one can be
    uploaded instead. Only while documents can be added (approved, partly booked, booked). The audit
    log records it; the traveller gets an in-app notification, no email. The file is deleted unless
    another document on the trip is the very same file (same contents, same stored file)."""
    from app.services.audit_service import log_event

    doc = await db.get(TravelRequestSupportingDocument, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    req = await db.get(TravelRequest, doc.travel_request_id)
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if req.status not in _SUPPORTING_DOC_STATUSES:
        raise HTTPException(
            status_code=409, detail="Documents can only be removed while the trip is approved or booked"
        )

    name = doc.description or doc.original_filename
    path = doc.storage_path
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="supporting_document_removed",
        actor_id=actor_user_id,
        old={"document": doc.original_filename, "description": doc.description},
        new=None,
        db=db,
    )
    await db.delete(doc)
    await db.flush()
    still_used = await db.scalar(
        select(TravelRequestSupportingDocument.id).where(TravelRequestSupportingDocument.storage_path == path).limit(1)
    )
    try:
        from app.services.notification_service import create_notification

        await create_notification(
            user_id=req.employee_user_id,
            title="Travel Desk Removed a Document",
            body=f"The Travel Desk removed “{name}” from your travel request.",
            link="/travel-requests",
            category="CLAIM_UPDATE",
            db=db,
            send_email=False,
        )
    except Exception as e:  # noqa: BLE001 — a notification failure never stops the removal
        logger.exception("Failed to tell the traveller a document was removed from TR-%s: %s", req.id, e)
    await db.commit()

    if not still_used:
        try:
            await file_storage.delete(path)
        except Exception as e:  # noqa: BLE001 — a leftover file never undoes the removal
            logger.warning("Couldn't delete removed document file %s: %s", path, e)


async def assert_can_download_supporting_document(
    viewer_user_id: int, viewer_role: Role, doc: TravelRequestSupportingDocument, db: AsyncSession
) -> None:
    """Owner, HRBP, anyone with Travel Desk access, or the owner's reporting manager."""
    req = await db.get(TravelRequest, doc.travel_request_id)
    if req is not None:
        if req.employee_user_id == viewer_user_id or viewer_role == Role.HRBP_HR:
            return

        from app.services.permission_config_service import get_effective_permission_matrix

        matrix = await get_effective_permission_matrix(db)
        if "view_travel_desk" in matrix.get(viewer_role, set()):
            return
        # The traveller's manager, whatever their role.
        if await _actor_is_reporting_manager_for(
            manager_user_id=viewer_user_id, subordinate_user_id=req.employee_user_id, db=db
        ):
            return
    raise HTTPException(status_code=403, detail="Not allowed to download this document")


async def assert_can_download_ticket(
    viewer_user_id: int, viewer_role: Role, ticket: TravelRequestTicket, db: AsyncSession
) -> None:
    ok = await viewer_can_download_ticket(
        viewer_user_id=viewer_user_id, viewer_role=viewer_role, ticket=ticket, db=db
    )
    if not ok:
        raise HTTPException(status_code=403, detail="Not allowed to download this ticket")


# --- Travel agents: booking links -------------------------------------------------------------
#
# A trip the company books goes to the travel agents once it's approved — since 01/12/2026 one per
# mode: the flight agent (CompanyProfile.flight_agent_email) gets the flight legs, the train agent
# (train_agent_email) the train legs. Bus legs have no agent: anyone with the Travel Desk books them
# there. Each agent gets a link of their own (TravelAgentLink) to upload their tickets without a
# login. Every public endpoint (app/api/v1/public_travel_booking.py) resolves its request SOLELY
# through resolve_agent_link below — never by trusting a request id from the client — and that's
# the single gate that also rejects a stale/superseded token or a request that's no longer
# bookable, with the same generic "no longer valid" shape either way.

_AGENT_BOOKABLE_STATUSES = (TravelRequestStatus.APPROVED.value, TravelRequestStatus.PARTIALLY_BOOKED.value)
AGENT_MODES = (TravelRequestMode.FLIGHT.value, TravelRequestMode.TRAIN.value)
# A link sent before agents were split (migration c7f1d3b8e2a4): covers every leg of the trip.
LEGACY_ALL_LEGS = "ALL"
AGENT_NAMES = {"FLIGHT": "flight agent", "TRAIN": "train agent", LEGACY_ALL_LEGS: "travel agent"}


async def agent_emails(db: AsyncSession) -> dict[str, str]:
    """{FLIGHT: address, TRAIN: address} from Admin -> Company Profile ("" when not set)."""
    from app.models.expense_category import CompanyProfile

    profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    return {
        "FLIGHT": ((profile.flight_agent_email if profile else None) or "").strip(),
        "TRAIN": ((profile.train_agent_email if profile else None) or "").strip(),
    }


async def agent_emails_configured(db: AsyncSession) -> dict[str, bool]:
    """Which agents have an email set — the Travel Desk uses this (not the admin-only company-profile
    read, which view_travel_desk alone may not be allowed to call) to offer "Send to flight agent" /
    "Send to train agent"."""
    return {mode: bool(address) for mode, address in (await agent_emails(db)).items()}


def segment_mode(req: TravelRequest, segment: dict) -> str:
    return str(segment.get("mode") or req.travel_mode or "").upper()


def company_segments_of(req: TravelRequest) -> list[dict]:
    """The legs the company books (agents / Travel Desk) — not the ones the employee books."""
    from app.services.leg_booking import company_segments

    return company_segments(_segments_for_request(req))


def agent_segments(req: TravelRequest, mode: str) -> list[dict]:
    """The legs `mode`'s agent books: the company-booked legs of that mode, or every company-booked
    leg for a link sent before agents were split (ALL). Bus legs are no agent's — the Travel Desk
    books them — and a leg the employee books themselves is nobody's but theirs."""
    segments = company_segments_of(req)
    if mode == LEGACY_ALL_LEGS:
        return segments
    return [s for s in segments if segment_mode(req, s) == mode]


def _leg_position(index: int, count: int) -> str:
    """The small heading over a leg in the agent's email ("1 of 2"; "Journey" for one) — its
    route and date are shown on their own lines."""
    return f"{index + 1} of {count}" if count > 1 else "Journey"


# What the agent sees of the traveller's chosen service — enough to book it, nothing else.
_AGENT_PICK_OPTION_FIELDS = (
    "name", "operator", "number", "depart_time", "arrive_time",
    "from_station", "to_station", "duration", "travel_class", "fare_inr",
)


def agent_leg_pick(req: TravelRequest, seq: int) -> dict | None:
    """The traveller's choice for one leg (up to three ranked flights, their own description, or
    the kind of bus) and when they want to leave, trimmed to what the travel agent needs to book
    it. `option` is the 1st choice (what a single-choice reader shows); `options` all of them."""
    pick = next((p for p in (req.leg_picks or []) if isinstance(p, dict) and p.get("seq") == seq), None)
    if not pick:
        return None
    options = [
        {k: option[k] for k in _AGENT_PICK_OPTION_FIELDS if option.get(k) is not None}
        for option in pick_options(pick)
    ]
    return {
        "seq": seq,
        "choice": pick.get("choice"),
        "note": pick.get("note"),
        "time_windows": clean_time_windows(pick.get("time_windows")),
        # Train and bus legs: the earliest they can leave, the latest they must arrive (date + time).
        "leave_after": pick.get("leave_after"),
        "reach_by": pick.get("reach_by"),
        "bus_types": clean_bus_types(pick.get("bus_types")),
        "searched_at": pick.get("searched_at"),
        "option": options[0] if options else None,
        "options": options,
    }


def _agent_email_legs(req: TravelRequest, segments: list[dict]) -> list[dict]:
    """Legs as the agent's (and the admins') email lists them."""
    return [
        {
            "label": _leg_position(i, len(segments)),
            "mode": seg["mode"] or req.travel_mode,
            "from_city": seg["from_city"],
            "to_city": seg["to_city"],
            "travel_date": seg["travel_date"],
            "pick": agent_leg_pick(req, seg["seq"]),
        }
        for i, seg in enumerate(segments)
    ]


async def send_travel_request_to_agent(
    *, request_id: int, mode: str, sent_by_user_id: int, db: AsyncSession
) -> TravelRequest:
    """The Travel Desk's "Send to flight agent" / "Send to train agent" (or resend): issues that
    agent a fresh link for their legs — see issue_agent_booking_links. The request has to be
    APPROVED/PARTIALLY_BOOKED, have legs of that mode, and that agent's email has to be set."""
    mode = str(mode or "").upper()
    if mode not in AGENT_MODES:
        raise HTTPException(status_code=422, detail="Choose the flight agent or the train agent")
    req = (
        await db.execute(
            select(TravelRequest).options(selectinload(TravelRequest.legs)).where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if getattr(req, "booked_by", None) == "SELF":
        raise HTTPException(
            status_code=409, detail="The employee booked this trip themselves, so it doesn't go to a travel agent"
        )
    if req.status not in _AGENT_BOOKABLE_STATUSES:
        raise HTTPException(
            status_code=409, detail="Only approved or partially booked requests can be sent to a travel agent"
        )
    if not agent_segments(req, mode):
        raise HTTPException(status_code=422, detail=f"This trip has no {mode.lower()} legs for the {AGENT_NAMES[mode]}")
    result = await issue_agent_booking_links(req, sent_by_user_id=sent_by_user_id, db=db, modes=[mode])
    if mode not in result["sent"]:
        raise HTTPException(status_code=422, detail=f"Set a {AGENT_NAMES[mode]} email in Company Profile first")

    await db.commit()
    # Re-read with everything the response is built from: after the commit the request's
    # relationships are expired, and lazy-loading them while building the response fails.
    return (
        await db.execute(
            select(TravelRequest)
            .options(
                selectinload(TravelRequest.legs),
                selectinload(TravelRequest.tickets),
                selectinload(TravelRequest.supporting_documents),
                selectinload(TravelRequest.agent_links),
            )
            .where(TravelRequest.id == req.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def refresh_agent_link(
    req: TravelRequest, mode: str, address: str, sent_by_user_id: int, links: dict, db: AsyncSession
):
    """`mode`'s agent link for `req` with a fresh token (made if there's none; `links`: the trip's
    links by mode, updated), sent now to `address` by `sent_by_user_id`. Their older emailed link
    stops working. Doesn't commit."""
    from app.models.travel_request import TravelAgentLink

    link = links.get(mode)
    if link is None:
        link = TravelAgentLink(travel_request_id=req.id, mode=mode)
        db.add(link)
        links[mode] = link
    link.token = secrets.token_urlsafe(32)
    link.agent_email = address
    link.sent_at = now_ist()
    link.sent_by_user_id = sent_by_user_id
    # A link cancelled when the trip went to self booking is in force again once it's re-sent.
    link.voided_at = None
    await db.flush()
    return link


async def issue_agent_booking_links(
    req: TravelRequest, *, sent_by_user_id: int, db: AsyncSession, modes: list[str] | None = None
) -> dict:
    """Emails each travel agent a fresh link to book their legs of `req` — the flight agent the
    flight legs, the train agent the train legs — or only `modes` (the Travel Desk's send/resend).
    A resend replaces that agent's link, so their older emailed one stops working; a link sent
    before agents were split (ALL) is replaced once either agent gets theirs. Doesn't commit.
    `req.legs` must already be loaded.

    Returns {"sent": [modes emailed], "no_email": [modes with legs but no agent email],
    "agents": [{mode, email, legs}] as emailed (for the admins' email)}."""
    from app.models.expense_category import CompanyProfile
    from app.models.travel_request import TravelAgentLink
    from app.services.agent_booking_email import build_agent_booking_email
    from app.services.audit_service import log_event
    from app.services.notification_service import send_email_in_background
    from app.services.travel_id_proof_service import id_type_label, meal_label

    profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    company_name = ((profile.company_name if profile else None) or "").strip() or "Your client"
    emails = await agent_emails(db)
    links = {
        link.mode: link
        for link in (
            await db.execute(select(TravelAgentLink).where(TravelAgentLink.travel_request_id == req.id))
        ).scalars().all()
    }
    owner = await db.get(User, req.employee_user_id)
    employee_name = (owner.full_name or owner.email) if owner else "An employee"
    entitlement = await travel_entitlement(req.employee_user_id, db)
    result: dict = {"sent": [], "no_email": [], "agents": []}

    for mode in AGENT_MODES:
        if modes is not None and mode not in modes:
            continue
        segments = agent_segments(req, mode)
        if not segments:
            continue
        address = emails[mode]
        if not address:
            result["no_email"].append(mode)
            continue
        resend = links.get(mode) is not None
        link = await refresh_agent_link(req, mode, address, sent_by_user_id, links, db)
        token = link.token

        legs = _agent_email_legs(req, segments)
        subject, body, html = build_agent_booking_email(
            company_name=company_name,
            reference=travel_ref(req),
            traveller=employee_name,
            id_name=req.id_name,
            id_type=id_type_label(req.id_type),
            meal=meal_label(req.meal_preference),
            has_passport=bool(req.passport_number),
            trip_type=req.trip_type,
            legs=legs,
            eligibility=entitlement_note_text(entitlement, mode=mode),
            notes=req.notes,
            link=f"{settings.app_url}/book/{token}",
            mode=mode,
        )
        try:
            # In the background: sending (or approving) doesn't wait for the mail server.
            send_email_in_background(address, f"[Travora] {subject}", body, html)
        except Exception as e:  # noqa: BLE001 — the link is already saved; a mail failure shouldn't undo it
            logger.exception("Failed to email the %s for TR-%s: %s", AGENT_NAMES[mode], req.id, e)
        await log_event(
            entity_type="travel_request",
            entity_id=str(req.id),
            action="travel_request_sent_to_agent",
            actor_id=sent_by_user_id,
            old={"agent_link_sent_before": resend},
            new={"agent_link_sent_before": True, "agent": mode, "agent_email": address},
            db=db,
        )
        result["sent"].append(mode)
        result["agents"].append({"mode": mode, "email": address, "legs": legs})

    legacy = links.get(LEGACY_ALL_LEGS)
    if result["sent"] and legacy is not None:
        await db.delete(legacy)
        await db.flush()
    return result


def desk_booking_legs(req: TravelRequest, *, no_email: list[str]) -> list[dict]:
    """The legs the Travel Desk books after approval: company-booked bus legs (no agent), and the
    legs of an agent whose email isn't set — as the admins' email lists them."""
    segments = [
        s
        for s in company_segments_of(req)
        if segment_mode(req, s) not in AGENT_MODES or segment_mode(req, s) in no_email
    ]
    return _agent_email_legs(req, segments)


async def assert_can_view_id_proof(req: TravelRequest, viewer_user_id: int, viewer_role: Role, db: AsyncSession) -> None:
    """Who may open a traveller's ID: the traveller; the Travel Desk; anyone who can open the
    request (their manager, a department head on it); anyone on its approval route, normal or
    exception; and admins who can override its approval."""
    from app.core.rbac import get_extra_permissions
    from app.models.claim_workflow import ExceptionApproval, ExceptionRequest
    from app.models.travel_request import TravelRequestApprovalStage
    from app.services.permission_config_service import get_effective_permission_matrix
    from app.services.workflow_service import _user_matches_required_role

    if req.employee_user_id == viewer_user_id:
        return
    perms = set((await get_effective_permission_matrix(db)).get(viewer_role, set()))
    perms |= await get_extra_permissions(viewer_user_id, db)
    if perms & {"view_travel_desk", "override_approvals"}:
        return
    try:
        await get_travel_request_for_viewer(req.id, viewer_user_id, viewer_role, db)
        return
    except HTTPException:
        pass
    viewer = await db.get(User, viewer_user_id)
    owner = await db.get(User, req.employee_user_id)
    roles = set(
        (
            await db.execute(
                select(TravelRequestApprovalStage.required_role).where(
                    TravelRequestApprovalStage.travel_request_id == req.id
                )
            )
        ).scalars().all()
    ) | set(
        (
            await db.execute(
                select(ExceptionApproval.required_role)
                .join(ExceptionRequest, ExceptionRequest.id == ExceptionApproval.exception_request_id)
                .where(ExceptionRequest.travel_request_id == req.id)
            )
        ).scalars().all()
    )
    for role in roles:
        if role and viewer and await _user_matches_required_role(
            viewer, role, owner.employee_id if owner else None, db
        ):
            return
    raise HTTPException(status_code=403, detail="You can't view this traveller's ID")


async def resolve_agent_link(token: str, db: AsyncSession, *, switched_ok: bool = False):
    """The single gate every public /book/{token} endpoint goes through: resolves a token to its
    agent link and travel request (loaded with legs/tickets). Raises a plain, generic 404 — same
    shape whether the token is unknown, was superseded by a resend (the link's token is replaced,
    so a stale one simply matches no row), or the request is no longer bookable (already fully
    BOOKED, cancelled, or rejected) — so the response never reveals which case it is.

    A trip an IT admin switched to self booking (admin_edit_service) is no longer the agent's to
    book, and nor is a link cancelled by such a switch (voided_at) even once the trip is back with
    the company, until the agent is sent a new one: every action answers 409 saying the booking is
    no longer valid. Only reading the page (`switched_ok`) still opens it, to show that notice —
    also once the trip has been booked."""
    from app.models.travel_request import TravelAgentLink

    link = req = None
    if token and token.strip():
        link = (
            await db.execute(select(TravelAgentLink).where(TravelAgentLink.token == token.strip()))
        ).scalar_one_or_none()
        if link is not None:
            req = (
                await db.execute(
                    select(TravelRequest)
                    .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
                    .where(TravelRequest.id == link.travel_request_id)
                )
            ).scalar_one_or_none()
    switched = req is not None and link_cancelled(req, link)
    if switched and switched_ok and req.status in (*_AGENT_BOOKABLE_STATUSES, "BOOKED"):
        return req, link
    if link is None or req is None or not (
        req.status in _AGENT_BOOKABLE_STATUSES
        # A booked trip whose change left this agent tickets to cancel or reschedule.
        or (req.status == TravelRequestStatus.BOOKED.value and _link_has_tasks(req, link))
    ):
        raise HTTPException(status_code=404, detail="This link is no longer valid")
    if switched:
        from app.services.admin_edit_service import booking_invalid_notice

        owner = await db.get(User, req.employee_user_id)
        raise HTTPException(status_code=409, detail=booking_invalid_notice(owner, req))
    return req, link


def _link_has_tasks(req: TravelRequest, link) -> bool:
    from app.services.travel_ticket_task_service import agent_tasks

    return bool(agent_tasks(req, link.mode))


def link_cancelled(req: TravelRequest, link) -> bool:
    """An agent's link whose booking is no longer valid: the trip is self booked now, or the link
    was cancelled when it was switched to self booking (and not sent again since)."""
    return (req.booked_by or "COMPANY") == "SELF" or getattr(link, "voided_at", None) is not None


async def resolve_agent_booking_request(token: str, db: AsyncSession) -> TravelRequest:
    """The travel request behind an agent's link (see resolve_agent_link)."""
    req, _link = await resolve_agent_link(token, db)
    return req


def _assert_agents_leg(req: TravelRequest, link, leg_sequence: int) -> None:
    """An agent only books the legs on their link (the flight agent the flight legs, ...)."""
    if leg_sequence not in {s["seq"] for s in agent_segments(req, link.mode)}:
        raise HTTPException(status_code=404, detail="That leg isn't on this booking link")


AGENT_WAIT_FOR_CHOICE = (
    "The company hasn't chosen a ticket for this leg yet. Send them options from Messages, and book "
    "and upload it once they choose one."
)


async def _assert_admin_chose(req: TravelRequest, link, leg_sequence: int, db: AsyncSession) -> None:
    """The agent books a leg only after an admin has chosen one of their options for it ("Book this
    one" in the conversation, agent_conversation_service.agreed_choices). A leg that already has a
    ticket (booked before this rule) can still have it corrected."""
    from app.services.agent_conversation_service import agreed_choices

    if _ticket_for_leg(req, leg_sequence) is not None:
        return
    if leg_sequence not in await agreed_choices(req.id, link.mode, db):
        raise HTTPException(status_code=409, detail=AGENT_WAIT_FOR_CHOICE)


async def agent_booking_summary(token: str, db: AsyncSession) -> dict:
    """Exactly what the agent's public page may show: the route/dates/notes for each of THEIR legs
    (the flight agent sees only the flight legs, ...), which are already ticketed, and the
    traveller's entitlement for that mode — nothing else (no employee id, no other requests, no
    claims or pay data). Reuses travel_entitlement/entitlement_note_text, the same policy-in-effect
    helpers the Travel Desk's own detail panel is built from."""
    from app.services.admin_edit_service import booking_invalid_notice, trip_changes
    from app.services.agent_conversation_service import agreed_choices
    from app.services.travel_ticket_task_service import agent_tasks, task_out

    req, link = await resolve_agent_link(token, db, switched_ok=True)
    owner = await db.get(User, req.employee_user_id)
    employee_name = (owner.full_name or owner.email) if owner else "Traveller"
    if link_cancelled(req, link):
        # Changed to self booking: the page only says the booking for this traveller is no longer
        # valid — not why, when, which legs or what else changed (the user, 08/12/2026).
        return {
            "reference": travel_ref(req),
            "agent_mode": link.mode,
            "employee_name": employee_name,
            "trip_type": "",
            "impact_level": "",
            "entitlement_text": "",
            "segments": [],
            "switched_to_self": True,
            "booking_invalid": True,
            "notice": booking_invalid_notice(owner, req),
            "changes": [],
        }
    mine = {s["seq"] for s in agent_segments(req, link.mode)}
    # What IT admins changed on the trip since — only what's this agent's (nothing emailed it).
    changes = await trip_changes(req.id, db, agent_mode=link.mode)
    agreed = await agreed_choices(req.id, link.mode, db)
    entitlement = await travel_entitlement(req.employee_user_id, db)
    segments = [s for s in build_segments_out(req) if s["seq"] in mine]
    moving = rescheduling_seqs(req)
    from app.services.travel_id_proof_service import id_type_label, meal_label

    return {
        "reference": travel_ref(req),
        "agent_mode": link.mode,
        "employee_name": employee_name,
        # Tickets are issued in the name on the traveller's ID.
        "id_name": req.id_name,
        "id_type": id_type_label(req.id_type),
        "has_id_proof": req.has_id_proof,
        "meal_preference": meal_label(req.meal_preference),
        # Only on this token-gated page, never in the email.
        "passport_number": req.passport_number,
        "passport_expiry": req.passport_expiry,
        "trip_type": req.trip_type,
        "notes": req.notes,
        "impact_level": entitlement["impact_level"],
        "entitlement_text": entitlement_note_text(
            entitlement, mode=None if link.mode == LEGACY_ALL_LEGS else link.mode
        ),
        "segments": [
            {
                "seq": s["seq"],
                "label": s["label"],
                "mode": s["mode"],
                "from_city": s["from_city"],
                "to_city": s["to_city"],
                "travel_date": s["travel_date"],
                "ticketed": s["ticket"] is not None and s["seq"] not in moving,
                "rescheduling": s["seq"] in moving,
                "pick": agent_leg_pick(req, s["seq"]),
                # The option an admin chose for this leg; until then the agent can't book it.
                "agreed": agreed.get(s["seq"]),
            }
            for s in segments
        ],
        "changes": changes,
        # The tickets an approved trip change left this agent to cancel or reschedule.
        "tasks": [task_out(t) for t in agent_tasks(req, link.mode)],
    }


async def read_ticket_via_agent(*, token: str, leg_sequence: int, file: UploadFile, db: AsyncSession) -> dict:
    """Same as read_ticket_for_leg, reached through the agent's token instead of an authenticated
    request id — see resolve_agent_link for why the request id is never taken from the caller
    here. Only for a leg on the agent's link; the other legs it suggests the ticket covers are on
    their link too, each one the company has chosen a ticket for."""
    from app.services.agent_conversation_service import agreed_choices

    req, link = await resolve_agent_link(token, db)
    _assert_agents_leg(req, link, leg_sequence)
    await _assert_admin_chose(req, link, leg_sequence, db)
    agreed = await agreed_choices(req.id, link.mode, db)

    def bookable(fresh: TravelRequest) -> list[dict]:
        return [
            s for s in agent_segments(fresh, link.mode)
            if s["seq"] in agreed or _ticket_for_leg(fresh, s["seq"]) is not None
        ]

    return await read_ticket_for_leg(
        request_id=req.id, leg_sequence=leg_sequence, file=file, db=db, eligible=bookable
    )


async def upload_ticket_via_agent(
    *,
    token: str,
    file: UploadFile,
    payload: dict,
    leg_sequence: int,
    db: AsyncSession,
    also_legs: list[dict] | None = None,
) -> tuple[TravelRequest, TravelRequestTicket, TravelTrip]:
    """Same upload_ticket_for_request the Travel Desk itself uses, reached through the agent's
    token, for a leg on their link. Attributed to whoever sent the link (there's no account for the
    agent) and marked external_booking_source="agent" so a desk-booked ticket can later be told
    apart from one the agent booked. Notifies that person afterwards, same pattern as other travel
    notifications. `also_legs`: the other legs the same ticket covers (upload_ticket_for_request),
    each on their link and chosen by the company, like the main one."""
    req, link = await resolve_agent_link(token, db)
    seqs = [leg_sequence] + [int(a["seq"]) for a in also_legs or []]
    for seq in seqs:
        _assert_agents_leg(req, link, seq)
        await _assert_admin_chose(req, link, seq, db)
    sender_id = link.sent_by_user_id
    if sender_id is None:
        # Only a link sent before agents were split can lack a sender; never attribute an agent
        # upload to nobody.
        raise HTTPException(status_code=404, detail="This link is no longer valid")

    agent_mode = link.mode
    agent_address = getattr(link, "agent_email", None) or (await agent_emails(db)).get(agent_mode) or None
    updated_req, ticket, trip = await upload_ticket_for_request(
        request_id=req.id,
        uploader_user_id=sender_id,
        file=file,
        payload=payload,
        leg_sequence=leg_sequence,
        db=db,
        booking_source="agent",
        agent_mode=agent_mode,
        agent_email=agent_address,
        also_legs=also_legs,
    )

    # The HRBPs see it in Travora too (their email went with the upload). Not whoever sent the trip
    # to the agent, nor any approver: only the traveller, the HRBPs and the agent hear of a ticket.
    try:
        from app.services.notification_service import create_notification

        on_ticket = [s for s in _segments_for_request(updated_req) if s["seq"] in seqs]
        leg_label = " and ".join(s["label"] for s in on_ticket) or f"leg {leg_sequence}"
        reference = travel_ref(updated_req)
        hrbps = (
            await db.execute(select(User.id).where(User.role == Role.HRBP_HR, User.is_active.is_(True)))
        ).scalars().all()
        for hrbp_id in hrbps:
            await create_notification(
                user_id=hrbp_id,
                title=f"Agent booked {leg_label} on {reference}",
                body=(
                    f"The {AGENT_NAMES.get(agent_mode, 'travel agent')} uploaded a ticket for {leg_label} "
                    f"on {reference}."
                ),
                link=f"/travel-desk?view=all&open={updated_req.id}",
                category="CLAIM_UPDATE",
                db=db,
                send_email=False,
            )
        await db.commit()
    except Exception as e:  # noqa: BLE001 — a notification failure must never undo the upload
        logger.exception("Failed to tell the HRBPs of the agent's booking on TR-%s: %s", updated_req.id, e)

    return updated_req, ticket, trip


async def read_ticket_bytes(ticket: TravelRequestTicket) -> tuple[bytes, str]:
    content = await file_storage.read(ticket.storage_path)
    if content is None:
        raise HTTPException(status_code=404, detail="Ticket file missing on server")
    return content, ticket.content_type


async def list_trips_for_merged_employee_scope(user_id: int, db: AsyncSession) -> list[TravelTrip]:
    """Merged 'my trips': own employee_user_id trips OR desk-booked assigned to user's employee id."""
    user = await db.get(User, user_id)
    pred = TravelTrip.employee_user_id == user_id
    if user and user.employee_id:
        pred = or_(
            pred,
            and_(
                TravelTrip.booked_by_travel_desk.is_(True),
                TravelTrip.assigned_to_employee_id == user.employee_id,
            ),
        )
    stmt = (
        select(TravelTrip).where(pred).order_by(TravelTrip.travel_date.desc(), TravelTrip.created_at.desc())
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return one_trip_per_desk_leg(rows)


def one_trip_per_desk_leg(rows: Sequence[TravelTrip]) -> list[TravelTrip]:
    """Each Travel Desk-booked leg once. A second ticket for a leg now replaces the first (same
    trip), but uploads from before that left two trips for one leg: the newest is kept (`rows`
    come newest first within a date)."""
    seen: set[tuple[int, int]] = set()
    out: list[TravelTrip] = []
    for trip in rows:
        meta = trip.booking_metadata if isinstance(trip.booking_metadata, dict) else {}
        if trip.booked_by_travel_desk and trip.travel_request_id and meta.get("leg_sequence") is not None:
            key = (int(trip.travel_request_id), int(meta["leg_sequence"]))
            if key in seen:
                continue
            seen.add(key)
        out.append(trip)
    return out


async def desk_ticket_ids_for_trips(rows: Sequence[TravelTrip], db: AsyncSession) -> dict[int, int | None]:
    """trip_id -> travel_request_ticket id for preview URLs."""
    if not rows:
        return {}
    req_ids = {t.travel_request_id for t in rows if t.travel_request_id}
    out_map: dict[int, int | None] = dict.fromkeys([t.id for t in rows], None)
    if not req_ids:
        return out_map

    tic_rows = (
        await db.execute(
            select(TravelRequestTicket).where(
                TravelRequestTicket.travel_request_id.in_(req_ids)
            )
        )
    ).scalars().all()
    # A request can now have several trips (one per ticketed leg — round trip onward/return,
    # or multiple multi-city legs), each with its own ticket, so match by travel_trip_id first.
    # Only fall back to "latest ticket for the request" when a trip has no direct ticket link
    # (legacy rows from before per-trip linkage, or trips booked outside the desk-upload flow).
    by_trip_id: dict[int, TravelRequestTicket] = {}
    by_rid: dict[int, TravelRequestTicket] = {}
    for tr in tic_rows:
        if tr.travel_trip_id is not None:
            by_trip_id[tr.travel_trip_id] = tr
        prev = by_rid.get(tr.travel_request_id)
        if prev is None or tr.uploaded_at > prev.uploaded_at:
            by_rid[tr.travel_request_id] = tr

    for t in rows:
        cand = by_trip_id.get(t.id)
        if cand is None and t.travel_request_id and t.travel_request_id in by_rid:
            cand = by_rid[t.travel_request_id]
        out_map[t.id] = cand.id if cand else None
    return out_map


async def list_team_travel_calendar(manager_user_id: int, db: AsyncSession) -> list[dict]:
    """List upcoming confirmed trips for subordinates of the given manager."""
    mgr = await db.get(User, manager_user_id)
    if not mgr or not mgr.employee_id:
        return []
        
    sub_stmt = select(Employee).where(Employee.reporting_manager_id == mgr.employee_id)
    subs = (await db.execute(sub_stmt)).scalars().all()
    if not subs:
        return []
    
    sub_emp_ids = [s.employee_id for s in subs]
    sub_names_map = {s.employee_id: s.full_name for s in subs}
    
    user_stmt = select(User.id, User.employee_id).where(User.employee_id.in_(sub_emp_ids))
    sub_user_map = {row[0]: row[1] for row in (await db.execute(user_stmt)).all()}
    
    if not sub_user_map:
        return []
        
    # Get trips for these users
    trip_stmt = (
        select(TravelTrip)
        .where(
            and_(
                or_(
                    TravelTrip.employee_user_id.in_(sub_user_map.keys()),
                    TravelTrip.assigned_to_employee_id.in_(sub_emp_ids)
                ),
                TravelTrip.status == TripStatus.CONFIRMED,
                TravelTrip.travel_date >= _today_ist()
            )
        )
        .order_by(asc(TravelTrip.travel_date))
        .limit(100)
    )
    trips = (await db.execute(trip_stmt)).scalars().all()
    
    out = []
    for t in trips:
        emp_id = t.assigned_to_employee_id or sub_user_map.get(t.employee_user_id)
        out.append({
            "id": t.id,
            "employee_name": sub_names_map.get(emp_id, "Unknown"),
            "travel_date": t.travel_date.isoformat() if t.travel_date else None,
            "mode": t.mode.value,
            "route": f"{t.from_city} -> {t.to_city}",
            "reference": t.reference_id,
        })
    return out
