"""Trip issues (trip_issue_service): the traveller reports a problem with a trip that's partly or
fully travelled; IT Admin ("edit_requests") reopens it for one change, or closes it with a reply."""

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, require_mfa, require_permission
from app.services import trip_issue_service as svc
from app.services.admin_edit_service import EDIT_PERMISSION

router = APIRouter(prefix="/travel-requests", tags=["trip-issues"])
admin_router = APIRouter(prefix="/admin/trip-issues", tags=["trip-issues"])

# The same people, and the same verified sign-in, as IT admin edits of a trip.
_ACT = [Depends(require_permission(EDIT_PERMISSION)), Depends(require_mfa)]


class TripIssueIn(BaseModel):
    description: str = Field(min_length=1, max_length=svc.TEXT_MAX)


class IssueReopenIn(BaseModel):
    note: str | None = Field(default=None, max_length=svc.TEXT_MAX)


class IssueCloseIn(BaseModel):
    reply: str = Field(min_length=1, max_length=svc.TEXT_MAX)


@router.post("/{request_id}/issues", dependencies=[Depends(require_permission("submit_claim"))])
async def report_issue(
    request_id: int,
    body: TripIssueIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    issue = await svc.raise_issue(request_id, int(claims["sub"]), body.description, db)
    return jsonable_encoder(svc.issue_brief(issue))


@admin_router.post("/{issue_id}/reopen", dependencies=_ACT)
async def reopen_issue(
    issue_id: int,
    body: IssueReopenIn | None = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    issue = await svc.reopen_issue(issue_id, int(claims["sub"]), body.note if body else None, db)
    return jsonable_encoder(svc.issue_brief(issue))


@admin_router.post("/{issue_id}/close", dependencies=_ACT)
async def close_issue(
    issue_id: int,
    body: IssueCloseIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    issue = await svc.close_issue(issue_id, int(claims["sub"]), body.reply, db)
    return jsonable_encoder(svc.issue_brief(issue))
