"""Deleting a travel request for good — the "delete_travel_requests" permission (IT Admin by default).

For mistakes: a duplicate, a test entry, a trip raised for the wrong person. Any status — waiting on
approval, with the Travel Desk or the travel agent, booked, rejected or cancelled. A trip that's
really been called off is cancelled by the Travel Desk instead (travel_request_service
.cancel_booked_trip), which keeps it on record.

Removed with no trace, like a deleted claim (claim_deletion_service): the request, its legs,
approval steps, exception requests (with their approvals and per-item decisions), tickets, booked
trips, supporting documents, the travel agents' booking links, the admin ↔ agent conversation (its
messages, files and anything shared with the traveller), every in-app notification about it, and
every audit-log entry about it. Its files are deleted from storage too, except the traveller's ID
copy, which is kept per person and reused on their later requests.

Never: your own request (another IT admin has to), or one whose booked trip is on a claim — any
claim, even a rejected one; delete that first. A reason is required.

Nobody is emailed (the user's rule): the agent's and the admins' links simply stop working. The
traveller gets an in-app notification with the reason, and the audit log keeps one line, "Deleted a
travel request", by whom and why, with nothing about the request itself — the chain is re-linked
around the erased entries (claim_deletion_service.erase_audit_entries), so it still reads intact.
"""

import logging
import re

from fastapi import HTTPException, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import storage as file_storage
from app.core.references import trip_ref
from app.core.timezone import format_date
from app.models.claim_workflow import (
    ExceptionApproval,
    ExceptionItemDecision,
    ExceptionRequest,
    ExceptionRequestItem,
    Notification,
    NotificationCategory,
)
from app.models.employee import AuditChainHead
from app.models.reimbursement import ClaimDraft, ClaimTrip
from app.models.travel_booking import LocalConveyanceClaim, TravelTrip
from app.models.travel_request import (
    TravelAdminLink,
    TravelAgentLink,
    TravelAgentMessage,
    TravelAgentMessageFile,
    TravelRequest,
    TravelRequestApprovalStage,
    TravelRequestLeg,
    TravelRequestSupportingDocument,
    TravelRequestTicket,
    TravelTravellerShare,
)
from app.services.audit_service import log_event
from app.services.claim_deletion_service import erase_audit_entries
from app.services.notification_service import create_notification

logger = logging.getLogger(__name__)

DELETE_PERMISSION = "delete_travel_requests"
REASON_MAX = 500
# The one line left in the audit log: about "a deleted travel request", not any one in particular.
DELETED_ENTITY_ID = "deleted"
DELETED_ACTION = "travel_request_deleted"


def reference_for(request_id: int, saved: str | None = None) -> str:
    """The trip's number: its saved SIL-TR-102-007, or TR-0012 from the id for one raised before."""
    return trip_ref(request_id, saved)


def clean_reason(reason: str | None) -> str:
    text = " ".join((reason or "").split())
    if not text:
        raise HTTPException(status_code=422, detail="Say why the travel request is being deleted")
    if len(text) > REASON_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the reason under {REASON_MAX} characters")
    return text


def check_deletable(req: TravelRequest | None, actor_id: int) -> TravelRequest:
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Travel request not found")
    if req.employee_user_id == actor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can't delete your own travel request — another IT admin has to.",
        )
    return req


# ------------------------------------------------------------------ what's "about" the request


def _mentions(text: str | None, reference: str) -> bool:
    """The request's number in some text — TR-0012, but not TR-00123."""
    return bool(text and re.search(re.escape(reference) + r"(?!\d)", text))


def _link_points_at(link: str | None, request_id: int) -> bool:
    """A notification link that opens this request: /travel-desk?view=all&open=12,
    /travel-requests?upload=12 ..."""
    return bool(link and re.search(rf"[?&](?:open|upload|request|id)={request_id}(?!\d)", link))


def notification_is_about(
    link: str | None, title: str | None, body: str | None, request_id: int, saved: str | None = None
) -> bool:
    reference = reference_for(request_id, saved)
    return _link_points_at(link, request_id) or _mentions(title, reference) or _mentions(body, reference)


def _value_mentions(value, request_id: int, reference: str) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "travel_request_id" and str(item) == str(request_id):
                return True
            if _value_mentions(item, request_id, reference):
                return True
        return False
    if isinstance(value, list):
        return any(_value_mentions(item, request_id, reference) for item in value)
    return isinstance(value, str) and _mentions(value, reference)


def audit_entry_is_about(entry, request_id: int, exception_ids: set[int], saved: str | None = None) -> bool:
    """An entry about the request itself, one of its exception requests, or that names it in its
    recorded values."""
    if entry.entity_type == "travel_request" and entry.entity_id == str(request_id):
        return True
    if entry.entity_type == "exception_request" and entry.entity_id in {str(i) for i in exception_ids}:
        return True
    reference = reference_for(request_id, saved)
    return _value_mentions(entry.old_value, request_id, reference) or _value_mentions(
        entry.new_value, request_id, reference
    )


# ------------------------------------------------------------------------------- deleting


async def _ids(db: AsyncSession, column, *where) -> list[int]:
    return list((await db.execute(select(column).where(*where))).scalars().all())


async def _paths(db: AsyncSession, column, *where) -> list[str]:
    return [p for p in (await db.execute(select(column).where(*where))).scalars().all() if p]


async def _refuse_if_claimed(req: TravelRequest, trip_ids: list[int], db: AsyncSession) -> None:
    """A booked trip on any claim — a rejected one too, its link is still there — keeps the request."""
    if not trip_ids:
        return
    claim = (
        await db.execute(
            select(ClaimDraft.claim_reference, ClaimDraft.id)
            .join(ClaimTrip, ClaimTrip.claim_id == ClaimDraft.id)
            .where(ClaimTrip.trip_id.in_(trip_ids))
            .limit(1)
        )
    ).first()
    if claim is not None:
        name = claim.claim_reference or f"claim #{claim.id}"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{reference_for(req.id, getattr(req, 'reference', None))} is on {name} — delete that claim first.",
        )
    if await db.scalar(select(LocalConveyanceClaim.id).where(LocalConveyanceClaim.trip_id.in_(trip_ids)).limit(1)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{reference_for(req.id, getattr(req, 'reference', None))} has a local conveyance claim on it, "
                "so it can't be deleted."
            ),
        )


async def delete_travel_request_for_good(request_id: int, reason: str | None, actor_id: int, db: AsyncSession) -> None:
    from app.services.travel_request_service import _trip_route_and_dates

    reason = clean_reason(reason)
    # Hold the audit chain first: no entry can be added (and linked to one about to be erased)
    # until this is done.
    head = (
        await db.execute(
            select(AuditChainHead)
            .where(AuditChainHead.id == 1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    req = check_deletable(
        (
            await db.execute(
                select(TravelRequest)
                .options(selectinload(TravelRequest.legs))
                .where(TravelRequest.id == request_id)
                .with_for_update()
            )
        ).scalar_one_or_none(),
        actor_id,
    )
    trip_ids = await _ids(db, TravelTrip.id, TravelTrip.travel_request_id == req.id)
    await _refuse_if_claimed(req, trip_ids, db)

    saved = getattr(req, "reference", None)
    reference = reference_for(req.id, saved)
    employee_user_id = req.employee_user_id
    from_city, to_city, start, _end = _trip_route_and_dates(req)
    what = f"{from_city or ''} → {to_city or ''}".strip(" →")
    created_at = req.requested_at
    exception_ids = set(await _ids(db, ExceptionRequest.id, ExceptionRequest.travel_request_id == req.id))
    message_ids = await _ids(db, TravelAgentMessage.id, TravelAgentMessage.travel_request_id == req.id)

    # Files go once everything else is gone and saved (below), so a failure here loses nothing.
    files = [
        *await _paths(db, TravelRequestTicket.storage_path, TravelRequestTicket.travel_request_id == req.id),
        *await _paths(
            db,
            TravelRequestSupportingDocument.storage_path,
            TravelRequestSupportingDocument.travel_request_id == req.id,
        ),
        *(await _paths(db, TravelTrip.boarding_pass_path, TravelTrip.id.in_(trip_ids)) if trip_ids else []),
        *(
            await _paths(db, TravelAgentMessageFile.storage_path, TravelAgentMessageFile.message_id.in_(message_ids))
            if message_ids
            else []
        ),
    ]

    # IT admins' edits of it (admin_edit_service) and their proofs.
    from app.services.admin_edit_service import TRAVEL, erase_edits

    files += await erase_edits(TRAVEL, req.id, db)

    # The request and everything hanging off it, children first (most have no ON DELETE CASCADE).
    await db.execute(delete(TravelTravellerShare).where(TravelTravellerShare.travel_request_id == req.id))
    if message_ids:
        await db.execute(delete(TravelAgentMessageFile).where(TravelAgentMessageFile.message_id.in_(message_ids)))
        await db.execute(
            update(TravelAgentMessage).where(TravelAgentMessage.id.in_(message_ids)).values(reply_to_id=None)
        )
        await db.execute(delete(TravelAgentMessage).where(TravelAgentMessage.id.in_(message_ids)))
    await db.execute(delete(TravelAdminLink).where(TravelAdminLink.travel_request_id == req.id))
    await db.execute(delete(TravelAgentLink).where(TravelAgentLink.travel_request_id == req.id))
    if exception_ids:
        approval_ids = select(ExceptionApproval.id).where(ExceptionApproval.exception_request_id.in_(exception_ids))
        item_ids = select(ExceptionRequestItem.id).where(ExceptionRequestItem.exception_request_id.in_(exception_ids))
        await db.execute(
            delete(ExceptionItemDecision).where(
                or_(
                    ExceptionItemDecision.exception_approval_id.in_(approval_ids),
                    ExceptionItemDecision.item_id.in_(item_ids),
                )
            )
        )
        for model in (ExceptionApproval, ExceptionRequestItem):
            await db.execute(delete(model).where(model.exception_request_id.in_(exception_ids)))
        await db.execute(delete(ExceptionRequest).where(ExceptionRequest.id.in_(exception_ids)))
    await db.execute(delete(TravelRequestTicket).where(TravelRequestTicket.travel_request_id == req.id))
    if trip_ids:
        await db.execute(delete(TravelTrip).where(TravelTrip.id.in_(trip_ids)))
    for model in (TravelRequestSupportingDocument, TravelRequestApprovalStage, TravelRequestLeg):
        await db.execute(delete(model).where(model.travel_request_id == req.id))
    # Its changes and their steps (their exceptions went with the trip's, above).
    from app.models.travel_change import TravelChangeApprovalStage, TravelRequestChange

    change_ids = await _ids(db, TravelRequestChange.id, TravelRequestChange.travel_request_id == req.id)
    if change_ids:
        await db.execute(delete(TravelChangeApprovalStage).where(TravelChangeApprovalStage.change_id.in_(change_ids)))
        await db.execute(delete(TravelRequestChange).where(TravelRequestChange.id.in_(change_ids)))

    # Every in-app notification about it, whoever it was for.
    found = (
        await db.execute(
            select(Notification).where(
                or_(
                    Notification.title.like(f"%{reference}%"),
                    Notification.body.like(f"%{reference}%"),
                    Notification.link.like(f"%={req.id}%"),
                )
            )
        )
    ).scalars().all()
    about = [n.sqlid for n in found if notification_is_about(n.link, n.title, n.body, req.id, saved)]
    if about:
        await db.execute(delete(Notification).where(Notification.sqlid.in_(about)))

    await erase_audit_entries(
        created_at, lambda row: audit_entry_is_about(row, req.id, exception_ids, saved), head, db
    )
    await db.execute(delete(TravelRequest).where(TravelRequest.id == req.id))
    db.expunge(req)
    await db.flush()

    await log_event(
        entity_type="travel_request",
        entity_id=DELETED_ENTITY_ID,
        action=DELETED_ACTION,
        actor_id=actor_id,
        old=None,
        new={"reason": reason},
        db=db,
    )
    when = f" on {format_date(start)}" if start else ""
    await create_notification(
        user_id=employee_user_id,
        title="Your travel request was deleted",
        body=f"{reference}{f' ({what})' if what else ''}{when} was deleted by an IT admin. "
        f"Reason: {reason.rstrip('.')}.",
        link=None,
        category=NotificationCategory.SYSTEM.value,
        db=db,
        send_email=False,
    )
    await db.commit()

    for path in dict.fromkeys(files):
        try:
            await file_storage.delete(path)
        except Exception as e:  # noqa: BLE001 — a leftover file never undoes the deletion
            logger.warning("Couldn't delete %s's file %s: %s", reference, path, e)
