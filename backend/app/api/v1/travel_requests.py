"""Authenticated travel-request + Travel Desk endpoints (Phase 1)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.database import get_db
from app.core.rbac import (
    get_current_claims,
    require_any_permission,
    require_permission,
    require_role,
)
from app.core.timing import log_if_slow
from app.models.auth import Role
from app.schemas.travel_request import (
    CityExpenseLimitOut,
    DeskQueueItemOut,
    EntitlementNoteOut,
    SelfTicketClaimOut,
    SelfTicketsSubmitIn,
    SupportingDocumentUploadOut,
    TravelApproveIn,
    TravelDeskCancelIn,
    TravelExceptionSummaryOut,
    TravelOptionOut,
    TravelOptionSearchIn,
    TravelOptionsOut,
    TravelRejectIn,
    TravelRequestCreate,
    TravelRequestExceptionCreate,
    TravelRequestListItemOut,
    TravelRequestOut,
    TravelRequestSegmentOut,
    TravelRequestSupportingDocumentOut,
    TravelRequestTicketAttachmentOut,
)
from app.services import travel_request_service as svc
from app.services.employee_card_service import cards_for_users
from app.services.shared_ticket import parse_also_legs

router = APIRouter(prefix="/travel-requests", tags=["travel-requests"])




def _role(claims: dict) -> Role:
    try:
        return Role(claims.get("role"))
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Forbidden") from exc


def _build_request_out(req) -> TravelRequestOut:
    """TravelRequestOut plus per-segment ticket status (one entry per independently-ticketable
    leg — see `svc.build_segments_out`)."""
    tout = TravelRequestOut.model_validate(req)
    tout.segments = [
        TravelRequestSegmentOut(
            seq=s["seq"],
            label=s["label"],
            mode=s["mode"],
            from_city=s["from_city"],
            to_city=s["to_city"],
            travel_date=s["travel_date"],
            booked_by=s.get("booked_by") or "COMPANY",
            ticket=TravelRequestTicketAttachmentOut.model_validate(s["ticket"]) if s["ticket"] else None,
        )
        for s in svc.build_segments_out(req)
    ]
    from app.services.travel_ticket_task_service import tasks_out

    tout.tasks = tasks_out(req)
    return tout


@router.post(
    "",
    response_model=TravelRequestOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def create_request(
    body: TravelRequestCreate,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    async with log_if_slow(f"travel request submission (user {claims['sub']})"):
        row = await svc.create_travel_request(
            user_id=int(claims["sub"]),
            trip_type=body.trip_type,
            travel_mode=body.travel_mode,
            from_city=body.from_city,
            to_city=body.to_city,
            travel_date=body.travel_date,
            return_date=body.return_date,
            travel_type=body.travel_type,
            project_code=body.project_code,
            purpose=body.purpose,
            notes=body.notes,
            legs=body.legs,
            leg_picks=body.leg_picks,
            traveller_id=_traveller_id(body),
            booked_by=body.booked_by,
            leg_booking=body.leg_booking,
            db=db,
        )
    return _build_request_out(row)


def _traveller_id(body: TravelRequestCreate) -> dict:
    return {
        "id_name": body.id_name,
        "id_type": body.id_type,
        "id_proof_ref": body.id_proof_ref,
        "id_proof_filename": body.id_proof_filename,
        "save_id_to_profile": body.save_id_to_profile,
        "meal_preference": body.meal_preference,
        "passport_number": body.passport_number,
        "passport_expiry": body.passport_expiry,
    }


@router.post("/id-proof", dependencies=[Depends(require_permission("submit_claim"))])
async def upload_id_proof(
    file: UploadFile = File(...),
    claims: dict = Depends(get_current_claims),
) -> dict:
    """Upload a copy of your ID for a travel request; the request then refers to it by `ref`."""
    from app.services.travel_id_proof_service import store_id_proof

    return await store_id_proof(int(claims["sub"]), file)


@router.get("/id-proof/last", dependencies=[Depends(require_permission("submit_claim"))])
async def last_id_proof(claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)) -> dict:
    """What a new request is filled in with: your profile's ID and meal preference, your last
    passport, and the profile's ID as `saved_id` (travel_id_proof_service.form_defaults)."""
    from app.services.travel_id_proof_service import form_defaults

    return await form_defaults(int(claims["sub"]), db)


@router.post(
    "/options/search",
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def search_options(
    body: TravelOptionSearchIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Real flight/train/bus options for one leg, in the traveler's allowed classes only (found
    with Google by Gemini; saved for a few hours so the same search isn't repeated)."""
    return await svc.search_travel_options(
        user_id=int(claims["sub"]),
        mode=body.mode,
        from_city=body.from_city,
        to_city=body.to_city,
        travel_date=body.travel_date,
        time_windows=body.time_windows,
        db=db,
    )


@router.post(
    "/request-with-exception",
    response_model=TravelRequestOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def create_request_with_exception(
    body: TravelRequestExceptionCreate,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    async with log_if_slow(f"travel request submission with exception (user {claims['sub']})"):
        row = await svc.create_travel_request_with_exception(
            user_id=int(claims["sub"]),
            trip_type=body.trip_type,
            travel_mode=body.travel_mode,
            from_city=body.from_city,
            to_city=body.to_city,
            travel_date=body.travel_date,
            return_date=body.return_date,
            travel_type=body.travel_type,
            project_code=body.project_code,
            purpose=body.purpose,
            notes=body.notes,
            legs=body.legs,
            leg_picks=body.leg_picks,
            traveller_id=_traveller_id(body),
            booked_by=body.booked_by,
            leg_booking=body.leg_booking,
            justification=body.justification,
            db=db,
        )
    return _build_request_out(row)


async def _with_changes(outs: list[TravelRequestOut], db: AsyncSession) -> None:
    """Each trip's open change (if any) and how many changes it has had (travel_change_service);
    its newest reported issue and whether one can be reported now (trip_issue_service)."""
    from app.services import travel_change_service as changes
    from app.services import trip_issue_service as issues

    ids = [o.id for o in outs]
    open_by_trip = await changes.open_changes_for(ids, db)
    counts = await changes.change_counts_for(ids, db)
    latest = await issues.latest_issues_for(ids, db)
    ranges = await issues.trip_date_ranges(ids, db)
    today = issues._today()
    for out in outs:
        out.open_change = changes.open_change_brief(open_by_trip.get(out.id))
        out.changes_count = counts.get(out.id, 0)
        issue = latest.get(out.id)
        out.issue = issues.issue_brief(issue)
        live = issue is not None and issue.status in issues.LIVE_ISSUE_STATUSES
        dates = ranges.get(out.id) or [d for d in (out.travel_date, out.return_date) if d]
        out.can_report_issue = (
            not live
            and out.open_change is None
            and issues.why_no_issue_on(out.status, dates, today) is None
        )


@router.get(
    "/my",
    response_model=list[TravelRequestListItemOut],
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def my_requests(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> list[TravelRequestListItemOut]:
    rows = await svc.list_travel_requests_for_employee(int(claims["sub"]), db)
    exceptions_by_request = await svc.get_latest_exceptions_for_requests([req.id for req, _ in rows], db)
    out: list[TravelRequestListItemOut] = []
    for req, tix in rows:
        tout = _build_request_out(req)
        exc_data = exceptions_by_request.get(req.id)
        if exc_data:
            tout.exception = TravelExceptionSummaryOut(**exc_data)
        t_out = TravelRequestTicketAttachmentOut.model_validate(tix) if tix else None
        out.append(TravelRequestListItemOut(request=tout, ticket=t_out))
    await _with_changes([o.request for o in out], db)
    return out


@router.get(
    "/manager/pending",
    response_model=list[DeskQueueItemOut],
    # The normal-flow approval chain is admin-configurable and can route a stage to any of
    # these roles, not just Reporting Manager (see list_pending_travel_requests_for_approver) —
    # matches the same broadened gate used on /approve and /reject.
    dependencies=[
        Depends(
            require_role(
                Role.REPORTING_MANAGER,
                Role.HRBP_HR,
                Role.PAYROLL,
                Role.FINANCE,
                Role.CEO,
                Role.GROUP_HEAD_HR,
                Role.ADMIN,
                # Anyone with the Manager setting, whatever their role (see rbac.is_manager).
                allow_managers=True,
            )
        )
    ],
)
async def manager_pending_requests(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> list[DeskQueueItemOut]:
    enriched = await svc.list_pending_travel_requests_for_approver(int(claims["sub"]), db)
    exceptions_by_request = await svc.get_latest_exceptions_for_requests(
        [e["request"].id for e in enriched], db
    )
    cards = await cards_for_users((e["request"].employee_user_id for e in enriched), db)
    out: list[DeskQueueItemOut] = []
    for e in enriched:
        tout = _build_request_out(e["request"])
        exc_data = exceptions_by_request.get(e["request"].id)
        if exc_data:
            tout.exception = TravelExceptionSummaryOut(**exc_data)
        out.append(
            DeskQueueItemOut(
                request=tout,
                employee_display_name=e["employee_display_name"],
                impact_level_code=e["impact_level_code"],
                sla_passed_over=e.get("sla_passed_over", []),
                employee_card=cards.get(e["request"].employee_user_id),
            )
        )
    return out


@router.get(
    "/manager/team-calendar",
    response_model=list[dict],
    dependencies=[Depends(require_permission("view_team_calendar"))],
)
async def manager_team_calendar(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    return await svc.list_team_travel_calendar(int(claims["sub"]), db)


@router.get(
    "/desk",
    response_model=list[DeskQueueItemOut],
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def desk_queue(
    db: AsyncSession = Depends(get_db),
) -> list[DeskQueueItemOut]:
    enriched = await svc.list_pending_travel_requests_for_desk(db)
    out = [
        DeskQueueItemOut(
            request=_build_request_out(e["request"]),
            employee_display_name=e["employee_display_name"],
            impact_level_code=e["impact_level_code"],
        )
        for e in enriched
    ]
    await _with_changes([o.request for o in out], db)
    return out


@router.get(
    "/desk/all",
    response_model=list[DeskQueueItemOut],
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def desk_all_requests(
    status: str | None = Query(None, description="Filter by travel_requests.status"),
    q: str | None = Query(None, description="Search cities, name, or email"),
    date_from: date | None = Query(None, description="Earliest travel date (inclusive)"),
    date_to: date | None = Query(None, description="Latest travel date (inclusive)"),
    impact_level: str | None = Query(None, description="Filter by impact level code, e.g. L3A"),
    db: AsyncSession = Depends(get_db),
) -> list[DeskQueueItemOut]:
    rows = await svc.list_all_travel_requests_for_desk(
        db=db,
        status_filter=status,
        q=q,
        date_from=date_from,
        date_to=date_to,
        impact_level=impact_level,
    )
    out = [
        DeskQueueItemOut(
            request=_build_request_out(row["request"]),
            employee_display_name=row["employee_display_name"],
            impact_level_code=row["impact_level_code"],
        )
        for row in rows
    ]
    await _with_changes([o.request for o in out], db)
    return out


@router.get(
    "/agent-email-configured",
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def agent_email_configured(db: AsyncSession = Depends(get_db)) -> dict:
    """Which travel agents have an email set in Admin -> Company Profile (flight, train), so the
    Travel Desk can offer "Send to flight agent" / "Send to train agent" without needing
    admin-only permissions itself. `configured`: either of them."""
    configured = await svc.agent_emails_configured(db)
    return {"configured": any(configured.values()), "flight": configured["FLIGHT"], "train": configured["TRAIN"]}


@router.get(
    "/entitlement-note",
    response_model=EntitlementNoteOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def entitlement_note(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> EntitlementNoteOut:
    data = await svc.entitlement_note_for_user(int(claims["sub"]), db)
    return EntitlementNoteOut(impact_level=data["impact_level"], text=data["text"])


@router.get(
    "/options",
    response_model=TravelOptionsOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def travel_options(db: AsyncSession = Depends(get_db)) -> TravelOptionsOut:
    """Active Project Code / Trip Purpose choices for the travel request form (admins manage
    them under Admin → Travel Options)."""
    rows = await svc.list_travel_options(db)
    return TravelOptionsOut(
        project_codes=[TravelOptionOut.model_validate(r) for r in rows if r.option_type == "PROJECT_CODE"],
        trip_purposes=[TravelOptionOut.model_validate(r) for r in rows if r.option_type == "TRIP_PURPOSE"],
    )


@router.get(
    "/expense-limits",
    response_model=CityExpenseLimitOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def city_expense_limits(
    city: str = Query(..., min_length=1, max_length=128),
    travel_date: date | None = Query(None, description="Defaults to today (IST)"),
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> CityExpenseLimitOut:
    """Travel-policy expense caps for a destination city at the caller's own impact level."""
    return CityExpenseLimitOut(**await svc.expense_limits_for_city(int(claims["sub"]), city, travel_date, db))


@router.get(
    "/city-suggestions",
    response_model=list[str],
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def city_suggestions(
    q: str = Query("", min_length=0, max_length=128),
    limit: int = Query(30, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[str]:
    return await svc.city_suggestions(q, limit, db)


@router.get(
    "/tickets/{ticket_id}",
    dependencies=[
        Depends(require_any_permission("submit_claim", "view_reports", "process_payments"))
    ],
)
async def ticket_details(
    ticket_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Details shown beside a ticket in the preview — same access rule as the file itself."""
    from fastapi.encoders import jsonable_encoder

    from app.models.travel_request import TravelRequestTicket

    ticket = await db.get(TravelRequestTicket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    await svc.assert_can_download_ticket(int(claims["sub"]), _role(claims), ticket, db)
    return jsonable_encoder(await svc.ticket_details(ticket, db))


@router.get(
    "/tickets/{ticket_id}/file",
    dependencies=[
        Depends(require_any_permission("submit_claim", "view_reports", "process_payments"))
    ],
)
async def download_ticket_file(
    ticket_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    from app.models.travel_request import TravelRequestTicket

    ticket = await db.get(TravelRequestTicket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    await svc.assert_can_download_ticket(int(claims["sub"]), _role(claims), ticket, db)
    content, ctype = await svc.read_ticket_bytes(ticket)
    return file_storage.file_response(content, media_type=ctype, filename=ticket.original_filename, inline=True)


@router.get(
    "/supporting-documents/{document_id}/file",
    dependencies=[
        Depends(
            require_any_permission("submit_claim", "view_travel_desk", "view_reports", "process_payments")
        )
    ],
)
async def download_supporting_document(
    document_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    from app.models.travel_request import TravelRequestSupportingDocument

    doc = await db.get(TravelRequestSupportingDocument, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    await svc.assert_can_download_supporting_document(int(claims["sub"]), _role(claims), doc, db)
    content = await file_storage.read(doc.storage_path)
    if content is None:
        raise HTTPException(status_code=404, detail="Document file missing on server")
    return file_storage.file_response(content, media_type=doc.content_type, filename=doc.original_filename, inline=True)


@router.get("/{request_id}/id-proof")
async def download_id_proof(
    request_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The traveller's ID on a request — for them, its approvers, the Travel Desk and admins
    (svc.assert_can_view_id_proof)."""
    from app.models.travel_request import TravelRequest
    from app.services.travel_id_proof_service import read_id_proof

    req = await db.get(TravelRequest, request_id)
    if req is None:
        raise HTTPException(status_code=404, detail="Travel request not found")
    await svc.assert_can_view_id_proof(req, int(claims["sub"]), _role(claims), db)
    content = await read_id_proof(req.employee_user_id, req.id_proof_ref)
    if content is None:
        raise HTTPException(status_code=404, detail="No ID is attached to this request")
    return file_storage.file_response(
        content,
        media_type=req.id_proof_content_type or "application/octet-stream",
        filename=req.id_proof_filename or req.id_proof_ref,
        inline=True,
    )


@router.get(
    "/{request_id}",
    response_model=TravelRequestListItemOut,
)
async def get_request(
    request_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestListItemOut:
    role = _role(claims)
    req, tix = await svc.get_travel_request_for_viewer(request_id, int(claims["sub"]), role, db)
    out = TravelRequestListItemOut(
        request=_build_request_out(req),
        ticket=TravelRequestTicketAttachmentOut.model_validate(tix) if tix else None,
    )
    await _with_changes([out.request], db)
    return out


@router.delete(
    "/{request_id}",
    response_model=TravelRequestOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def cancel_request(
    request_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    row = await svc.cancel_travel_request(request_id, int(claims["sub"]), db)
    return _build_request_out(row)


@router.post(
    "/{request_id}/desk-cancel",
    response_model=TravelRequestOut,
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def desk_cancel_trip(
    request_id: int,
    body: TravelDeskCancelIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    """Travel Desk: cancel a trip that hasn't started — with the agent or booked (svc.cancel_booked_trip)."""
    row = await svc.cancel_booked_trip(request_id, int(claims["sub"]), body.reason, db)
    return _build_request_out(row)


@router.get("/{request_id}/approval-chain")
async def approval_chain(
    request_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from app.services.workflow_service import get_travel_request_approval_chain

    req, _tix = await svc.get_travel_request_for_viewer(request_id, int(claims["sub"]), _role(claims), db)
    return await get_travel_request_approval_chain(req, db)


@router.post(
    "/{request_id}/approve",
    response_model=TravelRequestOut,
    # The normal-flow approval chain is admin-configurable (see workflow_service
    # TRAVEL_REQUEST_DEFAULT_STAGES / category_overrides.TRAVEL_REQUEST) and can route a stage
    # to any of these roles, not just Reporting Manager — the exact role actually required for
    # whichever stage is currently active is enforced inside approve_travel_request_stage.
    dependencies=[
        Depends(
            require_role(
                Role.REPORTING_MANAGER,
                Role.HRBP_HR,
                Role.PAYROLL,
                Role.FINANCE,
                Role.CEO,
                Role.GROUP_HEAD_HR,
                Role.ADMIN,
                # Anyone with the Manager setting, whatever their role (see rbac.is_manager).
                allow_managers=True,
            )
        )
    ],
)
async def approve_request(
    request_id: int,
    body: TravelApproveIn | None = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    role = _role(claims)
    comment = (body.comment or "").strip() or None if body else None
    row = await svc.approve_travel_request(request_id, int(claims["sub"]), role, db, comment=comment)
    return _build_request_out(row)


@router.post(
    "/{request_id}/reject",
    response_model=TravelRequestOut,
    dependencies=[
        Depends(
            require_role(
                Role.REPORTING_MANAGER,
                Role.HRBP_HR,
                Role.PAYROLL,
                Role.FINANCE,
                Role.CEO,
                Role.GROUP_HEAD_HR,
                Role.ADMIN,
                # Anyone with the Manager setting, whatever their role (see rbac.is_manager).
                allow_managers=True,
            )
        )
    ],
)
async def reject_request(
    request_id: int,
    body: TravelRejectIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    role = _role(claims)
    row = await svc.reject_travel_request(request_id, int(claims["sub"]), role, body.reason, db)
    return _build_request_out(row)


@router.post(
    "/{request_id}/upload-ticket",
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def upload_ticket(
    request_id: int,
    file: Annotated[UploadFile, File(...)],
    leg_sequence: Annotated[int, Form()] = 1,
    pnr_or_booking_ref: Annotated[str | None, Form()] = None,
    provider: Annotated[str | None, Form()] = None,
    notes_for_employee: Annotated[str | None, Form()] = None,
    # Required (checked in the service, so a missing one gets the same plain message as ₹0).
    ticket_amount: Annotated[str | None, Form()] = None,
    # The other legs the same ticket covers: JSON [{"seq": 2, "ticket_amount": "0"}] (shared_ticket).
    also_legs: Annotated[str | None, Form()] = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    payload = {
        "pnr_or_booking_ref": pnr_or_booking_ref,
        "provider": provider,
        "notes_for_employee": notes_for_employee,
        "ticket_amount": ticket_amount,
    }
    req, ticket, trip = await svc.upload_ticket_for_request(
        request_id=request_id,
        uploader_user_id=int(claims["sub"]),
        file=file,
        payload=payload,
        leg_sequence=leg_sequence,
        db=db,
        also_legs=parse_also_legs(also_legs, leg_sequence),
    )
    return {
        "request": _build_request_out(req).model_dump(),
        "ticket": TravelRequestTicketAttachmentOut.model_validate(ticket).model_dump(),
        "trip_id": trip.id,
    }


@router.post(
    "/{request_id}/read-ticket",
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def read_ticket(
    request_id: int,
    file: Annotated[UploadFile, File(...)],
    leg_sequence: Annotated[int, Form()] = 1,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Reads a ticket before it's uploaded: PNR, provider, route and date, plus a warning if it
    looks like it's for another leg. Nothing is stored."""
    return await svc.read_ticket_for_leg(request_id=request_id, leg_sequence=leg_sequence, file=file, db=db)


@router.post(
    "/{request_id}/self-tickets/upload",
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def upload_self_ticket(
    request_id: int,
    file: Annotated[UploadFile, File(...)],
    leg_sequence: Annotated[int, Form()] = 1,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Your approved self-booked trip: saves one leg's ticket and reads it (booking reference,
    airline/railway/operator, fare) for you to check. Submit them all with /self-tickets."""
    from app.services.self_booked_travel_service import upload_and_read_ticket

    return await upload_and_read_ticket(
        request_id=request_id, user_id=int(claims["sub"]), leg_sequence=leg_sequence, file=file, db=db
    )


@router.post(
    "/{request_id}/self-tickets",
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def submit_self_tickets(
    request_id: int,
    body: SelfTicketsSubmitIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Your checked tickets, one for every leg: the trip is booked and HRBPs are told. With
    `claim_fares`, a travel claim for the fares is created and submitted too; `claim` says what
    happened to it."""
    from app.services.self_booked_travel_service import submit_self_tickets as submit

    row, claim = await submit(
        request_id=request_id, user_id=int(claims["sub"]), tickets=body.tickets, db=db, claim_fares=body.claim_fares
    )
    return {
        "request": _build_request_out(row).model_dump(mode="json"),
        "claim": SelfTicketClaimOut(**claim).model_dump() if claim else None,
    }


# ---- Tickets an approved trip change left to cancel or reschedule (travel_ticket_task_service):
# company tickets by the Travel Desk (bus tickets, or for an agent), the traveller's own by them.


@router.post(
    "/{request_id}/tasks/{task_id}/cancel",
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def desk_cancel_ticket(
    request_id: int,
    task_id: int,
    charges: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from app.services.travel_ticket_task_service import desk_cancel

    task = await desk_cancel(
        request_id=request_id, task_id=task_id, user_id=int(claims["sub"]), charges=charges, note=note, db=db
    )
    req = await svc._reload_travel_request_with_legs(request_id, db)
    return {"task": task, "request": _build_request_out(req).model_dump(mode="json")}


@router.post(
    "/{request_id}/tasks/{task_id}/reschedule",
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def desk_reschedule_ticket(
    request_id: int,
    task_id: int,
    file: Annotated[UploadFile, File(...)],
    charges: Annotated[str | None, Form()] = None,
    pnr_or_booking_ref: Annotated[str | None, Form()] = None,
    provider: Annotated[str | None, Form()] = None,
    notes_for_employee: Annotated[str | None, Form()] = None,
    ticket_amount: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The new ticket for a rescheduled company leg, with the charges (read it first with
    /read-ticket and the task's leg_sequence)."""
    from app.services.travel_ticket_task_service import desk_reschedule

    payload = {
        "pnr_or_booking_ref": pnr_or_booking_ref,
        "provider": provider,
        "notes_for_employee": notes_for_employee,
        "ticket_amount": ticket_amount,
    }
    req, ticket, trip = await desk_reschedule(
        request_id=request_id, task_id=task_id, user_id=int(claims["sub"]), charges=charges,
        file=file, payload=payload, note=note, db=db,
    )
    return {
        "request": _build_request_out(req).model_dump(mode="json"),
        "ticket": TravelRequestTicketAttachmentOut.model_validate(ticket).model_dump(mode="json"),
        "trip_id": trip.id,
    }


@router.post(
    "/{request_id}/self-tasks/{task_id}/read-ticket",
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def read_own_new_ticket(
    request_id: int,
    task_id: int,
    file: Annotated[UploadFile, File(...)],
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Your new ticket for a leg you're rescheduling: saved and read for you to check, then sent
    with /self-tasks/{task_id}/reschedule."""
    from app.services.travel_ticket_task_service import read_own_new_ticket as read

    return await read(request_id=request_id, user_id=int(claims["sub"]), task_id=task_id, file=file, db=db)


@router.post(
    "/{request_id}/self-tasks/{task_id}/cancel",
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def cancel_own_ticket(
    request_id: int,
    task_id: int,
    charges: Annotated[str | None, Form()] = None,
    receipt: Annotated[UploadFile | None, File()] = None,
    claim: Annotated[bool, Form()] = False,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """You cancelled a ticket you booked yourself: the charges (and their receipt when above ₹0).
    With `claim` the receipt goes in Upload Invoice for your travel claim."""
    from app.services.travel_ticket_task_service import cancel_own_ticket as cancel

    out = await cancel(
        request_id=request_id, user_id=int(claims["sub"]), task_id=task_id, charges=charges, receipt=receipt,
        claim=claim, db=db,
    )
    out["request"] = _build_request_out(await svc._reload_travel_request_with_legs(request_id, db)).model_dump(
        mode="json"
    )
    return out


@router.post(
    "/{request_id}/self-tasks/{task_id}/reschedule",
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def reschedule_own_ticket(
    request_id: int,
    task_id: int,
    charges: Annotated[str | None, Form()] = None,
    # The new ticket as /read-ticket saved it, with the details you checked.
    ticket_ref: Annotated[str | None, Form()] = None,
    ticket_filename: Annotated[str | None, Form()] = None,
    pnr: Annotated[str | None, Form()] = None,
    provider: Annotated[str | None, Form()] = None,
    amount: Annotated[str | None, Form()] = None,
    receipt: Annotated[UploadFile | None, File()] = None,
    claim: Annotated[bool, Form()] = False,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Your new ticket for a leg you booked yourself, in place of the old one, with the charges (and
    their receipt when above ₹0). With `claim` the new ticket and the receipt go in Upload Invoice."""
    from app.services.travel_ticket_task_service import reschedule_own_ticket as reschedule

    out = await reschedule(
        request_id=request_id, user_id=int(claims["sub"]), task_id=task_id, charges=charges,
        ticket={"ref": ticket_ref, "filename": ticket_filename, "pnr": pnr, "provider": provider, "amount": amount},
        receipt=receipt, claim=claim, db=db,
    )
    out["request"] = _build_request_out(await svc._reload_travel_request_with_legs(request_id, db)).model_dump(
        mode="json"
    )
    return out


@router.post(
    "/{request_id}/send-to-agent",
    response_model=TravelRequestOut,
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def send_to_agent(
    request_id: int,
    mode: str = Query(..., description="FLIGHT (the flight agent) or TRAIN (the train agent)"),
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TravelRequestOut:
    """Emails that travel agent a one-time /book/{token} link for their legs of this request (see
    svc.send_travel_request_to_agent). Same button sends the first link and any later resend — a
    resend replaces that agent's previous link, so their older emailed one stops working
    immediately."""
    row = await svc.send_travel_request_to_agent(
        request_id=request_id, mode=mode, sent_by_user_id=int(claims["sub"]), db=db
    )
    return _build_request_out(row)


@router.delete(
    "/supporting-documents/{document_id}",
    status_code=204,
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def remove_supporting_document(
    document_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Travel Desk: remove an additional document added by mistake (svc.remove_supporting_document)."""
    await svc.remove_supporting_document(document_id=document_id, actor_user_id=int(claims["sub"]), db=db)


@router.post(
    "/{request_id}/supporting-documents",
    response_model=SupportingDocumentUploadOut,
    dependencies=[Depends(require_permission("view_travel_desk"))],
)
async def upload_supporting_document(
    request_id: int,
    file: Annotated[UploadFile, File(...)],
    description: Annotated[str | None, Form()] = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> SupportingDocumentUploadOut:
    doc, request_status = await svc.upload_supporting_document(
        request_id=request_id,
        uploader_user_id=int(claims["sub"]),
        file=file,
        description=description,
        db=db,
    )
    return SupportingDocumentUploadOut(
        **TravelRequestSupportingDocumentOut.model_validate(doc).model_dump(), request_status=request_status
    )
