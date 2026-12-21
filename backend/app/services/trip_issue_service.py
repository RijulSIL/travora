"""Trip issues (asked for on 21/12/2026): the traveller reports a problem with a trip that can't be
changed directly any more, and IT Admin reopens it for one change or closes it with a reply.

- Who and when: the trip's traveller, on an approved or (partly) booked trip once a leg has been
  travelled (before that they request a change directly — travel_change_service), until 30 days
  after its last travel date. One live issue per trip (OPEN or REOPENED).
- IT Admin: everyone whose role holds "edit_requests" (as for editing trips) is told in Travora and
  by email (people of the same role share one email) and finds it in All Requests. They never act
  on their own trip.
  - Reopen (with an optional note): the traveller may send ONE change to the trip — legs already
    travelled and past dates included — which follows the travel requests' approval route like any
    change. Sending it marks the issue CHANGE_REQUESTED; withdrawing that change before it's decided
    reopens the issue again (nothing happened); once decided either way the issue is done.
  - Close (with a reply, required): nothing changes on the trip.
- The traveller is told in Travora and by email when it's reopened or closed.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import travel_ref
from app.core.timezone import format_date
from app.models.auth import User
from app.models.travel_change import LIVE_ISSUE_STATUSES, TripIssue, TripIssueStatus
from app.models.travel_request import TravelRequest, TravelRequestLeg
from app.services.audit_service import log_event
from app.services.notification_service import create_notification

ISSUE_DAYS_AFTER_TRIP = 30
DESCRIPTION_MIN = 10
TEXT_MAX = 2000
# Where IT Admin finds them, and where the traveller sees their trips.
ADMIN_LINK = "/requests?show=issues"
TRAVELLER_LINK = "/travel-requests"
ACTION_REQUIRED = "ACTION_REQUIRED"
CLAIM_UPDATE = "CLAIM_UPDATE"


def _today() -> date:
    from app.services.travel_request_service import _today_ist

    return _today_ist()


def _now() -> datetime:
    from app.services import workflow_service as ws

    return ws._now()


def _clean(text: str | None, *, what: str, minimum: int = 1) -> str:
    cleaned = (text or "").strip()
    if len(" ".join(cleaned.split())) < minimum:
        raise HTTPException(status_code=422, detail=what)
    if len(cleaned) > TEXT_MAX:
        raise HTTPException(status_code=422, detail=f"Keep it under {TEXT_MAX} characters")
    return cleaned


def trip_dates(req: TravelRequest, legs: list | None = None) -> list[date]:
    """The trip's live legs' dates (its own columns when it has no leg rows)."""
    rows = req.legs if legs is None else legs
    dates = [leg.travel_date for leg in rows or [] if getattr(leg, "travel_date", None)]
    if dates:
        return dates
    return [d for d in (req.travel_date, req.return_date) if d]


def why_no_issue(req: TravelRequest, today: date, legs: list | None = None) -> str | None:
    """Why the traveller can't report an issue on this trip now (None when they can). A live issue
    is checked apart."""
    return why_no_issue_on(req.status, trip_dates(req, legs), today)


def why_no_issue_on(status, dates: list[date], today: date) -> str | None:
    """why_no_issue from the trip's status and leg dates (lists of trips load them in one query)."""
    from app.services.travel_change_service import CHANGEABLE_STATUSES

    if getattr(status, "value", status) not in CHANGEABLE_STATUSES:
        return "Only an approved or booked trip can have an issue reported."
    if not dates or min(dates) >= today:
        return "Nothing on this trip has been travelled yet: request a change instead."
    last = max(dates)
    if today > last + timedelta(days=ISSUE_DAYS_AFTER_TRIP):
        return f"This trip ended on {format_date(last)}, more than {ISSUE_DAYS_AFTER_TRIP} days ago."
    return None


def issue_brief(issue: TripIssue | None) -> dict | None:
    if issue is None:
        return None
    return {
        "id": issue.id,
        "status": issue.status,
        "description": issue.description,
        "admin_note": issue.admin_note,
        "created_at": issue.created_at,
        "handled_at": issue.handled_at,
        "change_id": issue.change_id,
    }


async def latest_issues_for(trip_ids, db: AsyncSession) -> dict[int, TripIssue]:
    """Each trip's newest issue (any status), in one query."""
    ids = list({int(i) for i in trip_ids or []})
    if not ids:
        return {}
    newest = (
        select(func.max(TripIssue.id)).where(TripIssue.travel_request_id.in_(ids)).group_by(TripIssue.travel_request_id)
    )
    rows = (await db.execute(select(TripIssue).where(TripIssue.id.in_(newest)))).scalars().all()
    return {row.travel_request_id: row for row in rows}


async def trip_date_ranges(trip_ids, db: AsyncSession) -> dict[int, list[date]]:
    """Each trip's first and last leg dates from its leg rows, in one query (lists, for trip_dates)."""
    ids = list({int(i) for i in trip_ids or []})
    if not ids:
        return {}
    rows = await db.execute(
        select(
            TravelRequestLeg.travel_request_id,
            func.min(TravelRequestLeg.travel_date),
            func.max(TravelRequestLeg.travel_date),
        )
        .where(TravelRequestLeg.travel_request_id.in_(ids))
        .group_by(TravelRequestLeg.travel_request_id)
    )
    return {trip_id: [d for d in (first, last) if d] for trip_id, first, last in rows.all()}


async def live_issue_for(trip_id: int, db: AsyncSession, *, lock: bool = False) -> TripIssue | None:
    query = select(TripIssue).where(
        TripIssue.travel_request_id == trip_id, TripIssue.status.in_(LIVE_ISSUE_STATUSES)
    ).order_by(TripIssue.id.desc())
    if lock:
        query = query.with_for_update()
    return (await db.execute(query)).scalars().first()


async def reopened_issue_for(trip_id: int, db: AsyncSession) -> TripIssue | None:
    issue = await live_issue_for(trip_id, db)
    return issue if issue is not None and issue.status == TripIssueStatus.REOPENED.value else None


async def it_admin_ids(db: AsyncSession, *, besides: int | None = None) -> list[int]:
    """Everyone active whose role can edit requests (IT Admin by default)."""
    from app.services.admin_edit_service import EDIT_PERMISSION
    from app.services.permission_config_service import get_effective_permission_matrix

    matrix = await get_effective_permission_matrix(db)
    roles = [role for role, perms in matrix.items() if EDIT_PERMISSION in perms]
    if not roles:
        return []
    ids = (
        await db.execute(select(User.id).where(User.role.in_(roles), User.is_active.is_(True)).order_by(User.id))
    ).scalars().all()
    return [uid for uid in ids if uid != besides]


async def count_open_issues(db: AsyncSession) -> int:
    return int(
        (
            await db.execute(select(func.count(TripIssue.id)).where(TripIssue.status == TripIssueStatus.OPEN.value))
        ).scalar()
        or 0
    )


async def _name(user_id: int, db: AsyncSession) -> str:
    user = await db.get(User, user_id)
    return (user.full_name or user.email) if user else "The traveller"


async def raise_issue(trip_id: int, user_id: int, description: str | None, db: AsyncSession) -> TripIssue:
    from app.services.travel_change_service import load_trip, open_change_for

    description = _clean(
        description, what=f"Say what went wrong (at least {DESCRIPTION_MIN} characters)", minimum=DESCRIPTION_MIN
    )
    req = await load_trip(trip_id, db, lock=True)
    if req is None or req.employee_user_id != user_id:
        raise HTTPException(status_code=404, detail="Travel request not found")
    why_not = why_no_issue(req, _today())
    if why_not:
        raise HTTPException(status_code=409, detail=why_not)
    if await live_issue_for(req.id, db) is not None:
        raise HTTPException(status_code=409, detail="You've already reported an issue on this trip: IT Admin is on it.")
    if (change := await open_change_for(req.id, db)) is not None:
        raise HTTPException(
            status_code=409, detail=f"{change.reference} is waiting for approval: wait for it to be decided first."
        )
    issue = TripIssue(travel_request_id=req.id, raised_by_user_id=user_id, description=description)
    db.add(issue)
    await db.flush()
    ref = travel_ref(req)
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="issue_reported",
        actor_id=user_id,
        old=None,
        new={"issue_id": issue.id, "description": description},
        db=db,
    )
    name = await _name(req.employee_user_id, db)
    for admin_id in await it_admin_ids(db, besides=req.employee_user_id):
        await create_notification(
            user_id=admin_id,
            title=f"Issue reported: {ref}",
            body=f"{name} reported an issue with this trip. Reopen it for them to request a change, or close it "
            f"with a reply. Remarks: {description}",
            link=ADMIN_LINK,
            category=ACTION_REQUIRED,
            db=db,
        )
    await db.commit()
    await db.refresh(issue)
    return issue


async def _load_for_admin(issue_id: int, actor_id: int, db: AsyncSession) -> tuple[TripIssue, TravelRequest]:
    from app.services.travel_change_service import load_trip

    issue = (await db.execute(select(TripIssue).where(TripIssue.id == issue_id).with_for_update())).scalar_one_or_none()
    if issue is None:
        raise HTTPException(status_code=404, detail="Issue not found")
    req = await load_trip(issue.travel_request_id, db)
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if req.employee_user_id == actor_id:
        raise HTTPException(
            status_code=403, detail="You can't handle an issue on your own trip — another IT admin has to."
        )
    return issue, req


async def reopen_issue(issue_id: int, actor_id: int, note: str | None, db: AsyncSession) -> TripIssue:
    issue, req = await _load_for_admin(issue_id, actor_id, db)
    if issue.status != TripIssueStatus.OPEN.value:
        raise HTTPException(status_code=409, detail="This issue has already been handled.")
    note = (note or "").strip() or None
    if note and len(note) > TEXT_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the note under {TEXT_MAX} characters")
    issue.status = TripIssueStatus.REOPENED.value
    issue.admin_note = note
    issue.handled_by_user_id = actor_id
    issue.handled_at = _now()
    ref = travel_ref(req)
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="issue_reopened",
        actor_id=actor_id,
        old={"issue_id": issue.id, "status": TripIssueStatus.OPEN.value},
        new={"issue_id": issue.id, "status": issue.status, "note": note},
        db=db,
    )
    await create_notification(
        user_id=req.employee_user_id,
        title=f"{ref} is open for your change",
        body="IT Admin looked at the issue you reported and reopened this trip. Request your change now (legs "
        "you've already travelled can change too); it goes through the usual approvals."
        + (f" Remarks: {note}" if note else ""),
        link=TRAVELLER_LINK,
        category=ACTION_REQUIRED,
        db=db,
    )
    await db.commit()
    await db.refresh(issue)
    return issue


async def close_issue(issue_id: int, actor_id: int, reply: str | None, db: AsyncSession) -> TripIssue:
    issue, req = await _load_for_admin(issue_id, actor_id, db)
    if issue.status not in LIVE_ISSUE_STATUSES:
        raise HTTPException(status_code=409, detail="This issue has already been handled.")
    reply = _clean(reply, what="Write a reply for the traveller")
    before = issue.status
    issue.status = TripIssueStatus.CLOSED.value
    issue.admin_note = reply
    issue.handled_by_user_id = actor_id
    issue.handled_at = _now()
    ref = travel_ref(req)
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="issue_closed",
        actor_id=actor_id,
        old={"issue_id": issue.id, "status": before},
        new={"issue_id": issue.id, "status": issue.status, "reply": reply},
        db=db,
    )
    await create_notification(
        user_id=req.employee_user_id,
        title=f"IT Admin replied to your issue on {ref}",
        body=f"IT Admin closed the issue you reported on this trip. Remarks: {reply}",
        link=TRAVELLER_LINK,
        category=CLAIM_UPDATE,
        db=db,
    )
    await db.commit()
    await db.refresh(issue)
    return issue


async def change_sent(trip_id: int, change_id: int, db: AsyncSession) -> None:
    """The traveller sent the change a reopened trip allowed: the issue is used. Doesn't commit."""
    issue = await reopened_issue_for(trip_id, db)
    if issue is not None:
        issue.status = TripIssueStatus.CHANGE_REQUESTED.value
        issue.change_id = change_id


async def change_withdrawn(change_id: int, db: AsyncSession) -> None:
    """That change was withdrawn before it was decided: nothing happened, so the trip is open for
    a change again. Doesn't commit."""
    issue = (
        await db.execute(
            select(TripIssue).where(
                TripIssue.change_id == change_id, TripIssue.status == TripIssueStatus.CHANGE_REQUESTED.value
            )
        )
    ).scalars().first()
    if issue is not None:
        issue.status = TripIssueStatus.REOPENED.value
