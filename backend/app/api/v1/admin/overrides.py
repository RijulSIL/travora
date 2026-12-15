from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import (
    get_current_claims,
    holds_permission,
    require_any_permission,
    require_mfa,
    require_permission,
)
from app.services import override_service as svc
from app.services.admin_edit_service import EDIT_PERMISSION
from app.services.travel_request_deletion_service import DELETE_PERMISSION as DELETE_TRAVEL_PERMISSION

# Admin override of stuck approvals (Admin -> Stuck items, and the Override panel on a claim) —
# see app.services.override_service. IT Admin by default; acting also needs a verified sign-in.
router = APIRouter(prefix="/admin/overrides", tags=["admin-overrides"])

_READ = [Depends(require_permission(svc.OVERRIDE_PERMISSION))]
_ACT = [Depends(require_permission(svc.OVERRIDE_PERMISSION)), Depends(require_mfa)]


class OverrideIn(BaseModel):
    action: str = Field(..., description="approve, reject, send_back, skip or approve_all")
    reason: str = Field(..., max_length=2000)


def _kind(kind: str) -> str:
    if kind not in svc.KINDS:
        raise HTTPException(status_code=404, detail="Unknown kind of item")
    return kind


@router.get("", dependencies=_READ)
async def waiting_items(db: AsyncSession = Depends(get_db)) -> list:
    """Every claim, travel request and relocation request waiting on an approver."""
    return jsonable_encoder(await svc.list_waiting(db))


@router.get("/{kind}/{item_id}", dependencies=_READ)
async def waiting_item(kind: str, item_id: int, db: AsyncSession = Depends(get_db)) -> dict | None:
    """Where one item is waiting (null when there's nothing to override)."""
    waiting = await svc.waiting_on(_kind(kind), item_id, db)
    return jsonable_encoder(waiting.out()) if waiting else None


@router.get(
    "/{kind}/{item_id}/details",
    dependencies=[
        Depends(require_any_permission(svc.OVERRIDE_PERMISSION, DELETE_TRAVEL_PERMISSION, EDIT_PERMISSION))
    ],
)
async def item_details(
    kind: str, item_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> dict:
    """Everything about one item, as its approvers see it — so an admin overriding a step knows
    what they're deciding. A travel request as in Pending approvals (the trip, the traveller's
    picks and ID, notes, its exception), a claim as on its review page (amounts, expenses, trip,
    exceptions), a relocation request as its approvers see it. Whoever can delete travel requests
    (but not override) sees travel requests only — what they'd be deleting."""
    if kind != "travel" and not await holds_permission(claims, svc.OVERRIDE_PERMISSION, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.auth import User
    from app.models.reimbursement import ClaimDraft
    from app.models.relocation import RelocationRequest
    from app.models.travel_request import TravelRequest

    kind = _kind(kind)
    if kind == "travel":
        from app.api.v1.travel_requests import _build_request_out
        from app.schemas.travel_request import TravelExceptionSummaryOut
        from app.services import travel_request_service as trs

        req = (
            await db.execute(
                select(TravelRequest)
                .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
                .where(TravelRequest.id == item_id)
            )
        ).scalar_one_or_none()
        if req is None:
            raise HTTPException(status_code=404, detail="Travel request not found")
        out = _build_request_out(req)
        exception = (await trs.get_latest_exceptions_for_requests([req.id], db)).get(req.id)
        if exception:
            out.exception = TravelExceptionSummaryOut(**exception)
        owner = await db.get(User, req.employee_user_id)
        entitlement = await trs.travel_entitlement(req.employee_user_id, db)
        return jsonable_encoder(
            {
                "kind": kind,
                "request": out,
                "employee_name": (owner.full_name or owner.email) if owner else None,
                "entitlement_text": trs.entitlement_note_text(entitlement),
            }
        )
    if kind == "travel_change":
        # A change to a trip, as its approvers see it: each leg before → after, the reason and the route.
        from app.services import travel_change_service as changes

        change = await changes.load_change(item_id, db)
        return jsonable_encoder({"kind": kind, "change": await changes.change_out(change, db)})
    if kind == "claim":
        from app.api.v1.claim_workflow import claim_detail_payload
        from app.services.workflow_service import get_approval_chain

        claim = await db.get(ClaimDraft, item_id)
        if claim is None:
            raise HTTPException(status_code=404, detail="Claim not found")
        chain = await get_approval_chain(claim, db)
        return jsonable_encoder(
            {
                "kind": kind,
                "claim": await claim_detail_payload(claim, db),
                "exceptions": chain.get("exceptions") or [],
                "awaiting_exceptions": bool(chain.get("awaiting_exceptions")),
            }
        )
    from app.services.relocation_service import relocation_summary

    row = await db.get(RelocationRequest, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Relocation request not found")
    return jsonable_encoder({"kind": kind, "row": await relocation_summary(row, db)})


@router.post("/{kind}/{item_id}", dependencies=_ACT)
async def override_item(
    kind: str,
    item_id: int,
    payload: OverrideIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    after = await svc.override(_kind(kind), item_id, payload.action, payload.reason, int(claims["sub"]), db)
    return {"waiting": jsonable_encoder(after)}
