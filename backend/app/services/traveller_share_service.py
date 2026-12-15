"""Sending one of the travel agent's messages on to the traveller, and their reply.

In the admin ↔ agent conversation (agent_conversation_service), an admin can send an agent's
message — text, files or ticket options — to the trip's employee ("Send to employee"), with an
optional note. The employee is notified (in Travora and by email) and, when they open Travora, a
pop-up shows them that message alone — never the rest of the conversation. They can reply once:
text, and/or the option they'd prefer when it's ticket options.

The reply is seen only by the admins (emailed to each with their private conversation link). An
admin can pass it on to the agent from the conversation (agent_conversation_service
.admin_post_message, from_share_id): the agent never sees what was shared, the note, or the reply
unless an admin sends it.

A message can be answered while the trip is being booked and, for options, until that leg is
booked or an admin chooses one of them (agent_conversation_service.share_open).
"""

from __future__ import annotations

import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.references import travel_ref
from app.core.timezone import format_date
from app.models.auth import User
from app.models.travel_request import (
    TravelAgentMessage,
    TravelAgentMessageFile,
    TravelRequest,
    TravelTravellerShare,
)
from app.services import agent_conversation_service as conv
from app.services import travel_request_service as trs
from app.services.agent_message_email import AGENT_TITLES, MODE_WORDS

logger = logging.getLogger(__name__)

MAX_NOTE_CHARS = 1000
# Where the notification takes the traveller: their trips, with the pop-up open.
TRAVELLER_LINK = "/travel-requests?desk=open"
ALREADY_ANSWERED = "You've already replied to this"
CLOSED = "This doesn't need an answer any more — the tickets are being booked"


def _first_name(user: User | None) -> str:
    name = ((user.full_name if user else None) or "").strip()
    return name.split()[0] if name else "the traveller"


def _what(message: TravelAgentMessage, req: TravelRequest) -> str:
    """'flight options' / 'train options' / 'a message' — what was sent, in words."""
    if message.kind == conv.KIND_OPTIONS:
        mode = conv._leg_mode(req, message.leg_sequence) or message.mode
        return f"{MODE_WORDS.get(mode, 'Ticket').lower()} options"
    return "a message"


# ------------------------------------------------------------------ the admin sends it


async def admin_share(token: str, message_id: int, note: str | None, db: AsyncSession) -> dict:
    """"Send to employee" on one of the agent's messages. Each message is sent at most once."""
    req, admin = await conv.resolve_admin_link(token, db)
    message = await db.get(TravelAgentMessage, message_id)
    if message is None or message.travel_request_id != req.id:
        raise HTTPException(status_code=404, detail="That message isn't on this trip")
    if message.sender != conv.SENDER_AGENT or message.kind not in (conv.KIND_MESSAGE, conv.KIND_OPTIONS):
        raise HTTPException(
            status_code=422, detail="Only the agent's messages and options can be sent to the traveller"
        )
    note = (note or "").strip() or None
    if note and len(note) > MAX_NOTE_CHARS:
        raise HTTPException(status_code=422, detail=f"Keep the note under {MAX_NOTE_CHARS} characters")
    existing = (
        await db.execute(select(TravelTravellerShare).where(TravelTravellerShare.message_id == message.id))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="This has already been sent to the traveller")
    if not conv.share_open(req, message, await conv._messages(req.id, db)):
        raise HTTPException(
            status_code=409, detail="This can't be answered any more — that leg is booked or a ticket was chosen"
        )
    share = TravelTravellerShare(
        travel_request_id=req.id, message_id=message.id, shared_by_user_id=admin.id, note=note, created_at=trs.now_ist()
    )
    db.add(share)
    try:
        await db.flush()
    except IntegrityError as exc:  # another admin sent it a moment ago
        await db.rollback()
        raise HTTPException(status_code=409, detail="This has already been sent to the traveller") from exc
    await _notify_traveller(req, message, share, admin, db)
    await db.commit()
    return await conv.admin_conversations(token, db)


async def _notify_traveller(
    req: TravelRequest, message: TravelAgentMessage, share: TravelTravellerShare, admin: User, db: AsyncSession
) -> None:
    """In Travora (the bell) and by email: there's something to look at. The message itself is
    only in Travora."""
    from app.services.notification_service import create_notification

    try:
        from_city, to_city, start, _end = trs._trip_route_and_dates(req)
        what = _what(message, req)
        leg = next((s for s in trs._segments_for_request(req) if s["seq"] == message.leg_sequence), None)
        route = f"{leg['from_city']} → {leg['to_city']}" if leg else f"{from_city} → {to_city}"
        day = leg["travel_date"] if leg else start
        when = f" on {format_date(day)}" if day else ""
        agent = AGENT_TITLES.get(message.mode, "Travel agent").lower()
        ask = "see them and say which you'd prefer" if message.kind == conv.KIND_OPTIONS else "read it and reply"
        body = (
            f"{admin.full_name or admin.email} sent you {what} from the {agent} for your trip {route}{when}. "
            f"Open Travora to {ask}."
        )
        if share.note:
            body += f" Note from the travel desk: {share.note}"
        await create_notification(
            user_id=req.employee_user_id,
            title=f"{what[0].upper()}{what[1:]} to check: {travel_ref(req)}",
            body=body,
            link=TRAVELLER_LINK,
            category="CLAIM_UPDATE",
            db=db,
        )
    except Exception as e:  # noqa: BLE001 — the share stands; a failed notice mustn't undo it
        logger.exception("Failed to notify the traveller about TR-%s: %s", req.id, e)


# ------------------------------------------------------------------ the traveller's side


async def _load_shares(user_id: int, db: AsyncSession, share_id: int | None = None):
    query = (
        select(TravelTravellerShare, TravelRequest)
        .join(TravelRequest, TravelRequest.id == TravelTravellerShare.travel_request_id)
        .where(TravelRequest.employee_user_id == user_id)
    )
    if share_id is not None:
        query = query.where(TravelTravellerShare.id == share_id)
    else:
        query = query.where(
            TravelTravellerShare.replied_at.is_(None), TravelRequest.status.in_(conv._OPEN_STATUSES)
        )
    return (await db.execute(query.order_by(TravelTravellerShare.id))).all()


async def _share_for_traveller(user_id: int, share_id: int, db: AsyncSession):
    """(share, trip, message, the trip's messages) — only the traveller's own; 404 otherwise."""
    rows = await _load_shares(user_id, db, share_id)
    if not rows:
        raise HTTPException(status_code=404, detail="Not found")
    share, _req = rows[0]
    req = await conv._load_request(share.travel_request_id, db)
    messages = await conv._messages(req.id, db)
    message = next((m for m in messages if m.id == share.message_id), None)
    if message is None:
        raise HTTPException(status_code=404, detail="Not found")
    return share, req, message, messages


async def traveller_pending(user_id: int, db: AsyncSession) -> list[dict]:
    """What's waiting for this employee's reply, oldest first — what the pop-up shows."""
    out = []
    for share, _req in await _load_shares(user_id, db):
        req = await conv._load_request(share.travel_request_id, db)
        messages = await conv._messages(req.id, db)
        message = next((m for m in messages if m.id == share.message_id), None)
        if message is None or not conv.share_open(req, message, messages):
            continue
        out.append(await _share_for_traveller_out(req, share, message, db))
    return out


def trip_route(req: TravelRequest) -> str:
    """'Delhi → Lucknow'; a multi-city trip's whole route ('Delhi → Paradeep → Gaya → Delhi'), not
    just its first and last city."""
    legs = sorted(req.legs or [], key=lambda leg: leg.leg_sequence)
    if legs:
        return " → ".join([legs[0].from_city] + [leg.to_city for leg in legs])
    return f"{req.from_city or '—'} → {req.to_city or '—'}"


async def _share_for_traveller_out(
    req: TravelRequest, share: TravelTravellerShare, message: TravelAgentMessage, db: AsyncSession
) -> dict:
    """The one message as the traveller sees it — none of the rest of the conversation."""
    row = (await conv._thread_out(req, [message], db))[0]
    admin = await db.get(User, share.shared_by_user_id)
    _from, _to, start, end = trs._trip_route_and_dates(req)
    return {
        "id": share.id,
        "reference": travel_ref(req),
        "trip_type": req.trip_type,
        "route": trip_route(req),
        "start_date": start,
        "end_date": end,
        "shared_by": (admin.full_name or admin.email) if admin else "The travel desk",
        "shared_at": share.created_at,
        "note": share.note,
        "message": {
            "kind": row["kind"],
            "body": row["body"],
            "sender_name": row["sender_name"],
            "created_at": row["created_at"],
            "mode": conv._leg_mode(req, message.leg_sequence) or message.mode,
            "leg_heading": row["leg_heading"],
            "leg_date": row["leg_date"],
            "options": row["options"],
            "option_tags": row["option_tags"],
            "files": row["files"],
        },
    }


async def traveller_reply(
    user_id: int, share_id: int, body: str | None, option_index: int | None, db: AsyncSession
) -> list[dict]:
    """The traveller's one reply: text and/or (for options) the one they'd prefer. Only the admins
    see it. Returns what's still waiting for them."""
    share, req, message, messages = await _share_for_traveller(user_id, share_id, db)
    if share.replied_at is not None:
        raise HTTPException(status_code=409, detail=ALREADY_ANSWERED)
    if not conv.share_open(req, message, messages):
        raise HTTPException(status_code=409, detail=CLOSED)
    body = conv._clean_body(body)
    if option_index is not None:
        if message.kind != conv.KIND_OPTIONS or not 0 <= option_index < len(message.options or []):
            raise HTTPException(status_code=422, detail="Choose one of the options shown")
    if body is None and option_index is None:
        options = message.kind == conv.KIND_OPTIONS
        raise HTTPException(
            status_code=422, detail="Choose the option you'd prefer or write a reply" if options else "Write a reply"
        )
    share.reply_body = body
    share.reply_option_index = option_index
    share.replied_at = trs.now_ist()
    await db.commit()
    await _email_admins_reply(req, message, share, db)
    return await traveller_pending(user_id, db)


async def traveller_file(user_id: int, share_id: int, file_id: int, db: AsyncSession):
    """A file of the message sent to the traveller — that message's files only."""
    share, _req, message, _messages = await _share_for_traveller(user_id, share_id, db)
    row = await db.get(TravelAgentMessageFile, file_id)
    if row is None or row.message_id != message.id:
        raise HTTPException(status_code=404, detail="File not found")
    content = await file_storage.read(row.storage_path)
    if content is None:
        raise HTTPException(status_code=404, detail="File not found")
    return content, row.filename, row.content_type


async def _email_admins_reply(
    req: TravelRequest, message: TravelAgentMessage, share: TravelTravellerShare, db: AsyncSession
) -> None:
    """Each active admin, with their own private link to the conversation. Never raises."""
    from app.services.agent_message_email import build_traveller_reply_email

    try:
        context = await conv._email_context(req, db)
        admins = await conv._admin_users(db)
        tokens = {user.id: await conv.admin_link_token(req.id, user.id, db) for user in admins}
        await db.commit()
        options = message.options or []
        index = share.reply_option_index
        for user in admins:
            subject, text, html = build_traveller_reply_email(
                reference=context["reference"],
                traveller=context["traveller"],
                route=context["route"],
                what=_what(message, req),
                body=share.reply_body,
                preferred=(index, options[index]) if index is not None and index < len(options) else None,
                leg_heading=conv.leg_heading(req, message.leg_sequence),
                link=conv.admin_link_url(tokens[user.id], message.mode),
            )
            await conv._send(user.email.strip(), subject, text, html)
    except Exception as e:  # noqa: BLE001
        logger.exception("Failed to email admins about the traveller's reply on TR-%s: %s", req.id, e)
