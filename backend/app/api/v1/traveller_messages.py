"""The traveller's side of "Send to employee" (traveller_share_service): the agent messages an
admin sent them about their own trips, their reply, and those messages' files.

Signed in; every route works only on the caller's own trips (the share is looked up through
travel_requests.employee_user_id = the caller), so there's no permission to check beyond that.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.database import get_db
from app.core.rbac import get_current_claims
from app.services import agent_conversation_service as conv
from app.services import traveller_share_service as shares

router = APIRouter(prefix="/traveller-messages", tags=["traveller-messages"])


class ReplyIn(BaseModel):
    body: str | None = Field(None, max_length=conv.MAX_BODY_CHARS)
    option_index: int | None = Field(None, ge=0)


@router.get("")
async def pending(claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)) -> list[dict]:
    """What's waiting for the caller's reply — the pop-up in Travora."""
    return await shares.traveller_pending(int(claims["sub"]), db)


@router.post("/{share_id}/reply")
async def reply(
    share_id: int, payload: ReplyIn, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> list[dict]:
    """The caller's reply (text and/or the option they'd prefer); returns what's still waiting."""
    return await shares.traveller_reply(int(claims["sub"]), share_id, payload.body, payload.option_index, db)


@router.get("/{share_id}/files/{file_id}")
async def message_file(
    share_id: int, file_id: int, claims: dict = Depends(get_current_claims), db: AsyncSession = Depends(get_db)
) -> Response:
    content, filename, content_type = await shares.traveller_file(int(claims["sub"]), share_id, file_id, db)
    return file_storage.file_response(content, media_type=content_type, filename=filename, inline=True)
