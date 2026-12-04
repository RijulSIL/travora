from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import require_permission
from app.services.override_service import OVERRIDE_PERMISSION
from app.services.request_listing_service import travel_and_relocation_rows

# All Requests (IT Admin): every travel request and relocation request, alongside every claim —
# see request_listing_service. Whoever can override approvals sees them, as on Stuck items before.
router = APIRouter(prefix="/admin/requests", tags=["admin-requests"])


@router.get("", dependencies=[Depends(require_permission(OVERRIDE_PERMISSION))])
async def all_requests(db: AsyncSession = Depends(get_db)) -> list:
    return jsonable_encoder(await travel_and_relocation_rows(db))
