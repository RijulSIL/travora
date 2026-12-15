"""Reminders to claim a trip before its claim window closes (claim_submission_rules.claim_windows,
counted in calendar days from the trip's end date):

- the day before the last day it can be claimed without a late-claim exception (with the default
  15-day window: on day 14, "tomorrow is the last day");
- the day before the last day it can be claimed at all (default 30 days: on day 29, "tomorrow is
  the last day; after that it's archived").

Asked for by the business (04/12/2026): every trip that has ended and isn't cancelled — claimed or
not, as a nudge for bills not claimed yet — in-app and by email, at 10 am IST on exactly that day
(any day: the windows count calendar days, not working days; the SLA monitor runs this every few
minutes, so it goes out at about 10:00). Just those two per trip, nothing on other days: each is
sent once, on its own day only — later that day if the server was down at 10, never the day after.
No "on time" reminder when late-claim exceptions are switched off in the Approval Matrix (nothing
changes after that day), or for the CEO (never late) — the archive one still goes.

A trip is every leg booked from one travel request (as on a claim); a trip booked on its own is
just itself. Its end date is trip_end_dates' (the last leg, or the request's return date)."""

from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import trip_ref
from app.core.timezone import format_date, now_ist
from app.models.claim_workflow import Notification, NotificationCategory
from app.models.travel_booking import TravelTrip, TripStatus
from app.services.claim_submission_rules import claim_windows
from app.services.notification_service import create_notification

REMIND_FROM_HOUR = 10
ON_TIME = "on_time"
ARCHIVE = "archive"
TITLES = {
    ON_TIME: "Claim your trip on time",
    ARCHIVE: "Your trip is about to be archived",
}
# A trip can't plausibly run longer than this: how far back a leg's own date is looked for.
_LONGEST_TRIP_DAYS = 180


def reminders_due(trip_end: date, today: date, late_after: int, archive_after: int, on_time_too: bool) -> list:
    """[(kind, last day)] due today for a trip that ended on `trip_end`: only on the day before each
    last day (day 14 and day 29 with the default 15 / 30-day windows), never on any other day.
    When both windows close on the same day, only the archive one (it's the one that matters)."""
    due = []
    days = (today - trip_end).days
    if on_time_too and late_after < archive_after and days == late_after - 1:
        due.append((ON_TIME, trip_end + timedelta(days=late_after)))
    if days == archive_after - 1:
        due.append((ARCHIVE, trip_end + timedelta(days=archive_after)))
    return due


def reminder_text(kind: str, route: str, ref: str, trip_end: date, last_day: date) -> tuple[str, str]:
    about = f"Your trip {route} ({ref}) ended on {format_date(trip_end)}."
    if kind == ON_TIME:
        body = (
            f"{about} Tomorrow, {format_date(last_day)}, is the last day to claim any bills for it without a "
            "late-claim exception. After that, a claim for this trip needs an exception, with a reason."
        )
    else:
        body = (
            f"{about} Tomorrow, {format_date(last_day)}, is the last day any bills for it can be claimed. "
            "After that the trip is archived and can't be claimed at all."
        )
    return TITLES[kind], body


def _route(legs: list[TravelTrip]) -> str:
    legs = sorted(legs, key=lambda leg: (leg.travel_date, leg.id))
    cities = [legs[0].from_city] + [leg.to_city for leg in legs]
    return " → ".join(cities)


async def remind_trip_claim_deadlines(db: AsyncSession, now: datetime | None = None) -> int:
    """Sends what's due now. Returns how many reminders went out."""
    from app.services.reimbursement_service import trip_end_dates
    from app.services.workflow_service import get_workflow_config, is_ceo_user, is_exception_enabled

    now = now or now_ist()
    if now.hour < REMIND_FROM_HOUR:
        return 0
    today = now.date()
    cfg = await get_workflow_config(db)
    late_after, archive_after = claim_windows(cfg)
    late_claims_flagged = is_exception_enabled(cfg, "LATE_CLAIM")

    legs = (
        await db.execute(
            select(TravelTrip).where(
                TravelTrip.status != TripStatus.CANCELLED,
                TravelTrip.travel_date <= today,
                TravelTrip.travel_date >= today - timedelta(days=archive_after + _LONGEST_TRIP_DAYS),
            )
        )
    ).scalars().all()
    if not legs:
        return 0
    ends = await trip_end_dates(list(legs), db)
    trips: dict[tuple, list[TravelTrip]] = defaultdict(list)
    for leg in legs:
        trips[("request", leg.travel_request_id) if leg.travel_request_id else ("trip", leg.id)].append(leg)

    ceo: dict[int, bool] = {}
    sent = 0
    for key, trip_legs in trips.items():
        trip_end = max(ends[leg.id] for leg in trip_legs)
        user_id = trip_legs[0].employee_user_id
        if user_id not in ceo:
            ceo[user_id] = await is_ceo_user(user_id, db)
        due = reminders_due(trip_end, today, late_after, archive_after, late_claims_flagged and not ceo[user_id])
        if not due:
            continue
        ref = (
            trip_ref(key[1], getattr(trip_legs[0], "travel_request_reference", None))
            if key[0] == "request"
            else trip_legs[0].reference_id
        )
        # Opens a new travel claim with this trip already picked (every leg: the picker selects a
        # trip only when all its legs are in the list).
        link = "/claims/travel/new?tripIds=" + ",".join(str(leg.id) for leg in sorted(trip_legs, key=lambda x: x.id))
        for kind, last_day in due:
            title, body = reminder_text(kind, _route(trip_legs), ref, trip_end, last_day)
            already = await db.scalar(
                select(Notification.sqlid)
                .where(Notification.user_id == user_id, Notification.title == title, Notification.link == link)
                .limit(1)
            )
            if already:
                continue
            await create_notification(
                user_id=user_id,
                title=title,
                body=body,
                link=link,
                category=NotificationCategory.CLAIM_UPDATE.value,
                db=db,
            )
            # Saved one by one: the email is already on its way, so the "already sent" check above
            # must see this reminder even if a later one fails.
            await db.commit()
            sent += 1
    return sent
