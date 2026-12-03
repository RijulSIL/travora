"""Public, unauthenticated: an admin's private link to talk to the travel agents about one trip —
/public/agent-messages/{token} (see agent_conversation_service).

Like the agent's booking link, the token is the only credential: NO route here depends on
get_current_claims or a permission check, and every route resolves the trip and the admin SOLELY
through agent_conversation_service.resolve_admin_link — never from an id the client sends. An
unknown token, one whose user is no longer an active admin, or a trip no longer being booked all
answer with the same generic 404.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.database import get_db
from app.services import agent_conversation_service as conv
from app.services import traveller_share_service as shares

router = APIRouter(prefix="/public/agent-messages", tags=["public-agent-messages"])


class ChooseOptionIn(BaseModel):
    message_id: int
    option_index: int = Field(..., ge=0)
    body: str | None = Field(None, max_length=conv.MAX_BODY_CHARS)


class ShareIn(BaseModel):
    message_id: int
    note: str | None = Field(None, max_length=shares.MAX_NOTE_CHARS)


@router.get("/{token}")
async def conversations(token: str, db: AsyncSession = Depends(get_db)) -> dict:
    return await conv.admin_conversations(token, db)


@router.post("/{token}/messages")
async def send_message(
    token: str,
    mode: Annotated[str, Form()],
    body: Annotated[str | None, Form()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
    from_share_id: Annotated[int | None, Form()] = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """`from_share_id`: this message passes on the traveller's reply (see traveller_share_service)."""
    return await conv.admin_post_message(token, mode, body, files, db, from_share_id=from_share_id)


@router.post("/{token}/choose")
async def choose_option(token: str, payload: ChooseOptionIn, db: AsyncSession = Depends(get_db)) -> dict:
    """"Book this one" on an option the agent offered."""
    return await conv.admin_choose_option(token, payload.message_id, payload.option_index, payload.body, db)


@router.post("/{token}/share")
async def share_with_traveller(token: str, payload: ShareIn, db: AsyncSession = Depends(get_db)) -> dict:
    """"Send to employee" on one of the agent's messages."""
    return await shares.admin_share(token, payload.message_id, payload.note, db)


@router.get("/{token}/files/{file_id}")
async def message_file(token: str, file_id: int, db: AsyncSession = Depends(get_db)) -> Response:
    content, filename, content_type = await conv.admin_file(token, file_id, db)
    return file_storage.file_response(content, media_type=content_type, filename=filename, inline=True)
