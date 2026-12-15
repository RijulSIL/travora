"""Legs the employee books themselves (booked_by = SELF on the leg).

Who books is chosen per leg since 14/12/2026 (leg_booking): a trip can be booked wholly by the
employee (the trip's booked_by is SELF), wholly by the company (COMPANY), or some legs each way
(MIXED). The employee books their legs first and raises the request without tickets. It's approved
on the same Travel requests route as any trip (Manager → HRBP → CEO by default, since 08/12/2026;
before, a wholly self-booked trip had a route of its own, which trips already on it still finish).
Once it's fully approved the employee is told to upload a ticket for each leg they're booking.
Each ticket is read with Gemini as it's attached, so its booking reference, airline/railway/
operator and fare fill in; the employee checks every field and then submits them all together.
Each ticket becomes a booked trip (claimable after travel, on the normal travel claim), the trip is
BOOKED once every leg — theirs and the company's — has a ticket, and HRBPs are told the tickets are
in. Their legs never go to the travel agent, and the Travel Desk doesn't upload or replace these
tickets (it can still add additional documents).

Requests raised before 23/11/2026 attached their tickets with the request; those are still booked
straight away on approval.

A ticket is saved before it's submitted (kept per user under its content hash, in a "pending"
folder) and the submission then refers to it by `ref`, the same way as the traveller's ID.
"""

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.config import settings
from app.core.references import travel_ref

BOOKED_BY_COMPANY = "COMPANY"
BOOKED_BY_SELF = "SELF"
BOOKED_BY_MIXED = "MIXED"
_REF = re.compile(r"^[0-9a-f]{64}\.(pdf|jpg|jpeg|png|heic)$")
_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".heic": "image/heic",
}


def _pending_folder(user_id: int) -> Path:
    return Path(settings.travel_ticket_storage_dir) / "pending" / str(user_id)


def pending_ticket_path(user_id: int, ref: str | None) -> Path | None:
    """Where a user's uploaded-but-not-yet-attached ticket with this ref is kept, or None if `ref`
    can't be one of theirs. Whether it's really there: has_pending_ticket."""
    if not ref or not _REF.match(ref):
        return None
    return _pending_folder(user_id) / ref


async def has_pending_ticket(user_id: int, ref: str | None) -> bool:
    path = pending_ticket_path(user_id, ref)
    return path is not None and await file_storage.exists(path)


async def _save_pending(user_id: int, filename: str | None, content_type: str | None, content: bytes) -> dict:
    from app.services.travel_request_service import _validate_ticket_file

    digest, suffix = _validate_ticket_file(
        filename or "ticket.pdf", content_type or "application/octet-stream", content
    )
    ref = f"{digest}{suffix}"
    await file_storage.save(_pending_folder(user_id) / ref, content, _CONTENT_TYPES[suffix])
    return {"ref": ref, "filename": (filename or f"ticket{suffix}")[:255], "content_type": _CONTENT_TYPES[suffix]}


async def store_pending_ticket(user_id: int, file: UploadFile) -> dict:
    """Saves a ticket the employee is about to submit, without reading it."""
    return await _save_pending(user_id, file.filename, file.content_type, await file.read())


def expected_ticket_seqs(trip_type: str, legs: list | None) -> list[int]:
    """The legs that each need a ticket — the same as travel_request_service._segments_for_request:
    one for a one-way trip, onward + return for a round trip, one per leg for multi-city."""
    if trip_type == "MULTI_CITY" and legs:
        return list(range(1, len(legs) + 1))
    if trip_type == "ROUND_TRIP":
        return [1, 2]
    return [1]


def clean_booked_by(value: str | None) -> str:
    booked_by = (value or BOOKED_BY_COMPANY).strip().upper()
    if booked_by not in (BOOKED_BY_COMPANY, BOOKED_BY_SELF):
        raise HTTPException(status_code=422, detail="Choose who is booking the tickets: the company or you")
    return booked_by


async def clean_self_tickets(
    user_id: int,
    trip_type: str,
    legs: list | None,
    tickets: list | None,
    *,
    from_city: str | None = None,
    to_city: str | None = None,
    travel_date=None,
    return_date=None,
    segments: list[dict] | None = None,
) -> list[dict]:
    """Every leg's ticket, checked: the file, its booking reference, who it's with and its fare.
    `segments`: the legs that need one (each {seq, label}) — the employee's own legs still without a
    ticket; left out, every leg of the trip shape given. Problems name the leg by its route and date
    ("Delhi → Goa · 04/12/2026").

    One ticket can cover several legs (shared_ticket: the same file on each). Each of those legs
    carries its share of the fare, and one of them may carry it all (₹0 on the others), but the
    ticket's fare can't be ₹0."""
    from app.services.shared_ticket import parse_leg_fare
    from app.services.travel_request_service import leg_label, parse_ticket_amount

    refs = [str(_field(t, "ref") or "") for t in tickets or []]

    by_seq: dict[int, object] = {}
    for t in tickets or []:
        by_seq[int(_field(t, "seq"))] = t
    cleaned = []
    if segments is not None:
        wanted = [(seg["seq"], seg.get("label") or f"leg {seg['seq']}") for seg in segments]
    else:
        seqs = expected_ticket_seqs(trip_type, legs)
        if trip_type == "MULTI_CITY" and legs:
            names = [
                leg_label(_field(lg, "from_city"), _field(lg, "to_city"), _field(lg, "travel_date")) for lg in legs
            ]
        elif trip_type == "ROUND_TRIP":
            names = [leg_label(from_city, to_city, travel_date), leg_label(to_city, from_city, return_date)]
        else:
            names = [leg_label(from_city, to_city, travel_date)]
        wanted = [(seq, names[seq - 1] if seq - 1 < len(names) else f"leg {seq}") for seq in seqs]
    for seq, leg in wanted:
        t = by_seq.get(seq)
        if t is None or not await has_pending_ticket(user_id, _field(t, "ref")):
            raise HTTPException(status_code=422, detail=f"Attach the ticket for {leg}")
        pnr = " ".join(str(_field(t, "pnr_or_booking_ref") or "").split())
        provider = " ".join(str(_field(t, "provider") or "").split())
        if not pnr or not provider:
            raise HTTPException(
                status_code=422,
                detail=f"Fill in the booking reference and the airline, railway or operator for {leg}",
            )
        ref = str(_field(t, "ref"))
        if refs.count(ref) > 1:
            amount = parse_leg_fare(_field(t, "ticket_amount"), leg)
        else:
            try:
                amount = parse_ticket_amount(_field(t, "ticket_amount"))
            except HTTPException as exc:
                raise HTTPException(
                    status_code=422, detail=f"Enter the fare for {leg} in rupees (more than ₹0)"
                ) from exc
        cleaned.append(
            {
                "seq": seq,
                "ref": ref,
                "filename": (str(_field(t, "filename") or "").strip()[:255]) or f"ticket{Path(ref).suffix}",
                "pnr": pnr[:128],
                "provider": provider[:64],
                "amount": amount,
            }
        )
    for ref in {t["ref"] for t in cleaned}:
        if sum(t["amount"] for t in cleaned if t["ref"] == ref) <= 0:
            on_it = {t["seq"] for t in cleaned if t["ref"] == ref}
            legs_on_it = " and ".join(name for seq, name in wanted if seq in on_it)
            raise HTTPException(
                status_code=422, detail=f"Enter the fare of the ticket for {legs_on_it} (more than ₹0)"
            )
    return cleaned


def _field(item, name: str):
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


async def attach_self_tickets(req, user_id: int, tickets: list[dict], db: AsyncSession) -> None:
    """Puts the checked tickets on the request, one per leg. book_self_booked_trip then makes
    each one a booked trip."""
    from app.models.travel_request import TravelRequestTicket

    folder = Path(settings.travel_ticket_storage_dir) / str(req.id)
    files: dict[str, bytes] = {}  # one ticket can cover several legs: its file is copied once
    for t in tickets:
        target = folder / t["ref"]
        content = files.get(t["ref"])
        if content is None:
            source = pending_ticket_path(user_id, t["ref"])
            content = await file_storage.read(source) if source is not None else None
            if content is None:  # checked a moment ago; only defensive
                raise HTTPException(status_code=422, detail="A ticket file went missing — attach it again")
            await file_storage.save(target, content, _CONTENT_TYPES[Path(t["ref"]).suffix])
            files[t["ref"]] = content
        db.add(
            TravelRequestTicket(
                travel_request_id=req.id,
                travel_trip_id=None,
                leg_sequence=t["seq"],
                uploaded_by_user_id=user_id,
                file_sha256=t["ref"].split(".")[0],
                original_filename=t["filename"],
                storage_path=str(target),
                content_type=_CONTENT_TYPES[Path(t["ref"]).suffix],
                file_size_bytes=len(content),
                pnr_or_booking_ref=t["pnr"],
                ticket_amount=t["amount"],
                external_booking_source=t["provider"],
            )
        )
    await db.flush()


async def book_self_booked_trip(req, db: AsyncSession, now: datetime) -> int:
    """The employee's uploaded tickets are booked: each leg's ticket without a trip yet becomes a
    booked trip (so it can be claimed after travel), and the request is BOOKED once every leg has its
    ticket (PARTIALLY_BOOKED while the company still books some). Returns how many trips were made."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.auth import User
    from app.models.travel_booking import TravelMode, TravelTrip, TripStatus
    from app.models.travel_request import TravelRequest
    from app.services.travel_request_service import _compute_booking_status, _segments_for_request, _ticket_for_leg

    fresh = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == req.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    owner = await db.get(User, fresh.employee_user_id)
    made = 0
    for segment in _segments_for_request(fresh):
        ticket = _ticket_for_leg(fresh, segment["seq"])
        if ticket is None or ticket.travel_trip_id is not None:
            continue
        try:
            mode = TravelMode[(segment["mode"] or fresh.travel_mode or "FLIGHT").upper()]
        except KeyError:
            mode = TravelMode.FLIGHT
        trip = TravelTrip(
            employee_user_id=fresh.employee_user_id,
            travel_request_id=fresh.id,
            travel_request_reference=getattr(fresh, "reference", None),  # read-only: so its number shows right away
            booked_by_travel_desk=False,
            assigned_to_employee_id=owner.employee_id if owner else None,
            mode=mode,
            from_city=segment["from_city"] or "",
            to_city=segment["to_city"] or "",
            travel_date=segment["travel_date"] or now.date(),
            provider=(ticket.external_booking_source or "Booked by the employee")[:64],
            reference_id=(ticket.pnr_or_booking_ref or f"SELF-{fresh.id}-{segment['seq']}-{uuid4().hex[:6].upper()}")[:64],
            amount=ticket.ticket_amount or Decimal("0.00"),
            gst_invoice_requested=False,
            booking_metadata={"travel_request_id": fresh.id, "leg_sequence": segment["seq"], "source": "self_booked"},
            status=TripStatus.CONFIRMED,
            # A claim refuses a flight trip without a boarding pass; the ticket is it (as on the
            # Travel Desk's upload).
            boarding_pass_path=str(ticket.storage_path).replace("\\", "/") if mode == TravelMode.FLIGHT else None,
        )
        db.add(trip)
        await db.flush()
        ticket.travel_trip_id = trip.id
        made += 1
        # A leg a trip change added goes on the trip's claims not submitted yet.
        from app.services.travel_change_apply import link_new_leg_to_open_claims

        await link_new_leg_to_open_claims(trip, db)
    # BOOKED once every leg has its ticket — the company's legs too, on a trip booked both ways.
    status, _pending = _compute_booking_status(fresh)
    fresh.status = status
    req.status = status
    await db.flush()
    return made


async def has_tickets(request_id: int, db: AsyncSession) -> bool:
    """Whether the request already has its tickets (a request raised before 23/11/2026 attached
    them when it was raised)."""
    from sqlalchemy import func, select

    from app.models.travel_request import TravelRequestTicket

    count = await db.scalar(
        select(func.count(TravelRequestTicket.id)).where(TravelRequestTicket.travel_request_id == request_id)
    )
    return bool(count)


def own_segments(req) -> list[dict]:
    """The legs of `req` the employee books themselves."""
    from app.services.leg_booking import self_segments
    from app.services.travel_request_service import _segments_for_request

    return self_segments(_segments_for_request(req))


def self_legs_awaiting(req) -> list[dict]:
    """The employee's own legs that don't have their ticket yet."""
    ticketed = {getattr(t, "leg_sequence", None) for t in (req.tickets or [])}
    return [s for s in own_segments(req) if s["seq"] not in ticketed]


# Approved trips whose own legs can still be waiting for the employee's tickets (the company may
# already have booked its legs).
AWAITING_STATUSES = ("APPROVED", "PARTIALLY_BOOKED")


def awaits_own_tickets(req) -> bool:
    """Whether the approved trip is waiting on tickets for legs the employee books themselves."""
    return req.status in AWAITING_STATUSES and bool(self_legs_awaiting(req))


async def _request_awaiting_tickets(request_id: int, user_id: int, db: AsyncSession):
    """The employee's own approved request with legs they book themselves that are waiting on their
    tickets."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.travel_request import TravelRequest, TravelRequestStatus

    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()
    if req is None or req.employee_user_id != user_id:
        raise HTTPException(status_code=404, detail="Travel request not found")
    if not own_segments(req):
        raise HTTPException(status_code=409, detail="The travel desk books this trip, so it uploads the tickets")
    if req.status in (TravelRequestStatus.PENDING.value, TravelRequestStatus.PENDING_EXCEPTION.value):
        raise HTTPException(status_code=409, detail="You can upload your tickets once the request is fully approved")
    if req.status == TravelRequestStatus.BOOKED.value or not self_legs_awaiting(req):
        raise HTTPException(status_code=409, detail="This trip's tickets are already uploaded")
    if req.status not in AWAITING_STATUSES:
        raise HTTPException(status_code=409, detail="This request isn't waiting for tickets")
    return req


_UNREADABLE = "Couldn't read this ticket. Type the details in."


async def _read_ticket(
    content: bytes, content_type: str, segment: dict, others: list[dict] | None = None
) -> tuple[dict | None, str | None]:
    """What Gemini reads on the ticket (booking reference, who it's with, fare, a warning if it
    looks like another leg's ticket, and which of `others` — the employee's other legs waiting for a
    ticket — it covers too, with each one's fare), or None and why not. Never raises: the employee
    can always type the details in."""
    import asyncio

    from app.services.ticket_reader import read_ticket_sync
    from app.services.travel_request_service import ticket_read_result

    if not settings.gemini_api_key:
        return None, "Ticket reading isn't set up. Type the details in."
    try:
        read = await asyncio.to_thread(
            read_ticket_sync,
            content,
            content_type,
            api_key=settings.gemini_api_key,
            models=[settings.gemini_invoice_model_primary, settings.gemini_invoice_model_fallback],
        )
    except RuntimeError:
        return None, _UNREADABLE
    result = ticket_read_result(read, segment, others or [])
    mismatch = result["mismatch"]
    if not (read.get("pnr") or read.get("provider") or result.get("amount") or mismatch):
        return None, _UNREADABLE
    found = {key: result.get(key) or "" for key in ("pnr", "provider", "amount")}
    return {**found, "mismatch": mismatch, "also_legs": result["also_legs"], "fare_split": result["fare_split"]}, None


async def upload_and_read_ticket(
    *, request_id: int, user_id: int, leg_sequence: int, file: UploadFile, db: AsyncSession
) -> dict:
    """Saves one leg's ticket for the employee to submit with the others, and reads it so its
    details fill in for them to check. A ticket that can't be read is still saved."""
    req = await _request_awaiting_tickets(request_id, user_id, db)
    waiting = self_legs_awaiting(req)
    segment = next((s for s in waiting if s["seq"] == leg_sequence), None)
    if segment is None:
        raise HTTPException(status_code=422, detail="That leg isn't one of yours waiting for a ticket")
    content = await file.read()
    stored = await _save_pending(user_id, file.filename, file.content_type, content)
    others = [s for s in waiting if s["seq"] != leg_sequence]
    read, problem = await _read_ticket(content, stored["content_type"], segment, others)
    return {**stored, "leg_sequence": leg_sequence, "read": read, "read_error": problem}


async def submit_self_tickets(
    *, request_id: int, user_id: int, tickets: list, db: AsyncSession, claim_fares: bool = False
):
    """The employee's checked tickets, one for every leg they book themselves that's still waiting:
    they go on the request, each becomes a booked trip, the trip is BOOKED once every leg has its
    ticket (the company's legs too), and HRBPs are told the tickets are in. With `claim_fares` the
    fares are then claimed straight away (claim_ticket_fares) — after the booking is saved, so a
    claim that can't be made never undoes it. Returns (request, what happened to the claim or None)."""
    import logging

    from app.core.timezone import now_ist
    from app.models.travel_request import TravelRequestStatus
    from app.services.travel_request_service import (
        _notify_stakeholders_once_booked,
        _reload_travel_request_with_legs,
    )

    req = await _request_awaiting_tickets(request_id, user_id, db)
    cleaned = await clean_self_tickets(
        user_id, req.trip_type, list(req.legs or []), tickets, segments=self_legs_awaiting(req),
    )
    await attach_self_tickets(req, user_id, cleaned, db)
    await book_self_booked_trip(req, db, now_ist())
    fully_booked = req.status == TravelRequestStatus.BOOKED.value
    await _tell_hrbps_tickets_uploaded(req, db, fully_booked=fully_booked)
    await db.commit()
    if fully_booked:
        await _notify_stakeholders_once_booked(req, db)
        if req.booked_by != BOOKED_BY_SELF:
            # The company booked some legs too: the admins get the booked email, as when the agent
            # or the Travel Desk books the last leg (a wholly self-booked trip never emails them).
            from app.services.admin_travel_email import email_admins_trip_booked

            await email_admins_trip_booked(req.id, db)
    claim = None
    if claim_fares:
        try:
            claim = await claim_ticket_fares(req.id, user_id, db, seqs=[t["seq"] for t in cleaned])
        except Exception:  # noqa: BLE001 — the trip is booked either way; say the claim wasn't made
            logging.getLogger(__name__).exception("Claiming the fares of travel request %s failed", req.id)
            await db.rollback()
            claim = {"status": "not_created", "claim_id": None, "claim_reference": None,
                     "message": "The claim couldn't be created. Raise it from New claim → Travel Claim."}
    return await _reload_travel_request_with_legs(req.id, db), claim


_FARE_CATEGORIES = {"FLIGHT": "Air Travel", "TRAIN": "Train Travel", "BUS": "Bus Travel"}


def _claim_outcome(status: str, message: str, claim=None, claim_id=None) -> dict:
    return {
        "status": status,
        "claim_id": claim.id if claim is not None else claim_id,
        "claim_reference": getattr(claim, "claim_reference", None),
        "message": message,
    }


async def claim_ticket_fares(request_id: int, user_id: int, db: AsyncSession, seqs: list[int] | None = None) -> dict:
    """The fares of the tickets the employee just uploaded for the legs they booked themselves
    (`seqs`; every one of their legs when left out), claimed straight away (they ticked "claim the
    fares" — the company pays for the legs it books): each ticket becomes a reviewed Travel invoice
    at the fare they confirmed, and a travel claim with those invoices and the trip's legs is
    created and submitted like any other, so it follows the normal claim route (and its policy
    checks). A claim that can't be submitted as it is (it needs an exception reason, say) is kept
    as a draft and the employee is told why. Returns {status: submitted | draft | not_created,
    claim_id, claim_reference, message}."""
    import hashlib

    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.core.timezone import now_ist
    from app.models.auth import User
    from app.models.employee import Employee
    from app.models.reimbursement import (
        Invoice,
        InvoiceField,
        InvoiceLineItem,
        InvoiceStatus,
        ReimbursementCategory,
    )
    from app.models.travel_request import TravelRequest
    from app.schemas.reimbursement import ClaimDraftIn
    from app.services import reimbursement_service as rs
    from app.services.notification_service import create_notification
    from app.services.travel_request_service import _segments_for_request, _ticket_for_leg, _trip_route_and_dates

    req = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    segments = _segments_for_request(req)
    if seqs is None:
        from app.services.leg_booking import self_segments

        chosen = self_segments(segments)
    else:
        wanted = set(seqs)
        chosen = [seg for seg in segments if seg["seq"] in wanted]
    legs = [(seg, _ticket_for_leg(req, seg["seq"])) for seg in chosen]
    if not legs or any(t is None or t.travel_trip_id is None for _, t in legs):
        return _claim_outcome("not_created", "The trip isn't fully booked yet, so no claim was created.")

    # A ticket already uploaded as an invoice may already be on a claim: never claim it twice. One
    # ticket covering several legs (the same file) is one bill, with a line for each leg.
    files: list[tuple[list[tuple[dict, object]], object, bytes, str]] = []
    by_digest: dict[str, list[tuple[dict, object]]] = {}
    for seg, ticket in legs:
        content = await file_storage.read(ticket.storage_path)
        if content is None:
            return _claim_outcome(
                "not_created", f"The ticket file for {seg['label']} is missing, so no claim was created."
            )
        digest = hashlib.sha256(content).hexdigest()
        if digest in by_digest:
            by_digest[digest].append((seg, ticket))
            continue
        already = select(Invoice.id).where(Invoice.uploader_user_id == user_id, Invoice.file_sha256 == digest)
        if await db.scalar(already):
            return _claim_outcome(
                "not_created",
                f"The ticket for {seg['label']} is already in your invoices, so no claim was created. Add your "
                "tickets to a travel claim from Upload Invoice.",
            )
        by_digest[digest] = [(seg, ticket)]
        files.append((by_digest[digest], ticket, content, digest))

    now = now_ist()
    folder = Path(settings.invoice_storage_dir) / str(user_id)
    invoice_ids = []
    trip_ids = []
    total = Decimal("0.00")
    for on_ticket, ticket, content, digest in files:
        seg = on_ticket[0][0]
        path = folder / f"{digest}{Path(ticket.storage_path).suffix.lower()}"
        await file_storage.save(path, content, ticket.content_type or None)
        invoice = Invoice(
            uploader_user_id=user_id,
            file_sha256=digest,
            original_filename=ticket.original_filename[:255],
            content_type=ticket.content_type,
            file_size_bytes=len(content),
            storage_path=str(path),
            status=InvoiceStatus.REVIEWED,  # the employee checked every value before submitting
            reimbursement_category=ReimbursementCategory.TRAVEL,
        )
        db.add(invoice)
        await db.flush()
        leg_fares = [Decimal(str(t.ticket_amount or 0)).quantize(Decimal("0.01")) for _, t in on_ticket]
        fare = sum(leg_fares, Decimal("0.00"))
        total += fare
        trip_ids += [t.travel_trip_id for _, t in on_ticket]
        mode = (seg["mode"] or req.travel_mode or "FLIGHT").upper()
        category_name = _FARE_CATEGORIES.get(mode, "Air Travel")
        category = await rs._find_category(category_name, db, travel_date=seg["travel_date"])
        values = {
            "vendor_name": ticket.external_booking_source or "",
            "invoice_number": ticket.pnr_or_booking_ref or "",
            "invoice_date": (seg["travel_date"] or now.date()).isoformat(),
            "currency": "INR",
            "grand_total": str(fare),
            "total_taxable_value": str(fare),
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
        for (leg, leg_ticket), leg_fare in zip(on_ticket, leg_fares, strict=True):
            db.add(InvoiceLineItem(
                invoice_id=invoice.id,
                description=f"{category_name} ticket {leg['from_city']} → {leg['to_city']}"
                + (f" · PNR {leg_ticket.pnr_or_booking_ref}" if leg_ticket.pnr_or_booking_ref else ""),
                quantity=Decimal("1.00"), unit="EA", unit_price=leg_fare, taxable_value=leg_fare,
                tax_rate=Decimal("0.00"),
                cgst=Decimal("0.00"), sgst=Decimal("0.00"), igst=Decimal("0.00"), total_amount=leg_fare,
                category_id=category.id if category else None,
                category_name=category.name if category else category_name,
                is_blacklisted=False,
            ))
        invoice_ids.append(invoice.id)
    await db.commit()  # the bills stay in Upload Invoice whatever happens to the claim

    user = await db.get(User, user_id)
    emp = await db.get(Employee, user.employee_id) if user and user.employee_id else None
    from_city, to_city, start, end = _trip_route_and_dates(req)
    payload = ClaimDraftIn(
        reimbursement_category=ReimbursementCategory.TRAVEL,
        invoice_ids=invoice_ids,
        trip_ids=trip_ids,
        trip_purpose=req.purpose,
        travel_type=req.travel_type or "NON_PROJECT",
        project_code=req.project_code,
        departure_date=start,
        return_date=end or start,
        office_location=(emp.office_location if emp else None) or from_city,
        from_city=from_city,
        destination_city=to_city,
    )
    try:
        claim, _expenses, _invoices, _trips = await rs.create_or_update_claim_draft(payload, user_id, db)
    except HTTPException as exc:
        await db.rollback()
        return _claim_outcome(
            "not_created",
            f"Your tickets are in Upload Invoice, ready to claim, but the claim couldn't be created: {exc.detail}",
        )
    claim_id = claim.id
    try:
        claim = await rs.submit_claim(claim_id, user_id, db)
    except HTTPException as exc:
        await db.rollback()
        detail = str(exc.detail)
        await create_notification(
            user_id=user_id,
            title="Claim saved as a draft",
            body=f"The claim for your ticket fares couldn't be submitted as it is: {detail} "
            "Open the draft to finish it.",
            link=f"/claims/travel/{claim_id}/edit",
            category="ACTION_REQUIRED",
            db=db,
        )
        await db.commit()
        return _claim_outcome("draft", detail, claim_id=claim_id)
    await rs.budget_check_after_submit(user_id, claim.id)
    inr = f"₹{total:,.2f}"
    return _claim_outcome("submitted", f"Claim {claim.claim_reference or ''} for {inr} sent for approval.", claim)


async def _tell_hrbps_tickets_uploaded(req, db: AsyncSession, *, fully_booked: bool = True) -> None:
    from sqlalchemy import select

    from app.core.timezone import format_date
    from app.models.auth import Role, User
    from app.services.notification_service import create_notification
    from app.services.travel_request_service import _trip_route_and_dates

    owner = await db.get(User, req.employee_user_id)
    name = (owner.full_name if owner else "") or "An employee"
    from_city, to_city, start, _end = _trip_route_and_dates(req)
    trip = f"{from_city} → {to_city}" + (f" on {format_date(start)}" if start else "")
    hrbps = (
        await db.execute(select(User).where(User.role == Role.HRBP_HR, User.is_active.is_(True)))
    ).scalars().all()
    for hrbp in hrbps:
        await create_notification(
            user_id=hrbp.id,
            title="Tickets uploaded",
            body=(
                f"{name} uploaded the tickets for their self-booked trip {trip}. "
                "The trip is booked; you can see the tickets on the Travel Desk."
                if fully_booked
                else f"{name} uploaded the tickets for the legs they booked themselves on {trip}. "
                "The legs the company books aren't all booked yet; see them on the Travel Desk."
            ),
            link=f"/travel-desk?view=all&open={req.id}",
            category="CLAIM_UPDATE",
            db=db,
        )


# Reminders while an approved self-booked trip waits for its tickets: one a working day, between
# 10 am and 6 pm (office hours, app.services.working_time), until they're uploaded or the trip is archived (too late to claim). The approval
# notification and every reminder link to the upload, which is how "already told today" is found.
TICKET_REMINDER_FROM_HOUR = 10


def upload_link(request_id: int) -> str:
    return f"/travel-requests?upload={request_id}"


def ticket_reminder_text(from_city: str, to_city: str, start, today) -> str:
    from app.core.timezone import format_weekday_date

    trip = f"{from_city} → {to_city}"
    if start is None or start > today:
        when = f" on {format_weekday_date(start)}" if start else ""
        return (
            f"Your self-booked trip {trip}{when} is approved, but its tickets aren't uploaded yet. "
            "Upload them so the trip is booked."
        )
    return (
        f"Your self-booked trip {trip} ({format_weekday_date(start)}) is approved, but its tickets still "
        "aren't uploaded. Upload them so the trip is booked and you can claim it."
    )


async def remind_pending_ticket_uploads(db: AsyncSession, now: datetime | None = None) -> int:
    """Reminds each employee whose approved trip is still waiting for the tickets of legs they book
    themselves: once a working day, from 10 am. Stops once the trip is archived. Returns how many
    were sent."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import selectinload

    from app.core.timezone import now_ist
    from app.models.claim_workflow import Notification
    from app.models.travel_request import TravelRequest, TravelRequestStatus
    from app.services.claim_submission_rules import claim_windows
    from app.services.notification_service import create_notification
    from app.services.travel_request_service import _trip_route_and_dates
    from app.services.workflow_service import get_workflow_config
    from app.services.working_time import is_office_hours, load_holidays

    now = now or now_ist()
    if now.hour < TICKET_REMINDER_FROM_HOUR or not is_office_hours(now, await load_holidays(db)):
        return 0
    from sqlalchemy import or_

    from app.models.travel_change import TravelTicketTask
    from app.services.travel_ticket_task_service import open_tasks

    # And trips whose approved change left the employee their own tickets to cancel or rebook.
    own_tasks = select(TravelTicketTask.travel_request_id).where(
        TravelTicketTask.status == "OPEN", TravelTicketTask.booker == BOOKED_BY_SELF
    )
    waiting = (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(
                or_(
                    TravelRequest.booked_by.in_([BOOKED_BY_SELF, BOOKED_BY_MIXED]),
                    TravelRequest.id.in_(own_tasks),
                ),
                TravelRequest.status.in_(
                    [
                        TravelRequestStatus.APPROVED.value,
                        TravelRequestStatus.PARTIALLY_BOOKED.value,
                        TravelRequestStatus.BOOKED.value,
                    ]
                ),
            )
        )
    ).scalars().all()
    if not waiting:
        return 0
    _late, archive_after = claim_windows(await get_workflow_config(db))
    sent = 0
    for req in waiting:
        tasks = open_tasks(req, booker=BOOKED_BY_SELF)
        if not awaits_own_tickets(req) and not tasks:
            continue
        from_city, to_city, start, end = _trip_route_and_dates(req)
        if end is not None and (now.date() - end).days > archive_after:
            continue  # archived: it can't be claimed any more
        link = upload_link(req.id)
        last = await db.scalar(
            select(func.max(Notification.created_at)).where(
                Notification.user_id == req.employee_user_id, Notification.link == link
            )
        )
        if last is not None and last.date() >= now.date():
            continue  # approved, or already reminded, today
        await create_notification(
            user_id=req.employee_user_id,
            title="Reminder: update your tickets" if tasks else "Reminder: upload your tickets",
            body=(
                f"Your trip {travel_ref(req)} changed: cancel or rebook the tickets you booked yourself "
                f"({len(tasks)} to do) and enter any charges."
                if tasks
                else ticket_reminder_text(from_city, to_city, start, now.date())
            ),
            link=link,
            category="ACTION_REQUIRED",
            db=db,
        )
        sent += 1
    await db.commit()
    return sent
