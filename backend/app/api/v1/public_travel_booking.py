"""Public, unauthenticated travel-agent booking link: GET/POST /public/travel-booking/{token}.

The emailed link itself is the only credential — there's no login, no account for the travel
agent. NO route in this router depends on get_current_claims or any permission check. Every route
takes the token as its only identifying input and resolves the travel request SOLELY through
svc.resolve_agent_booking_request / the functions built on it — never through a request id,
employee id, or anything else a client could supply. An unknown token, one superseded by a resend,
or a request that's no longer bookable all answer with the same generic 404 (see that function's
docstring), so this surface never reveals anything about a real token or request to someone
without it.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.database import get_db
from app.schemas.travel_request import PublicAgentBookingOut
from app.services import agent_conversation_service as conv
from app.services import travel_request_service as svc
from app.services.shared_ticket import parse_also_legs

router = APIRouter(prefix="/public/travel-booking", tags=["public-travel-booking"])


@router.get("/{token}", response_model=PublicAgentBookingOut)
async def agent_booking_detail(token: str, db: AsyncSession = Depends(get_db)) -> PublicAgentBookingOut:
    return PublicAgentBookingOut(**await svc.agent_booking_summary(token, db))


@router.get("/{token}/id-proof")
async def agent_id_proof(token: str, db: AsyncSession = Depends(get_db)) -> Response:
    """The traveller's ID, so the agent can issue tickets in the exact name on it."""
    from app.services.travel_id_proof_service import read_id_proof

    req = await svc.resolve_agent_booking_request(token, db)
    content = await read_id_proof(req.employee_user_id, req.id_proof_ref)
    if content is None:
        raise HTTPException(status_code=404, detail="No ID is attached to this trip")
    return file_storage.file_response(content, media_type=req.id_proof_content_type, filename=req.id_proof_filename)


@router.post("/{token}/read-ticket")
async def agent_read_ticket(
    token: str,
    file: Annotated[UploadFile, File(...)],
    leg_sequence: Annotated[int, Form()] = 1,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Same ticket-reading auto-fill the Travel Desk's own upload form uses. Nothing is stored."""
    return await svc.read_ticket_via_agent(token=token, leg_sequence=leg_sequence, file=file, db=db)


@router.post("/{token}/upload-ticket")
async def agent_upload_ticket(
    token: str,
    file: Annotated[UploadFile, File(...)],
    leg_sequence: Annotated[int, Form()] = 1,
    pnr_or_booking_ref: Annotated[str | None, Form()] = None,
    provider: Annotated[str | None, Form()] = None,
    notes_for_employee: Annotated[str | None, Form()] = None,
    # Required (checked in the service, same message as the authenticated upload when missing).
    ticket_amount: Annotated[str | None, Form()] = None,
    # The other legs the same ticket covers: JSON [{"seq": 2, "ticket_amount": "0"}] (shared_ticket).
    also_legs: Annotated[str | None, Form()] = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    payload = {
        "pnr_or_booking_ref": pnr_or_booking_ref,
        "provider": provider,
        "notes_for_employee": notes_for_employee,
        "ticket_amount": ticket_amount,
    }
    req, ticket, _trip = await svc.upload_ticket_via_agent(
        token=token,
        file=file,
        payload=payload,
        leg_sequence=leg_sequence,
        db=db,
        also_legs=parse_also_legs(also_legs, leg_sequence),
    )
    return {
        "ok": True,
        "status": req.status,
        "ticket": {"id": ticket.id, "leg_sequence": ticket.leg_sequence},
    }


# ---- Tickets an approved trip change left this agent to cancel or reschedule
# (travel_ticket_task_service; the task is looked up through the token, never on its own).


@router.post("/{token}/tasks/{task_id}/cancel")
async def agent_cancel_ticket(
    token: str,
    task_id: int,
    # Required, ₹0 allowed (checked in the service).
    charges: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    from app.services.travel_ticket_task_service import agent_cancel

    return {"ok": True, "task": await agent_cancel(token=token, task_id=task_id, charges=charges, note=note, db=db)}


@router.post("/{token}/tasks/{task_id}/reschedule")
async def agent_reschedule_ticket(
    token: str,
    task_id: int,
    file: Annotated[UploadFile, File(...)],
    # RESCHEDULED (same airline / railway / operator) or REBOOKED (cancelled and booked again).
    outcome: Annotated[str | None, Form()] = None,
    charges: Annotated[str | None, Form()] = None,
    pnr_or_booking_ref: Annotated[str | None, Form()] = None,
    provider: Annotated[str | None, Form()] = None,
    notes_for_employee: Annotated[str | None, Form()] = None,
    ticket_amount: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The new ticket for a rescheduled leg, with the charges. Read it first with /read-ticket and
    the task's leg_sequence."""
    from app.services.travel_ticket_task_service import agent_reschedule

    payload = {
        "pnr_or_booking_ref": pnr_or_booking_ref,
        "provider": provider,
        "notes_for_employee": notes_for_employee,
        "ticket_amount": ticket_amount,
    }
    task = await agent_reschedule(
        token=token, task_id=task_id, outcome=outcome, charges=charges, file=file, payload=payload, note=note, db=db
    )
    return {"ok": True, "task": task}


# ---- The agent's conversation with the admins about this trip (agent_conversation_service).


class AgentOptionsIn(BaseModel):
    leg_sequence: int
    options: list[dict] = Field(..., max_length=conv.MAX_OPTIONS)
    body: str | None = Field(None, max_length=conv.MAX_BODY_CHARS)


@router.get("/{token}/messages")
async def agent_messages(token: str, db: AsyncSession = Depends(get_db)) -> dict:
    return await conv.agent_thread(token, db)


@router.post("/{token}/messages")
async def agent_send_message(
    token: str,
    body: Annotated[str | None, Form()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await conv.agent_post_message(token, body, files, db)


@router.post("/{token}/options")
async def agent_send_options(token: str, payload: AgentOptionsIn, db: AsyncSession = Depends(get_db)) -> dict:
    """Ticket options for one of the agent's legs, for an admin to choose from."""
    return await conv.agent_offer_options(token, payload.leg_sequence, payload.options, payload.body, db)


@router.post("/{token}/read-options")
async def agent_read_options(
    token: str,
    leg_sequence: Annotated[int, Form()],
    text: Annotated[str | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Gemini reads pasted options (or a screenshot of them) into rows for the options form, when
    the page couldn't read them itself. Nothing is stored or sent."""
    return await conv.agent_read_options(token, leg_sequence, text, file, db)


@router.post("/{token}/read-sheet")
async def agent_read_sheet(
    token: str, file: Annotated[UploadFile, File(...)], db: AsyncSession = Depends(get_db)
) -> dict:
    """An options spreadsheet (.xlsx / .csv) as rows of cells, for the page to read like a pasted
    table. Nothing is stored or sent."""
    return await conv.agent_read_sheet(token, file, db)


@router.get("/{token}/messages/files/{file_id}")
async def agent_message_file(token: str, file_id: int, db: AsyncSession = Depends(get_db)) -> Response:
    content, filename, content_type = await conv.agent_file(token, file_id, db)
    return file_storage.file_response(content, media_type=content_type, filename=filename, inline=True)
