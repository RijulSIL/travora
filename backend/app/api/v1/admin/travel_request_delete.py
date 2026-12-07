from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, require_mfa, require_permission
from app.services.travel_request_deletion_service import DELETE_PERMISSION, delete_travel_request_for_good

# Deleting a travel request for good (All Requests → a trip → Delete for good) — see
# travel_request_deletion_service. IT Admin by default; it also needs a verified sign-in.
router = APIRouter(prefix="/admin/travel-requests", tags=["admin-travel-requests"])


class DeleteTravelRequestIn(BaseModel):
    reason: str = Field(..., max_length=2000)


@router.post(
    "/{request_id}/delete",
    status_code=204,
    dependencies=[Depends(require_permission(DELETE_PERMISSION)), Depends(require_mfa)],
)
async def delete_travel_request(
    request_id: int,
    payload: DeleteTravelRequestIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_travel_request_for_good(request_id, payload.reason, int(claims["sub"]), db)
