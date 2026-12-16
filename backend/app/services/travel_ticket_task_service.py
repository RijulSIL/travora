"""Finishing the ticket tasks an approved trip change leaves (travel_change_apply makes them): an
old ticket to CANCEL, or to RESCHEDULE onto the leg's new route or date.

Who finishes one:
- a company-booked ticket: the agent of its mode, from their link (resolve_agent_link stays open
  while they have one), or the Travel Desk for them (bus tickets, or when no agent email is set);
- a self-booked ticket: the traveller.

What each needs:
- cancel: the charges (required, ₹0 allowed). The leg's booked trip is already cancelled (it went
  when the change was made); the charges go on it. A traveller who paid charges adds the receipt.
- reschedule: whether it was rescheduled with the same airline/railway/operator or cancelled and
  booked again, the new ticket (as any ticket upload: PNR, provider, fare), and the charges. The new
  ticket takes the old one's place on the leg — the same ticket row and booked trip, so claims stay
  linked (the old ticket is kept on the task). The leg counts as booked again from then on.

The traveller and the HRBPs are told in Travora when a company ticket is cancelled or rescheduled;
the rescheduled ticket itself is emailed to the traveller as any new ticket is
(ticket_upload_email). A traveller can put their charges' receipt and their new ticket in Upload
Invoice, ready for their travel claim.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.config import settings
from app.core.references import travel_ref
from app.core.timezone import now_ist
from app.models.auth import Role, User
from app.models.travel_booking import TravelMode, TravelTrip, TripStatus
from app.models.travel_change import (
    OUTCOME_CANCELLED,
    OUTCOME_REBOOKED,
    OUTCOME_RESCHEDULED,
    TASK_CANCEL,
    TASK_RESCHEDULE,
    TicketTaskStatus,
    TravelTicketTask,
)
from app.models.travel_request import TravelRequest

logger = logging.getLogger(__name__)

COMPANY, SELF = "COMPANY", "SELF"
OPEN = TicketTaskStatus.OPEN.value
DONE = TicketTaskStatus.DONE.value
VOID = TicketTaskStatus.VOID.value
MAX_CHARGES = Decimal("10000000")
_FARE_CATEGORIES = {"FLIGHT": "Air Travel", "TRAIN": "Train Travel", "BUS": "Bus Travel"}
_PROVIDER_WORDS = {"FLIGHT": "airline", "TRAIN": "railway", "BUS": "bus operator"}


def _now():
    return now_ist().replace(tzinfo=None)


def _day(value) -> date | None:
    if value is None or isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------- reading


def loaded_tasks(req) -> list[TravelTicketTask]:
    """req.ticket_tasks when it's loaded (it loads with the trip); [] for a trip just made in this
    session (it has none) — never a lazy load, which an async session can't do."""
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy.exc import NoInspectionAvailable

    try:
        state = sa_inspect(req)
    except NoInspectionAvailable:  # a plain object standing in for a trip
        return list(getattr(req, "ticket_tasks", None) or [])
    if "ticket_tasks" in state.unloaded:
        return []
    return list(req.ticket_tasks or [])


def open_tasks(req, *, booker: str | None = None, mode: str | None = None) -> list[TravelTicketTask]:
    """The trip's OPEN tasks (req.ticket_tasks), optionally only one booker's (COMPANY / SELF) or
    one mode's (FLIGHT / TRAIN / BUS; the legacy "ALL" link mode matches every company task)."""
    out = []
    for task in loaded_tasks(req):
        if task.status != OPEN:
            continue
        if booker and task.booker != booker:
            continue
        if mode and mode != "ALL" and task.mode != mode:
            continue
        out.append(task)
    return out


def agent_tasks(req, mode: str) -> list[TravelTicketTask]:
    """The company tickets an agent's link has to cancel or reschedule."""
    return open_tasks(req, booker=COMPANY, mode=mode)


def _ticket_out(snapshot: dict | None) -> dict | None:
    """The old ticket as screens may show it: never its file's place in storage."""
    if not snapshot:
        return None
    return {
        "pnr": snapshot.get("pnr"),
        "provider": snapshot.get("provider"),
        "amount": snapshot.get("amount"),
        "travel_class": snapshot.get("travel_class"),
        "filename": snapshot.get("filename"),
    }


def _leg_out(leg: dict | None) -> dict | None:
    if not leg:
        return None
    return {
        key: leg.get(key)
        for key in ("seq", "mode", "from_city", "to_city", "travel_date", "label", "booked_by", "pick")
        if key in leg
    }


def done_by_label(task: TravelTicketTask, employee_user_id: int | None) -> str | None:
    if task.status != DONE:
        return None
    if task.done_by_agent_email:
        return "Travel agent"
    if task.done_by_user_id is not None and task.done_by_user_id == employee_user_id:
        return "Traveller"
    return "Travel Desk"


def task_out(task: TravelTicketTask, employee_user_id: int | None = None) -> dict:
    """One task for any screen that shows the trip (and the agent's page, for their own)."""
    old = task.old_leg or {}
    return {
        "id": task.id,
        "change_id": task.change_id,
        "change_reference": old.get("change_reference"),
        "leg_sequence": task.leg_sequence,
        "kind": task.kind,
        "mode": task.mode,
        "booker": task.booker,
        "status": task.status,
        "old_leg": _leg_out(old),
        "old_ticket": _ticket_out(old.get("ticket")),
        "new_leg": _leg_out(task.new_leg),
        "outcome": task.outcome,
        "charges": str(task.charges) if task.charges is not None else None,
        "has_receipt": bool(task.receipt_path),
        "receipt_filename": task.receipt_filename,
        "done_at": task.done_at,
        "done_by": done_by_label(task, employee_user_id),
        "note": task.note,
        "created_at": task.created_at,
    }


def tasks_out(req) -> list[dict]:
    """Every task of the trip, oldest first."""
    return [task_out(t, req.employee_user_id) for t in loaded_tasks(req)]


# ---------------------------------------------------------------- checking what's sent


def parse_charges(value: object) -> Decimal:
    """Charges in rupees: required (₹0 when there were none), never negative."""
    text = str(value if value is not None else "").replace(",", "").replace("₹", "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Enter the charges in rupees (0 if there were none)")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite():
        raise HTTPException(status_code=422, detail="Enter the charges as an amount in rupees")
    if amount < 0:
        raise HTTPException(status_code=422, detail="The charges can't be less than ₹0")
    if amount >= MAX_CHARGES:
        raise HTTPException(status_code=422, detail="Those charges are too large — check them")
    return amount.quantize(Decimal("0.01"))


def _pnr_key(value: object) -> str:
    return re.sub(r"[\s\-/]", "", str(value or "")).upper()


def outcome_from_pnr(old_pnr: object, new_pnr: object) -> str:
    """How a ticket was rescheduled, from its booking reference — nobody is asked: the same PNR is
    the booking moved (RESCHEDULED); a new one, the old ticket cancelled and another booked
    (REBOOKED — always so for a train, whose e-ticket can't move to another date). An old ticket
    with no PNR on record counts as moved."""
    old, new = _pnr_key(old_pnr), _pnr_key(new_pnr)
    return OUTCOME_REBOOKED if old and new and old != new else OUTCOME_RESCHEDULED


def _clean_note(value: object) -> str | None:
    text = str(value or "").strip()
    return text[:1000] or None


async def load_task(req: TravelRequest, task_id: int, db: AsyncSession, *, kind: str | None = None) -> TravelTicketTask:
    """The trip's task `task_id`, still OPEN (404 when it isn't this trip's; 409 once finished)."""
    task = await db.get(TravelTicketTask, task_id)
    if task is None or task.travel_request_id != req.id:
        raise HTTPException(status_code=404, detail="That ticket change isn't part of this trip")
    if task.status == DONE:
        raise HTTPException(status_code=409, detail="This ticket change is already done")
    if task.status != OPEN:
        raise HTTPException(status_code=409, detail="This ticket change is no longer needed")
    if kind and task.kind != kind:
        raise HTTPException(
            status_code=409,
            detail="This ticket is to be cancelled" if task.kind == TASK_CANCEL else "This ticket is to be rescheduled",
        )
    return task


async def _save_receipt(req: TravelRequest, task: TravelTicketTask, receipt: UploadFile) -> None:
    from app.services.travel_request_service import _validate_ticket_file

    content = await receipt.read()
    content_type = receipt.content_type or "application/octet-stream"
    digest, suffix = _validate_ticket_file(receipt.filename or "receipt.pdf", content_type, content, kind="Receipt")
    path = Path(settings.travel_ticket_storage_dir) / str(req.id) / "receipts" / f"{digest}{suffix}"
    await file_storage.save(path, content, content_type)
    task.receipt_path = str(path)
    task.receipt_filename = (receipt.filename or f"receipt{suffix}")[:255]
    task.receipt_content_type = content_type[:128]


def _finish(task: TravelTicketTask, *, outcome: str, charges: Decimal, user_id: int | None,
            agent_email: str | None, note: str | None) -> None:
    task.status = DONE
    task.outcome = outcome
    task.charges = charges
    task.done_at = _now()
    task.done_by_user_id = user_id
    task.done_by_agent_email = (agent_email or None) and agent_email[:255]
    task.note = note


async def _add_charges_to_trip(task: TravelTicketTask, charges: Decimal, db: AsyncSession) -> TravelTrip | None:
    """The charges go on the leg's booked trip (what the travel spend reports add up)."""
    if task.travel_trip_id is None:
        return None
    trip = await db.get(TravelTrip, task.travel_trip_id)
    if trip is not None:
        trip.cancellation_charges = (trip.cancellation_charges or Decimal("0.00")) + charges
    return trip


def _rupees(amount: Decimal | None) -> str:
    return f"₹{Decimal(amount or 0):,.2f}"


def _what(task: TravelTicketTask) -> str:
    old = task.old_leg or {}
    pnr = (old.get("ticket") or {}).get("pnr")
    return f"{old.get('label') or 'the ticket'}" + (f" (PNR {pnr})" if pnr else "")


async def _tell(req: TravelRequest, task: TravelTicketTask, title: str, body: str, db: AsyncSession, *,
                traveller: bool) -> None:
    """In Travora only: the HRBPs, and the traveller when someone else did it."""
    from app.services.notification_service import create_notification

    if traveller:
        await create_notification(
            user_id=req.employee_user_id, title=title, body=body, link="/travel-requests",
            category="CLAIM_UPDATE", db=db, send_email=False,
        )
    hrbps = (
        await db.execute(select(User.id).where(User.role == Role.HRBP_HR, User.is_active.is_(True)))
    ).scalars().all()
    for hrbp_id in hrbps:
        await create_notification(
            user_id=hrbp_id, title=title, body=body, link=f"/travel-desk?view=all&open={req.id}",
            category="CLAIM_UPDATE", db=db, send_email=False,
        )


async def _email_admins(task_id: int, db: AsyncSession) -> None:
    """Every admin is emailed each cancelled or rescheduled ticket, with its charges (after the
    commit; a failure is logged, never raised)."""
    from app.services.admin_travel_email import email_admins_ticket_change

    await email_admins_ticket_change(task_id, db)


def _by_whom(task: TravelTicketTask) -> str:
    if task.booker == SELF:
        return "The traveller"
    if task.done_by_agent_email:
        return f"The {_mode_word(task.mode)} agent"
    return "The Travel Desk"


def _mode_word(mode: str | None) -> str:
    return {"FLIGHT": "flight", "TRAIN": "train", "BUS": "bus"}.get((mode or "").upper(), "travel")


# ---------------------------------------------------------------- cancel


async def cancel_ticket(
    *,
    req: TravelRequest,
    task: TravelTicketTask,
    charges: object,
    user_id: int | None,
    agent_email: str | None = None,
    receipt: UploadFile | None = None,
    note: object = None,
    db: AsyncSession,
) -> TravelTicketTask:
    """Marks the old ticket cancelled with its charges. Commits. A traveller's charges above ₹0 need
    the receipt."""
    from app.services.audit_service import log_event

    if task.kind != TASK_CANCEL:
        raise HTTPException(status_code=409, detail="This ticket is to be rescheduled, not cancelled")
    amount = parse_charges(charges)
    has_receipt = receipt is not None and bool(getattr(receipt, "filename", None))
    if task.booker == SELF and amount > 0 and not has_receipt:
        raise HTTPException(status_code=422, detail="Attach the receipt for the cancellation charges")
    if has_receipt:
        await _save_receipt(req, task, receipt)
    _finish(task, outcome=OUTCOME_CANCELLED, charges=amount, user_id=user_id, agent_email=agent_email,
            note=_clean_note(note))
    trip = await _add_charges_to_trip(task, amount, db)
    if trip is not None and trip.status != TripStatus.CANCELLED:
        trip.status = TripStatus.CANCELLED
        trip.cancelled_at = task.done_at
        trip.cancellation_reason = trip.cancellation_reason or "Removed from the trip by a change"
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="ticket_cancelled",
        actor_id=user_id,
        old=None,
        new={
            "task_id": task.id,
            "change": (task.old_leg or {}).get("change_reference"),
            "leg": (task.old_leg or {}).get("label"),
            "pnr": ((task.old_leg or {}).get("ticket") or {}).get("pnr"),
            "charges": str(amount),
            "by_agent": task.done_by_agent_email,
        },
        db=db,
    )
    ref = travel_ref(req)
    await _tell(
        req, task, f"Ticket cancelled: {ref}",
        f"{_by_whom(task)} cancelled {_what(task)}. Charges: {_rupees(amount)}.", db,
        traveller=task.booker != SELF,
    )
    await db.commit()
    await _email_admins(task.id, db)
    await db.refresh(task)
    return task


# ---------------------------------------------------------------- reschedule (company ticket)


def _ticket_payload(payload: dict) -> dict:
    from app.services.travel_request_service import parse_ticket_amount

    parse_ticket_amount(payload.get("ticket_amount"))
    missing = [
        name
        for key, name in (("pnr_or_booking_ref", "PNR / booking reference"), ("provider", "provider"))
        if not str(payload.get(key) or "").strip()
    ]
    if missing:
        raise HTTPException(status_code=422, detail=f"Fill in the {' and '.join(missing)} of the new ticket")
    return payload


async def reschedule_company_ticket(
    *,
    req: TravelRequest,
    task: TravelTicketTask,
    charges: object,
    file: UploadFile,
    payload: dict,
    uploader_user_id: int,
    agent_mode: str | None = None,
    agent_email: str | None = None,
    note: object = None,
    db: AsyncSession,
):
    """The agent's or the Travel Desk's new ticket for a rescheduled company leg: it replaces the old
    one on the leg (upload_ticket_for_request, which commits and emails the traveller the ticket)."""
    from app.services.audit_service import log_event
    from app.services.travel_request_service import upload_ticket_for_request

    if task.kind != TASK_RESCHEDULE:
        raise HTTPException(status_code=409, detail="This ticket is to be cancelled, not rescheduled")
    if task.booker != COMPANY:
        raise HTTPException(status_code=409, detail="The traveller reschedules this ticket themselves")
    amount = parse_charges(charges)
    _ticket_payload(payload)
    old_ticket = (task.old_leg or {}).get("ticket") or {}
    result = outcome_from_pnr(old_ticket.get("pnr"), payload.get("pnr_or_booking_ref"))
    _finish(task, outcome=result, charges=amount, user_id=uploader_user_id if not agent_email else None,
            agent_email=agent_email, note=_clean_note(note))
    if agent_email:
        # The agent has no account: the upload is attributed to whoever sent them the link.
        task.done_by_user_id = None
    await _add_charges_to_trip(task, amount, db)
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="ticket_rescheduled",
        actor_id=None if agent_email else uploader_user_id,
        old={"pnr": old_ticket.get("pnr"), "provider": old_ticket.get("provider"), "amount": old_ticket.get("amount")},
        new={
            "task_id": task.id,
            "change": (task.old_leg or {}).get("change_reference"),
            "leg": (task.new_leg or {}).get("label"),
            "outcome": result,
            "pnr": str(payload.get("pnr_or_booking_ref") or "").strip(),
            "provider": str(payload.get("provider") or "").strip(),
            "amount": str(payload.get("ticket_amount") or ""),
            "charges": str(amount),
            "by_agent": agent_email,
        },
        db=db,
    )
    ref = travel_ref(req)
    how = "rescheduled" if result == OUTCOME_RESCHEDULED else "cancelled and booked again"
    await _tell(
        req, task, f"Ticket rescheduled: {ref}",
        f"{_by_whom(task)} {how} {_what(task)} for {(task.new_leg or {}).get('label') or 'the new date'}. "
        f"Charges: {_rupees(amount)}.",
        # The traveller is told by the upload (with the new ticket attached to their email).
        db, traveller=False,
    )
    task_id = task.id
    result = await upload_ticket_for_request(
        request_id=req.id,
        uploader_user_id=uploader_user_id,
        file=file,
        payload=payload,
        leg_sequence=task.leg_sequence,
        db=db,
        booking_source="agent" if agent_email else None,
        agent_mode=agent_mode,
        agent_email=agent_email,
        rescheduled=True,
    )
    await _email_admins(task_id, db)
    return result


# ---------------------------------------------------------------- the traveller's own tickets


async def _own_trip(request_id: int, user_id: int, db: AsyncSession) -> TravelRequest:
    from sqlalchemy.orm import selectinload

    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None or req.employee_user_id != user_id:
        raise HTTPException(status_code=404, detail="Travel request not found")
    return req


async def _own_task(req: TravelRequest, task_id: int, db: AsyncSession, kind: str | None = None) -> TravelTicketTask:
    task = await load_task(req, task_id, db, kind=kind)
    if task.booker != SELF:
        raise HTTPException(status_code=409, detail="The company books this ticket, so it makes this change")
    return task


def _new_segment(req: TravelRequest, task: TravelTicketTask) -> dict:
    from app.services.travel_request_service import _segments_for_request

    segment = next((s for s in _segments_for_request(req) if s["seq"] == task.leg_sequence), None)
    if segment is None:
        raise HTTPException(status_code=409, detail="That leg is no longer part of the trip")
    return segment


async def read_own_new_ticket(*, request_id: int, user_id: int, task_id: int, file: UploadFile,
                              db: AsyncSession) -> dict:
    """Saves the traveller's new ticket for a leg they're rescheduling and reads it (booking
    reference, who it's with, fare, and a warning if it looks like another leg's) for them to check.
    Nothing changes on the trip until they submit it (reschedule_own_ticket)."""
    from app.services.self_booked_travel_service import _read_ticket, _save_pending

    req = await _own_trip(request_id, user_id, db)
    task = await _own_task(req, task_id, db, kind=TASK_RESCHEDULE)
    segment = _new_segment(req, task)
    content = await file.read()
    stored = await _save_pending(user_id, file.filename, file.content_type, content)
    read, problem = await _read_ticket(content, stored["content_type"], segment)
    return {**stored, "task_id": task.id, "read": read, "read_error": problem}


async def cancel_own_ticket(*, request_id: int, user_id: int, task_id: int, charges: object,
                            receipt: UploadFile | None, claim: bool, db: AsyncSession) -> dict:
    """The traveller cancelled a ticket they booked themselves. With `claim`, the receipt for any
    charges goes in Upload Invoice, ready for their travel claim."""
    req = await _own_trip(request_id, user_id, db)
    task = await _own_task(req, task_id, db, kind=TASK_CANCEL)
    task = await cancel_ticket(req=req, task=task, charges=charges, user_id=user_id, receipt=receipt, db=db)
    invoices = await _claimables(req, task, user_id, db) if claim else []
    return {"task": task_out(task, req.employee_user_id), "invoices": invoices}


async def reschedule_own_ticket(*, request_id: int, user_id: int, task_id: int,
                                charges: object, ticket: dict, receipt: UploadFile | None, claim: bool,
                                db: AsyncSession) -> dict:
    """The traveller's new ticket for a leg they booked themselves (uploaded and read first with
    read_own_new_ticket): it takes the old one's place on the leg — the same ticket and booked trip,
    so claims stay linked. With `claim`, the new ticket and the receipt for any charges go in Upload
    Invoice, ready for their travel claim. Commits."""
    from app.models.travel_request import TravelRequestStatus
    from app.services.audit_service import log_event
    from app.services.self_booked_travel_service import _CONTENT_TYPES, pending_ticket_path
    from app.services.travel_request_service import (
        _compute_booking_status,
        _notify_stakeholders_once_booked,
        _ticket_for_leg,
        parse_ticket_amount,
    )

    req = await _own_trip(request_id, user_id, db)
    task = await _own_task(req, task_id, db, kind=TASK_RESCHEDULE)
    segment = _new_segment(req, task)
    amount = parse_charges(charges)
    ref = str((ticket or {}).get("ref") or "")
    source = pending_ticket_path(user_id, ref)
    content = await file_storage.read(source) if source is not None else None
    if content is None:
        raise HTTPException(status_code=422, detail="Attach the new ticket again — it couldn't be found")
    pnr = str((ticket or {}).get("pnr") or "").strip()
    provider = str((ticket or {}).get("provider") or "").strip()
    if not pnr or not provider:
        missing = " and ".join(
            name for name, value in (("booking reference", pnr), (_PROVIDER_WORDS.get(task.mode, "provider"), provider))
            if not value
        )
        raise HTTPException(status_code=422, detail=f"Fill in the {missing} of the new ticket")
    fare = parse_ticket_amount((ticket or {}).get("amount"))
    result = outcome_from_pnr(((task.old_leg or {}).get("ticket") or {}).get("pnr"), pnr)
    has_receipt = receipt is not None and bool(getattr(receipt, "filename", None))
    if amount > 0 and not has_receipt:
        raise HTTPException(status_code=422, detail="Attach the receipt for the charges")
    if has_receipt:
        await _save_receipt(req, task, receipt)

    # The new ticket in the old one's place (its file kept on the task).
    target = Path(settings.travel_ticket_storage_dir) / str(req.id) / ref
    suffix = Path(ref).suffix
    await file_storage.save(target, content, _CONTENT_TYPES[suffix])
    row = _ticket_for_leg(req, task.leg_sequence)
    if row is None:
        raise HTTPException(status_code=409, detail="This leg's ticket is missing — ask the Travel Desk")
    row.file_sha256 = ref.split(".")[0]
    row.original_filename = str((ticket or {}).get("filename") or f"ticket{suffix}")[:255]
    row.storage_path = str(target)
    row.content_type = _CONTENT_TYPES[suffix]
    row.file_size_bytes = len(content)
    row.pnr_or_booking_ref = pnr[:128]
    row.ticket_amount = fare
    row.external_booking_source = provider[:255]
    row.uploaded_by_user_id = user_id
    row.uploaded_at = now_ist()
    trip = await db.get(TravelTrip, row.travel_trip_id) if row.travel_trip_id else None
    if trip is not None:
        try:
            mode = TravelMode[(segment["mode"] or task.mode or "FLIGHT").upper()]
        except KeyError:
            mode = TravelMode.FLIGHT
        trip.mode = mode
        trip.from_city = segment["from_city"] or trip.from_city
        trip.to_city = segment["to_city"] or trip.to_city
        trip.travel_date = segment["travel_date"] or trip.travel_date
        trip.provider = provider[:64]
        trip.reference_id = pnr[:64]
        trip.amount = fare
        trip.status = TripStatus.CONFIRMED
        trip.boarding_pass_path = str(target).replace("\\", "/") if mode == TravelMode.FLIGHT else None

    _finish(task, outcome=result, charges=amount, user_id=user_id, agent_email=None, note=None)
    await _add_charges_to_trip(task, amount, db)
    was_booked = req.status == TravelRequestStatus.BOOKED.value
    req.status, _pending = _compute_booking_status(req)
    fully_booked = req.status == TravelRequestStatus.BOOKED.value
    old_ticket = (task.old_leg or {}).get("ticket") or {}
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="ticket_rescheduled",
        actor_id=user_id,
        old={"pnr": old_ticket.get("pnr"), "provider": old_ticket.get("provider"), "amount": old_ticket.get("amount")},
        new={
            "task_id": task.id,
            "change": (task.old_leg or {}).get("change_reference"),
            "leg": segment["label"],
            "outcome": result,
            "pnr": pnr,
            "provider": provider,
            "amount": str(fare),
            "charges": str(amount),
        },
        db=db,
    )
    how = "rescheduled" if result == OUTCOME_RESCHEDULED else "cancelled and booked again"
    await _tell(
        req, task, f"Ticket rescheduled: {travel_ref(req)}",
        f"The traveller {how} {_what(task)} for {segment['label']}. Charges: {_rupees(amount)}.",
        db, traveller=False,
    )
    await db.commit()
    await _email_admins(task.id, db)
    if fully_booked and not was_booked:
        await _notify_stakeholders_once_booked(req, db)
        if req.booked_by != SELF:
            from app.services.admin_travel_email import email_admins_trip_booked

            await email_admins_trip_booked(req.id, db)
    await db.refresh(task)
    invoices = await _claimables(req, task, user_id, db, new_ticket=row) if claim else []
    return {"task": task_out(task, req.employee_user_id), "invoices": invoices}


# ---------------------------------------------------------------- the traveller's bills


async def _claimables(req: TravelRequest, task: TravelTicketTask, user_id: int, db: AsyncSession,
                      new_ticket=None) -> list[dict]:
    """Puts the traveller's charges receipt (and their new ticket) in Upload Invoice as reviewed
    travel bills, ready to add to their travel claim. A file already there is left as it is. Never
    raises: the ticket change is saved either way. Returns [{invoice_id, what, status}]."""
    out: list[dict] = []
    old = task.old_leg or {}
    pnr = (old.get("ticket") or {}).get("pnr")
    day = _day((task.new_leg or {}).get("travel_date")) or _day(old.get("travel_date")) or _now().date()
    try:
        if task.charges and task.charges > 0 and task.receipt_path:
            what = f"Cancellation charges – {old.get('label')}" + (f" · PNR {pnr}" if pnr else "")
            receipt_bill = await _bill(
                user_id, task.receipt_path, task.receipt_filename, task.receipt_content_type, task.charges,
                task.mode, vendor=(old.get("ticket") or {}).get("provider") or "", number=pnr or "", day=day,
                what=what, db=db,
            )
            out.append(receipt_bill)
            if receipt_bill.get("invoice_id"):
                task.invoice_id = receipt_bill["invoice_id"]  # which bill this receipt became
        if new_ticket is not None:
            what = f"{_FARE_CATEGORIES.get(task.mode, 'Air Travel')} ticket {(task.new_leg or {}).get('label') or ''}"
            what += f" · PNR {new_ticket.pnr_or_booking_ref}" if new_ticket.pnr_or_booking_ref else ""
            out.append(await _bill(
                user_id, new_ticket.storage_path, new_ticket.original_filename, new_ticket.content_type,
                new_ticket.ticket_amount, task.mode, vendor=new_ticket.external_booking_source or "",
                number=new_ticket.pnr_or_booking_ref or "", day=day, what=what, db=db,
            ))
        await db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Putting the bills of ticket task %s in Upload Invoice failed", task.id)
        await db.rollback()
        out.append({"invoice_id": None, "what": "Your bills", "status": "not_created"})
    return out


async def _bill(user_id: int, path: str, filename: str | None, content_type: str | None, amount, mode: str, *,
                vendor: str, number: str, day: date, what: str, db: AsyncSession) -> dict:
    from app.models.reimbursement import (
        Invoice,
        InvoiceField,
        InvoiceLineItem,
        InvoiceStatus,
        ReimbursementCategory,
    )
    from app.services import reimbursement_service as rs

    content = await file_storage.read(path)
    if content is None:
        return {"invoice_id": None, "what": what, "status": "missing"}
    digest = hashlib.sha256(content).hexdigest()
    existing = await db.scalar(
        select(Invoice.id).where(Invoice.uploader_user_id == user_id, Invoice.file_sha256 == digest)
    )
    if existing:
        return {"invoice_id": existing, "what": what, "status": "already_there"}
    stored = Path(settings.invoice_storage_dir) / str(user_id) / f"{digest}{Path(path).suffix.lower()}"
    await file_storage.save(stored, content, content_type or None)
    now = now_ist()
    invoice = Invoice(
        uploader_user_id=user_id,
        file_sha256=digest,
        original_filename=(filename or Path(path).name)[:255],
        content_type=content_type,
        file_size_bytes=len(content),
        storage_path=str(stored),
        status=InvoiceStatus.REVIEWED,  # the traveller checked every value before sending it
        reimbursement_category=ReimbursementCategory.TRAVEL,
        remarks=what[:1000],
    )
    db.add(invoice)
    await db.flush()
    total = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
    category_name = _FARE_CATEGORIES.get((mode or "").upper(), "Air Travel")
    category = await rs._find_category(category_name, db, travel_date=day)
    values = {
        "vendor_name": vendor,
        "invoice_number": number,
        "invoice_date": day.isoformat(),
        "currency": "INR",
        "grand_total": str(total),
        "total_taxable_value": str(total),
        "cgst": "0.00",
        "sgst": "0.00",
        "igst": "0.00",
        "other_tax": "0.00",
        "payment_mode": "Online",
        "expense_category": category_name,
    }
    for key, value in values.items():
        db.add(InvoiceField(invoice_id=invoice.id, field_key=key, original_value=value, final_value=value,
                            confidence=Decimal("100.00"), confirmed_at=now, confirmed_by=user_id))
    db.add(InvoiceLineItem(
        invoice_id=invoice.id, description=what[:500], quantity=Decimal("1.00"), unit="EA", unit_price=total,
        taxable_value=total, tax_rate=Decimal("0.00"), cgst=Decimal("0.00"), sgst=Decimal("0.00"),
        igst=Decimal("0.00"), total_amount=total, category_id=category.id if category else None,
        category_name=category.name if category else category_name, is_blacklisted=False,
    ))
    await db.flush()
    return {"invoice_id": invoice.id, "what": what, "status": "created"}


# ---------------------------------------------------------------- when the trip goes


def void_open_tasks(req, reason: str) -> int:
    """A trip cancelled by the Travel Desk: its open ticket changes are no longer needed (the desk
    cancels its tickets as a whole). Doesn't commit. Returns how many."""
    tasks = open_tasks(req)
    for task in tasks:
        task.status = VOID
        task.note = reason[:1000]
        task.done_at = _now()
    return len(tasks)


# ---------------------------------------------------------------- the agent's link and the desk


async def _agent_task(token: str, task_id: int, db: AsyncSession, kind: str):
    """A task on this agent's link (their mode's company tickets), through the link's token only."""
    from app.services.travel_request_service import agent_emails, resolve_agent_link

    req, link = await resolve_agent_link(token, db)
    task = await load_task(req, task_id, db, kind=kind)
    if task.booker != COMPANY or (link.mode != "ALL" and task.mode != link.mode):
        raise HTTPException(status_code=404, detail="That ticket change isn't on this link")
    if link.sent_by_user_id is None:
        raise HTTPException(status_code=404, detail="This link is no longer valid")
    address = getattr(link, "agent_email", None) or (await agent_emails(db)).get(task.mode) or "travel agent"
    return req, link, task, address


async def agent_cancel(*, token: str, task_id: int, charges: object, note: object, db: AsyncSession) -> dict:
    req, _link, task, address = await _agent_task(token, task_id, db, TASK_CANCEL)
    task = await cancel_ticket(req=req, task=task, charges=charges, user_id=None, agent_email=address, note=note, db=db)
    return task_out(task)


async def agent_reschedule(*, token: str, task_id: int, charges: object, file: UploadFile,
                           payload: dict, note: object, db: AsyncSession) -> dict:
    req, link, task, address = await _agent_task(token, task_id, db, TASK_RESCHEDULE)
    await reschedule_company_ticket(
        req=req, task=task, charges=charges, file=file, payload=payload,
        uploader_user_id=link.sent_by_user_id, agent_mode=link.mode, agent_email=address, note=note, db=db,
    )
    await db.refresh(task)
    return task_out(task)


async def _desk_task(request_id: int, task_id: int, db: AsyncSession, kind: str):
    from sqlalchemy.orm import selectinload

    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    task = await load_task(req, task_id, db, kind=kind)
    if task.booker != COMPANY:
        raise HTTPException(status_code=409, detail="The traveller booked this ticket, so they change it themselves")
    return req, task


async def desk_cancel(*, request_id: int, task_id: int, user_id: int, charges: object, note: object,
                      db: AsyncSession) -> dict:
    """The Travel Desk marks a company ticket cancelled (a bus ticket, or for the agent)."""
    req, task = await _desk_task(request_id, task_id, db, TASK_CANCEL)
    task = await cancel_ticket(req=req, task=task, charges=charges, user_id=user_id, note=note, db=db)
    return task_out(task, req.employee_user_id)


async def desk_reschedule(*, request_id: int, task_id: int, user_id: int, charges: object,
                          file: UploadFile, payload: dict, note: object, db: AsyncSession):
    """The Travel Desk uploads the new ticket for a rescheduled company leg (a bus ticket, or for the
    agent). Returns (request, ticket, trip) as the desk's own upload does."""
    req, task = await _desk_task(request_id, task_id, db, TASK_RESCHEDULE)
    return await reschedule_company_ticket(
        req=req, task=task, charges=charges, file=file, payload=payload,
        uploader_user_id=user_id, note=note, db=db,
    )
