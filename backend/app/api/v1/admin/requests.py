from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, holds_permission, require_any_permission
from app.services.admin_edit_service import EDIT_PERMISSION
from app.services.override_service import OVERRIDE_PERMISSION
from app.services.request_listing_service import travel_and_relocation_rows
from app.services.travel_request_deletion_service import DELETE_PERMISSION as DELETE_TRAVEL_PERMISSION

# All Requests (IT Admin): every travel request and relocation request, alongside every claim —
# see request_listing_service. Whoever can override approvals sees them, as on Stuck items before;
# whoever can only delete or edit travel requests sees just the travel requests.
router = APIRouter(prefix="/admin/requests", tags=["admin-requests"])


@router.get(
    "",
    dependencies=[Depends(require_any_permission(OVERRIDE_PERMISSION, DELETE_TRAVEL_PERMISSION, EDIT_PERMISSION))],
)
async def all_requests(claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)) -> list:
    rows = await travel_and_relocation_rows(db)
    if not await holds_permission(claims, OVERRIDE_PERMISSION, db):
        rows = [row for row in rows if row["kind"] == "travel"]
    return jsonable_encoder(rows)
