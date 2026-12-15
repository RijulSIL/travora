"""IT admin edits of someone's travel request or claim — see admin_edit_service. The "edit_requests"
permission (IT Admin by default); saving also needs a verified sign-in, like the other admin
actions on requests. The proof of an edit opens for whoever can edit, or read the audit log.

Saving is multipart: `data` (the edited request as JSON), `reason`, and an optional `proof` file.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.database import get_db
from app.core.rbac import get_current_claims, require_any_permission, require_mfa, require_permission
from app.schemas.travel_request import LegBookingIn, LegPickIn, TravelOptionSearchIn, TravelRequestLegIn
from app.services import admin_edit_service as svc

router = APIRouter(prefix="/admin/request-edits", tags=["admin-request-edits"])

_READ = [Depends(require_permission(svc.EDIT_PERMISSION))]
_ACT = [Depends(require_permission(svc.EDIT_PERMISSION)), Depends(require_mfa)]


class TravelRequestEditIn(BaseModel):
    """The whole trip as it should be (the edit form sends every field, changed or not)."""

    trip_type: str = "ONE_WAY"
    travel_mode: str
    from_city: str | None = Field(default=None, max_length=128)
    to_city: str | None = Field(default=None, max_length=128)
    travel_date: date | None = None
    return_date: date | None = None
    legs: list[TravelRequestLegIn] = Field(default_factory=list, max_length=12)
    leg_picks: list[LegPickIn] = Field(default_factory=list, max_length=12)
    travel_type: str = "NON_PROJECT"
    project_code: str | None = Field(default=None, max_length=128)
    purpose: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=4000)
    id_name: str | None = Field(default=None, max_length=255)
    id_type: str | None = Field(default=None, max_length=32)
    meal_preference: str | None = Field(default=None, max_length=16)
    passport_number: str | None = Field(default=None, max_length=32)
    passport_expiry: date | None = None
    # COMPANY / SELF for the whole trip, or MIXED with each leg's choice in `leg_booking` (legs
    # numbered 1..N in travel order, as on the form).
    booked_by: str = Field(default="COMPANY", max_length=16)
    leg_booking: list[LegBookingIn] = Field(default_factory=list, max_length=50)


class BillEditIn(BaseModel):
    invoice_id: int
    # vendor_name / invoice_number / invoice_date / grand_total (or grand_total_inr_estimate) / nights
    fields: dict[str, str | None] = Field(default_factory=dict)
    # line item id -> expense category id
    line_categories: dict[int, int | None] = Field(default_factory=dict)


class ClaimEditIn(BaseModel):
    """The claim as it should be: its details (by claim type), every bill that stays on it (and any
    added), the trip it's linked to, and corrections to its bills."""

    invoice_ids: list[int] = Field(default_factory=list, max_length=30)
    trip_ids: list[int] = Field(default_factory=list, max_length=12)
    trip_purpose: str | None = Field(default=None, max_length=255)
    travel_type: str | None = Field(default=None, max_length=16)
    project_code: str | None = Field(default=None, max_length=128)
    office_location: str | None = Field(default=None, max_length=255)
    from_city: str | None = Field(default=None, max_length=128)
    destination_city: str | None = Field(default=None, max_length=128)
    departure_date: date | None = None
    return_date: date | None = None
    description: str | None = None
    remarks: str | None = None
    invoices: list[BillEditIn] = Field(default_factory=list, max_length=30)


def _parse(model: type[BaseModel], data: str):
    try:
        return model.model_validate(json.loads(data or "{}"))
    except (ValueError, ValidationError) as exc:
        detail = "The changes couldn't be read"
        if isinstance(exc, ValidationError) and exc.errors():
            first = exc.errors()[0]
            detail = f"{'.'.join(str(p) for p in first.get('loc', ()))}: {first.get('msg')}"
        raise HTTPException(status_code=422, detail=detail) from None


async def _proof(proof: UploadFile | None) -> dict | None:
    if proof is None or not (proof.filename or ""):
        return None
    return svc.check_proof(proof.filename, await proof.read())


# ------------------------------------------------------------------ travel requests


@router.get("/travel/{request_id}", dependencies=_READ)
async def travel_request_form(
    request_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> dict:
    return jsonable_encoder(await svc.travel_edit_form(request_id, int(claims["sub"]), db))


@router.post("/travel/{request_id}", dependencies=_ACT)
async def edit_travel_request(
    request_id: int,
    data: Annotated[str, Form()],
    reason: Annotated[str, Form()],
    proof: Annotated[UploadFile | None, File()] = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    payload = _parse(TravelRequestEditIn, data)
    result = await svc.edit_travel_request(
        request_id=request_id,
        data=payload,
        reason=reason,
        proof=await _proof(proof),
        actor_id=int(claims["sub"]),
        db=db,
    )
    req = result.pop("request")
    return jsonable_encoder(
        {**result, "reference": svc.travel_reference(req.id), "status": req.status, "booked_by": req.booked_by}
    )


@router.post("/travel/{request_id}/search-options", dependencies=_READ)
async def search_options_for_traveller(
    request_id: int,
    body: TravelOptionSearchIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Flights for a leg of the trip being edited, in the classes the traveller (not the admin) may
    book — the same search their own form uses."""
    from app.services.travel_request_service import search_travel_options

    req = svc.check_travel_editable(await svc.load_travel_request(request_id, db), int(claims["sub"]))
    return await search_travel_options(
        user_id=req.employee_user_id,
        mode=body.mode,
        from_city=body.from_city,
        to_city=body.to_city,
        travel_date=body.travel_date,
        time_windows=body.time_windows,
        db=db,
    )


# ------------------------------------------------------------------ claims


@router.get("/claims/{claim_id}", dependencies=_READ)
async def claim_form(
    claim_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> dict:
    return jsonable_encoder(await svc.claim_edit_form(claim_id, int(claims["sub"]), db))


@router.post("/claims/{claim_id}", dependencies=_ACT)
async def edit_claim(
    claim_id: int,
    data: Annotated[str, Form()],
    reason: Annotated[str, Form()],
    proof: Annotated[UploadFile | None, File()] = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    payload = _parse(ClaimEditIn, data)
    return jsonable_encoder(
        await svc.edit_claim(
            claim_id=claim_id,
            data=payload,
            reason=reason,
            proof=await _proof(proof),
            actor_id=int(claims["sub"]),
            db=db,
        )
    )


# ------------------------------------------------------------------ proofs


@router.get(
    "/{edit_id}/proof",
    dependencies=[Depends(require_any_permission(svc.EDIT_PERMISSION, "export_audit"))],
)
async def edit_proof(edit_id: int, db: AsyncSession = Depends(get_db)) -> Response:
    content, content_type, filename = await svc.read_proof(edit_id, db)
    return file_storage.file_response(content, media_type=content_type, filename=filename, inline=True)
