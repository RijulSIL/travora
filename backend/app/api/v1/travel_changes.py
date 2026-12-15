"""Changes to an approved or booked trip (travel_change_service): the traveller's change form,
asking for a change and withdrawing it; a trip's changes; and the approvers' queue and decisions.

Registered before travel_requests' router, so /travel-requests/changes/... is never read as a
request id."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, holds_permission, require_permission, require_role
from app.models.auth import Role
from app.schemas.travel_request import TravelApproveIn, TravelChangeIn, TravelRejectIn
from app.services import travel_change_service as svc
from app.services.employee_card_service import attach_cards

router = APIRouter(prefix="/travel-requests", tags=["travel-changes"])

# The same people as a trip's own approve / reject (the route is admin-configurable; the exact role
# of the step that's open is checked in the service).
_APPROVERS = Depends(
    require_role(
        Role.REPORTING_MANAGER,
        Role.HRBP_HR,
        Role.PAYROLL,
        Role.FINANCE,
        Role.CEO,
        Role.GROUP_HEAD_HR,
        Role.ADMIN,
        allow_managers=True,
    )
)


# All Requests: whoever can override approvals, edit or delete trips sees a trip's changes too.
_ADMIN_VIEWERS = ("override_approvals", "edit_requests", "delete_travel_requests")


def _role(claims: dict) -> Role:
    try:
        return Role(claims.get("role"))
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Forbidden") from exc


@router.get("/changes/pending", dependencies=[_APPROVERS])
async def pending_changes(claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await attach_cards(await svc.list_pending_changes_for_approver(int(claims["sub"]), db), db)


@router.post("/changes/{change_id}/approve", dependencies=[_APPROVERS])
async def approve_change(
    change_id: int,
    body: TravelApproveIn | None = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    comment = ((body.comment or "").strip() or None) if body else None
    change = await svc.approve_change_stage(change_id, int(claims["sub"]), comment, db)
    return await svc.change_out(change, db)


@router.post("/changes/{change_id}/reject", dependencies=[_APPROVERS])
async def reject_change(
    change_id: int,
    body: TravelRejectIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    change = await svc.reject_change_stage(change_id, int(claims["sub"]), body.reason, db)
    return await svc.change_out(change, db)


@router.post("/changes/{change_id}/withdraw", dependencies=[Depends(require_permission("submit_claim"))])
async def withdraw_change(
    change_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> dict:
    change = await svc.withdraw_change(change_id, int(claims["sub"]), db)
    return await svc.change_out(change, db)


@router.get("/{request_id}/change-form", dependencies=[Depends(require_permission("submit_claim"))])
async def change_form(
    request_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> dict:
    return await svc.change_form(request_id, int(claims["sub"]), db)


@router.post("/{request_id}/changes", dependencies=[Depends(require_permission("submit_claim"))])
async def ask_for_change(
    request_id: int,
    body: TravelChangeIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    change = await svc.submit_change(request_id, int(claims["sub"]), body.reason, body.legs, db)
    return await svc.change_out(change, db)


@router.get("/{request_id}/changes")
async def trip_changes(
    request_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    # Whoever can open the trip; and on All Requests, whoever can override, edit or delete trips.
    try:
        await svc.assert_can_view_trip_changes(request_id, int(claims["sub"]), _role(claims), db)
    except HTTPException as exc:
        if exc.status_code != 403 or not any(
            [await holds_permission(claims, perm, db) for perm in _ADMIN_VIEWERS]
        ):
            raise
    return await svc.changes_for_trip(request_id, db)
