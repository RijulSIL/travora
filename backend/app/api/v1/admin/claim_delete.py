from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, require_mfa, require_permission
from app.services.claim_deletion_service import DELETE_PERMISSION, delete_claim_for_good

# Deleting a claim for good (a claim's page → Delete claim) — see claim_deletion_service. IT Admin
# by default; it also needs a verified sign-in, like an override.
router = APIRouter(prefix="/admin/claims", tags=["admin-claims"])


class DeleteClaimIn(BaseModel):
    reason: str = Field(..., max_length=2000)


@router.post(
    "/{claim_id}/delete",
    status_code=204,
    dependencies=[Depends(require_permission(DELETE_PERMISSION)), Depends(require_mfa)],
)
async def delete_claim(
    claim_id: int,
    payload: DeleteClaimIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_claim_for_good(claim_id, payload.reason, int(claims["sub"]), db)
