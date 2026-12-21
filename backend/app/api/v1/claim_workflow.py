from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.database import get_db
from app.core.rbac import get_current_claims, require_any_permission, require_permission
from app.models.auth import User
from app.models.reimbursement import ClaimStatus, Invoice, InvoiceField, InvoiceLineItem
from app.models.relocation import RelocationRequest
from app.models.travel_booking import TravelTrip
from app.schemas.reimbursement import ClaimDraftOut, InvoiceOut
from app.schemas.travel_booking import TripOut
from app.schemas.workflow import (
    ApprovalActionBody,
    ClaimTimelineEventOut,
    ModifyAmountBody,
    PaymentBody,
    RejectBody,
    SendBackBody,
)
from app.services.claim_response_builder import claim_workflow_bundle_dict
from app.services.claim_summary_pdf import build_claim_summary_pdf
from app.services.employee_card_service import attach_cards
from app.services.reimbursement_service import get_claim_bundle
from app.services.relocation_service import relocation_summary_for_claim
from app.services.travel_request_service import desk_ticket_ids_for_trips
from app.services.workflow_service import (
    approve_claim_stage,
    assert_user_can_view_claim_workflow,
    get_approval_chain,
    get_claim_timeline,
    list_pending_approvals,
    modify_claim_amount,
    record_claim_payment,
    reject_claim,
    send_back_claim,
)

router = APIRouter(prefix="/claims", tags=["claim-workflow"])


@router.get("/pending-approvals")
async def pending_approvals(
    claims: dict = Depends(require_any_permission("approve_claims", "process_payments", "approve_exception")),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    return await attach_cards(await list_pending_approvals(int(claims["sub"]), db), db)


@router.get("/{claim_id}")
async def get_claim_detail(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    return await claim_detail_payload(claim, db)


_GLANCE_FIELDS = ("vendor_name", "invoice_number", "invoice_date", "nights")


async def _invoices_at_a_glance(invoice_ids: list[int], db: AsyncSession) -> dict[int, dict]:
    """What each bill on a claim is for, so approvers read "Hotel · Marina Bay · 2 nights" rather
    than a file name: its expense categories (its lines', in order), vendor, invoice no., date,
    nights (hotel bills) and its total in INR (its lines' — what the claim and the summary PDF
    add up)."""
    out: dict[int, dict] = {
        iid: {"categories": [], "vendor_name": None, "invoice_number": None, "invoice_date": None,
              "nights": None, "total_amount": None}
        for iid in invoice_ids
    }
    fields = (
        await db.execute(
            select(InvoiceField).where(
                InvoiceField.invoice_id.in_(invoice_ids), InvoiceField.field_key.in_(_GLANCE_FIELDS)
            )
        )
    ).scalars()
    for row in fields:
        value = (row.final_value or row.original_value or "").strip()
        if not value:
            continue
        if row.field_key == "invoice_date":
            try:
                out[row.invoice_id]["invoice_date"] = date.fromisoformat(value[:10])
            except ValueError:
                pass
        elif row.field_key == "nights":
            try:
                nights = int(Decimal(value))
            except (InvalidOperation, ValueError):
                continue
            out[row.invoice_id]["nights"] = nights if nights > 0 else None
        else:
            out[row.invoice_id][row.field_key] = value
    lines = (
        await db.execute(
            select(InvoiceLineItem).where(InvoiceLineItem.invoice_id.in_(invoice_ids)).order_by(InvoiceLineItem.id)
        )
    ).scalars()
    for line in lines:
        entry = out[line.invoice_id]
        name = (line.category_name or "").strip()
        if name and name not in entry["categories"]:
            entry["categories"].append(name)
        entry["total_amount"] = (entry["total_amount"] or Decimal("0")) + (line.total_amount or Decimal("0"))
    return out


async def claim_detail_payload(claim, db: AsyncSession) -> dict:
    """A claim as its approvers see it: the claim with its expenses, linked invoices and trips, the
    relocation summary behind a relocation claim, and the employee's name. Also what an admin
    sees in Stuck items (admin/overrides.py). The caller checks who may see it."""
    _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, claim.employee_user_id, db)
    bundle = claim_workflow_bundle_dict(_claim, expenses, invoice_ids, trip_ids)

    linked_invoices: list[dict] = []
    if invoice_ids:
        inv_rows = (
            await db.execute(select(Invoice).where(Invoice.id.in_(invoice_ids)))
        ).scalars().all()
        inv_by_id = {i.id: i for i in inv_rows}
        glance = await _invoices_at_a_glance(invoice_ids, db)
        linked_invoices = [
            {**InvoiceOut.model_validate(inv_by_id[iid]).model_dump(), **glance.get(iid, {})}
            for iid in invoice_ids
            if iid in inv_by_id
        ]

    linked_trips: list[dict] = []
    if trip_ids:
        trip_rows = (
            await db.execute(select(TravelTrip).where(TravelTrip.id.in_(trip_ids)))
        ).scalars().all()
        desk_ids = await desk_ticket_ids_for_trips(trip_rows, db)
        trip_by_id = {t.id: t for t in trip_rows}
        linked_trips = [
            TripOut.model_validate(trip_by_id[tid])
            .model_copy(update={"desk_ticket_id": desk_ids.get(tid)})
            .model_dump()
            for tid in trip_ids
            if tid in trip_by_id
        ]

    # Relocation claims: the approval (or uploaded evidence) behind it, claimed vs estimate, and
    # the accepted undertaking — so approvers and Finance review it all in one place.
    relocation = await relocation_summary_for_claim(_claim, db)
    owner = await db.get(User, _claim.employee_user_id)
    from app.services.admin_edit_service import CLAIM, edits_for, public_note

    return jsonable_encoder(
        {
            **bundle,
            "linked_invoices": linked_invoices,
            "linked_trips": linked_trips,
            "relocation": relocation,
            "employee_name": (owner.full_name or owner.email) if owner else None,
            # "Edited by IT Admin with permission" — when and which fields, never why or the proof.
            "admin_edits": [public_note(edit) for edit in await edits_for(CLAIM, _claim.id, db)],
        }
    )


@router.get("/{claim_id}/relocation-evidence")
async def claim_relocation_evidence(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The prior-approval evidence behind a relocation claim, for anyone who can view the claim."""
    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    row = await db.get(RelocationRequest, claim.relocation_request_id) if claim.relocation_request_id else None
    content = await file_storage.read(row.evidence_path) if row is not None else None
    if content is None:
        raise HTTPException(status_code=404, detail="No approval evidence on this claim")
    return file_storage.file_response(content, media_type=row.evidence_content_type, filename=row.evidence_filename)


@router.get("/{claim_id}/summary-pdf")
async def claim_summary_pdf(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The claim summary PDF (Review window → Invoices): the expense statement and payment voucher
    (with any policy exceptions), then every bill as uploaded, on the company letterhead — for
    anyone who can view the claim. Its bank boxes are full for Finance only, the bank and XXXX +
    the last 4 digits for anyone else (bank_details_service)."""
    from app.services.bank_details_service import sees_full_details

    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    full_bank = await sees_full_details(claims, claim.employee_user_id, db)
    content, filename = await build_claim_summary_pdf(claim, db, full_bank_details=full_bank)
    return file_storage.file_response(content, media_type="application/pdf", filename=filename)


@router.get("/{claim_id}/bank-details")
async def claim_bank_details(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The bank account a claim is paid to (its owner's latest, or the one it was paid into once
    paid), for anyone who can view the claim: in full for Finance only, the bank and XXXX + the
    last 4 digits for anyone else (the employee included)."""
    from app.services import bank_details_service as bank

    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    full = await bank.sees_full_details(claims, claim.employee_user_id, db)
    details = await bank.claim_details(claim, db)
    return {
        "details": bank.shown(details, full=full),
        "full": full,
        "paid": claim.status == ClaimStatus.PAID,
    }


@router.get("/{claim_id}/bank-details/proof")
async def claim_bank_proof(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The cancelled cheque / passbook copy behind a claim's bank details — Finance's only (the
    employee has theirs on My profile)."""
    from app.services import bank_details_service as bank

    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    if not await bank.sees_full_details(claims, claim.employee_user_id, db):
        raise HTTPException(status_code=403, detail="Only Finance can see the cheque or passbook copy")
    found = await bank.read_bank_proof(await bank.claim_details(claim, db))
    if found is None:
        raise HTTPException(status_code=404, detail="No cheque or passbook copy is saved for this claim")
    content, media_type, filename = found
    return file_storage.file_response(content, media_type=media_type, filename=filename, inline=True)


@router.get("/{claim_id}/approval-chain")
async def approval_chain(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    return await get_approval_chain(claim, db)


MAX_BATCH_CHAINS = 100


@router.get("/batch/approval-chains")
async def approval_chains(
    ids: str,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict[int, dict]:
    """Several claims' approval chains in one request (My Claims, Team Claims and Home list many
    claims at once): `ids` is a comma-separated list, at most 100. Same check as the single
    /{claim_id}/approval-chain; a claim the caller can't see is left out, not an error."""
    try:
        claim_ids = list(dict.fromkeys(int(part) for part in ids.split(",") if part.strip()))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="ids must be claim numbers separated by commas") from exc
    if len(claim_ids) > MAX_BATCH_CHAINS:
        raise HTTPException(status_code=422, detail=f"At most {MAX_BATCH_CHAINS} claims at a time")
    viewer_id = int(claims["sub"])
    chains: dict[int, dict] = {}
    for claim_id in claim_ids:
        try:
            claim = await assert_user_can_view_claim_workflow(claim_id, viewer_id, db)
        except HTTPException:
            continue
        chains[claim_id] = await get_approval_chain(claim, db)
    return chains


@router.get("/{claim_id}/timeline", response_model=list[ClaimTimelineEventOut])
async def claim_timeline(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    claim = await assert_user_can_view_claim_workflow(claim_id, int(claims["sub"]), db)
    return await get_claim_timeline(claim, db)


@router.post("/{claim_id}/approve", response_model=ClaimDraftOut)
async def approve_stage(
    claim_id: int,
    payload: ApprovalActionBody | None = None,
    claims: dict = Depends(require_permission("approve_claims")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await approve_claim_stage(claim_id, int(claims["sub"]), payload.comment if payload else None, db)
    _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, claim.employee_user_id, db)
    return claim_workflow_bundle_dict(_claim, expenses, invoice_ids, trip_ids)


@router.post("/{claim_id}/send-back", response_model=ClaimDraftOut)
async def send_back(
    claim_id: int,
    payload: SendBackBody,
    claims: dict = Depends(require_permission("approve_claims")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await send_back_claim(claim_id, int(claims["sub"]), payload.comment, db)
    _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, claim.employee_user_id, db)
    return claim_workflow_bundle_dict(_claim, expenses, invoice_ids, trip_ids)


@router.post("/{claim_id}/reject", response_model=ClaimDraftOut)
async def reject(
    claim_id: int,
    payload: RejectBody,
    claims: dict = Depends(require_any_permission("approve_claims", "process_payments")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await reject_claim(claim_id, int(claims["sub"]), payload.reason, db)
    _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, claim.employee_user_id, db)
    return claim_workflow_bundle_dict(_claim, expenses, invoice_ids, trip_ids)


@router.post("/{claim_id}/modify-amount", response_model=ClaimDraftOut)
async def modify_amount(
    claim_id: int,
    payload: ModifyAmountBody,
    claims: dict = Depends(require_permission("approve_claims")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await modify_claim_amount(claim_id, int(claims["sub"]), payload.new_amount, payload.comment, db)
    _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, claim.employee_user_id, db)
    return claim_workflow_bundle_dict(_claim, expenses, invoice_ids, trip_ids)


@router.post("/{claim_id}/payment", response_model=ClaimDraftOut)
async def record_payment(
    claim_id: int,
    payload: PaymentBody,
    claims: dict = Depends(require_permission("process_payments")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim = await record_claim_payment(
        claim_id,
        int(claims["sub"]),
        payload.utr_reference,
        payload.amount,
        db,
        tds_deduction=payload.tds_deduction,
        advance_deducted=payload.advance_deducted,
    )
    _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, claim.employee_user_id, db)
    return claim_workflow_bundle_dict(_claim, expenses, invoice_ids, trip_ids)
