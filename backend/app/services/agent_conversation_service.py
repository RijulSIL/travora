"""Conversations between the admins and the travel agents about which tickets to book.

One conversation per trip per agent (the flight agent, the train agent — the same split as their
booking links, travel_request_service.issue_agent_booking_links). Only the admins and that agent
take part; nobody else sees it. Neither side signs in:

- the agent talks from their booking page (/book/<token>), through the same token-only gate as
  the rest of it (travel_request_service.resolve_agent_link);
- each admin has their own private link per trip (/agent-messages/<token>, TravelAdminLink),
  which works only while they're an active admin.

Besides text and files, the agent can offer up to MAX_OPTIONS tickets for one of their legs, and an
admin can choose one ("Book this one"). Every message is emailed to the other side with a button
back to the conversation. The agent can only book (upload the ticket for) a leg once an admin has
chosen one of their options for it (agreed_choices; travel_request_service checks it). The conversation is open while the trip is being booked; once every leg is booked
the admins can still read it, the agent's link (and so their side) closes as before.

An admin can also send one of the agent's messages on to the traveller (traveller_share_service):
the traveller sees only that message, in Travora, and their reply is seen only by the admins, who
can pass it on to the agent ("Send to agent" fills the message box; it goes as an ordinary admin
message marked as the traveller's reply). The agent never sees what was shared or the reply itself.
"""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from datetime import date
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import storage as file_storage
from app.core.config import settings
from app.core.references import travel_ref
from app.models.auth import Role, User
from app.models.travel_request import (
    TravelAdminLink,
    TravelAgentLink,
    TravelAgentMessage,
    TravelAgentMessageFile,
    TravelRequest,
    TravelRequestStatus,
    TravelTravellerShare,
)
from app.services import travel_request_service as trs
from app.services.agent_message_email import AGENT_TITLES, build_message_email

logger = logging.getLogger(__name__)

SENDER_AGENT, SENDER_ADMIN = "AGENT", "ADMIN"
KIND_MESSAGE, KIND_OPTIONS, KIND_CHOICE = "MESSAGE", "OPTIONS", "CHOICE"
MAX_BODY_CHARS = 4000
MAX_FILES = 5
# Agents send a whole day's flights at once (a dozen is usual), in the table their booking system
# gives them: Flight No | From | Dep date-time | To | Arrival date-time | Fare type | Duration |
# Class | Fare.
MAX_OPTIONS = 25
# Text fields of an offered ticket option, and how long each may be. from_station / to_station:
# the airport or station as the agent gives it ("Delhi (T3)", "Jewar").
OPTION_TEXT_FIELDS = {
    "name": 80,
    "number": 32,
    "from_station": 80,
    "to_station": 80,
    "depart_time": 5,
    "arrive_time": 5,
    "fare_type": 60,
    "duration": 8,
    "travel_class": 40,
    "note": 200,
}
OPTION_DATE_FIELDS = ("depart_date", "arrive_date")
MAX_FARE_INR = 10_000_000
# Airline codes travellers' picks carry ("6E 2134") -> the name agents write ("IndiGo-2134"), to
# spot an offered flight that is one of the traveller's own choices.
AIRLINE_CODES = {
    "AI": "air india",
    "IX": "air india express",
    "I5": "air india express",
    "6E": "indigo",
    "QP": "akasa air",
    "SG": "spicejet",
    "UK": "vistara",
    "9I": "alliance air",
    "S5": "star air",
}
_OPEN_STATUSES = (TravelRequestStatus.APPROVED.value, TravelRequestStatus.PARTIALLY_BOOKED.value)
_ADMIN_READABLE_STATUSES = (*_OPEN_STATUSES, TravelRequestStatus.BOOKED.value)
INVALID_LINK = "This link is no longer valid"
CLOSED_DETAIL = "Every ticket on this trip is booked, so this conversation is closed"


# ------------------------------------------------------------------ links


async def admin_link_token(travel_request_id: int, user_id: int, db: AsyncSession) -> str:
    """This admin's private link token for this trip — made the first time it's needed, then the
    same every time. Flushes, doesn't commit."""
    link = (
        await db.execute(
            select(TravelAdminLink).where(
                TravelAdminLink.travel_request_id == travel_request_id, TravelAdminLink.user_id == user_id
            )
        )
    ).scalar_one_or_none()
    if link is None:
        link = TravelAdminLink(travel_request_id=travel_request_id, user_id=user_id, token=secrets.token_urlsafe(32))
        db.add(link)
        await db.flush()
    return link.token


def admin_link_url(token: str, mode: str | None = None) -> str:
    return f"{settings.app_url}/agent-messages/{token}" + (f"?agent={mode.lower()}" if mode else "")


def agent_link_url(token: str) -> str:
    return f"{settings.app_url}/book/{token}?tab=messages"


async def _load_request(request_id: int, db: AsyncSession) -> TravelRequest | None:
    return (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
        )
    ).scalar_one_or_none()


async def resolve_admin_link(token: str, db: AsyncSession) -> tuple[TravelRequest, User]:
    """The single gate for every admin conversation endpoint: the token alone decides the trip and
    the admin. Same generic 404 whether the token is unknown, its user is no longer an active admin,
    or the trip isn't being booked (or booked) any more."""
    link = user = req = None
    if token and token.strip():
        link = (
            await db.execute(select(TravelAdminLink).where(TravelAdminLink.token == token.strip()))
        ).scalar_one_or_none()
    if link is not None:
        user = await db.get(User, link.user_id)
        if user is not None and user.is_active and user.role == Role.ADMIN:
            req = await _load_request(link.travel_request_id, db)
    if req is None or req.status not in _ADMIN_READABLE_STATUSES:
        raise HTTPException(status_code=404, detail=INVALID_LINK)
    return req, user


async def _agent_links(req_id: int, db: AsyncSession) -> dict[str, TravelAgentLink]:
    return {
        link.mode: link
        for link in (
            await db.execute(select(TravelAgentLink).where(TravelAgentLink.travel_request_id == req_id))
        ).scalars().all()
    }


# ------------------------------------------------------------------ reading


def _leg_label(req: TravelRequest, seq: int | None) -> str | None:
    if seq is None:
        return None
    segment = next((s for s in trs._segments_for_request(req) if s["seq"] == seq), None)
    return segment["label"] if segment else f"Leg {seq}"


def _leg_mode(req: TravelRequest, seq: int | None) -> str | None:
    segment = next((s for s in trs._segments_for_request(req) if s["seq"] == seq), None) if seq else None
    return trs.segment_mode(req, segment) if segment else None


def leg_heading(req: TravelRequest, seq: int | None) -> str | None:
    """The heading over an options table, as agents write it: "Outbound: Delhi – Lucknow"
    ("Return: …" for a round trip's way back, "Leg 2: …" on a multi-city trip)."""
    if seq is None:
        return None
    segments = trs._segments_for_request(req)
    segment = next((s for s in segments if s["seq"] == seq), None)
    if segment is None:
        return f"Leg {seq}"
    if req.trip_type == "MULTI_CITY":
        direction = f"Leg {seq}"
    else:
        direction = "Return" if seq == 2 and len(segments) == 2 else "Outbound"
    return f"{direction}: {segment['from_city'] or '—'} – {segment['to_city'] or '—'}"


def _flight_key(option: dict) -> tuple[str, str] | None:
    """(airline, number without its code) — "6E 2134" / IndiGo and "2134" / IndiGo match."""
    number = str(option.get("number") or "").upper().strip()
    coded = re.fullmatch(r"([A-Z0-9]{2})\s*-?\s*(\d+)", number)
    if coded and not coded.group(1).isdigit():  # "6E 2134": the code's digits aren't the number's
        airline, digits = AIRLINE_CODES.get(coded.group(1)), coded.group(2)
    else:
        airline, digits = None, "".join(ch for ch in number if ch.isdigit())
    digits = digits.lstrip("0")
    if not digits:
        return None
    return airline or " ".join(str(option.get("name") or "").lower().split()), digits


def option_tags(req: TravelRequest, leg_sequence: int | None, options: list[dict]) -> list[dict]:
    """Per offered option: `lowest` (the cheapest fare offered) and `traveller_rank` (1/2/3 when
    it's one of the flights the traveller picked for that leg) — to help the admins choose."""
    fares = [o.get("fare_inr") for o in options if isinstance(o.get("fare_inr"), (int, float))]
    lowest = min(fares) if len(fares) > 1 else None
    picks = (trs.agent_leg_pick(req, leg_sequence) or {}).get("options") or [] if leg_sequence else []
    pick_keys = [_flight_key(p) for p in picks]
    tags = []
    for option in options:
        key = _flight_key(option)
        rank = next((i + 1 for i, pk in enumerate(pick_keys) if key and pk == key), None)
        tags.append({"lowest": lowest is not None and option.get("fare_inr") == lowest, "traveller_rank": rank})
    return tags


async def _messages(req_id: int, db: AsyncSession, mode: str | None = None) -> list[TravelAgentMessage]:
    query = select(TravelAgentMessage).where(TravelAgentMessage.travel_request_id == req_id)
    if mode is not None:
        query = query.where(TravelAgentMessage.mode == mode)
    return list((await db.execute(query.order_by(TravelAgentMessage.id))).scalars().all())


async def _shares(req_id: int, db: AsyncSession) -> list[TravelTravellerShare]:
    return list(
        (
            await db.execute(select(TravelTravellerShare).where(TravelTravellerShare.travel_request_id == req_id))
        ).scalars().all()
    )


def booking_open(req: TravelRequest) -> bool:
    """The trip is still being booked by the company: approved or partly booked, and not switched
    to self booking by an IT admin (admin_edit_service) — then the conversation only says so."""
    return req.status in _OPEN_STATUSES and (getattr(req, "booked_by", None) or "COMPANY") != "SELF"


CANCELLED_LINK_DETAIL = (
    "This agent's booking link was cancelled when the trip was changed to self booking. Send it to "
    "them again from the Travel Desk first."
)


def share_open(req: TravelRequest, message: TravelAgentMessage, messages: list[TravelAgentMessage]) -> bool:
    """Whether the traveller can still answer a message sent to them: the trip is still being
    booked and, for ticket options, that leg isn't booked and no admin has chosen one of them yet."""
    if not booking_open(req):
        return False
    if message.kind != KIND_OPTIONS:
        return True
    if message.leg_sequence is not None and trs._ticket_for_leg(req, message.leg_sequence) is not None:
        return False
    return not any(m.kind == KIND_CHOICE and m.reply_to_id == message.id for m in messages)


def can_share(req: TravelRequest, message: TravelAgentMessage, messages: list[TravelAgentMessage]) -> bool:
    """An agent's message or options an admin can still send to the traveller."""
    return message.sender == SENDER_AGENT and message.kind in (KIND_MESSAGE, KIND_OPTIONS) and share_open(
        req, message, messages
    )


async def _preferred_option(req: TravelRequest, share, db: AsyncSession, shared=None) -> dict | None:
    """The option the traveller said they'd prefer, on a reply an admin passed on to the agent:
    {"index", "option", "heading", "leg_label", "mode", "traveller" (their first name)} — shown as
    a ticket on the message, and as a row of the agent's own table in its email. None without one."""
    if share is None or share.reply_option_index is None:
        return None
    shared = shared or await db.get(TravelAgentMessage, share.message_id)
    options = (shared.options or []) if shared is not None and shared.kind == KIND_OPTIONS else []
    if not 0 <= share.reply_option_index < len(options):
        return None
    owner = await db.get(User, req.employee_user_id)
    name = ((owner.full_name or "").split() or [None])[0] if owner else None
    return {
        "index": share.reply_option_index,
        "option": options[share.reply_option_index],
        "heading": leg_heading(req, shared.leg_sequence),
        "leg_label": _leg_label(req, shared.leg_sequence),
        "mode": _leg_mode(req, shared.leg_sequence) or shared.mode,
        "traveller": name or "The traveller",
    }


async def _thread_out(
    req: TravelRequest, messages: list[TravelAgentMessage], db: AsyncSession, *, viewer_user_id: int | None = None
) -> list[dict]:
    """Messages as both pages show them, oldest first; `mine` marks the viewer's own (the agent:
    viewer_user_id None). An OPTIONS message carries which option was chosen (its latest CHOICE)
    and by whom. `from_traveller`: an admin's message passing on the traveller's reply.

    Only for an admin (viewer_user_id given): on each agent message, whether it can be sent to the
    traveller and, once it has been, what happened (`share`: their reply, and whether it was passed
    on); `traveller_pref_index` on options the traveller said which they'd prefer. The agent's
    view never carries any of it."""
    ids = [m.id for m in messages]
    files: dict[int, list[dict]] = {}
    if ids:
        for f in (
            await db.execute(
                select(TravelAgentMessageFile)
                .where(TravelAgentMessageFile.message_id.in_(ids))
                .order_by(TravelAgentMessageFile.id)
            )
        ).scalars():
            files.setdefault(f.message_id, []).append(
                {"id": f.id, "filename": f.filename, "content_type": f.content_type, "size_bytes": f.size_bytes}
            )
    names: dict[int, str] = {}

    async def name_of(user_id: int | None) -> str:
        if user_id not in names:
            user = await db.get(User, user_id) if user_id else None
            names[user_id] = (user.full_name or user.email) if user else "An admin"
        return names[user_id]

    choices = {m.reply_to_id: m for m in messages if m.kind == KIND_CHOICE}  # latest wins (id order)
    shares = await _shares(req.id, db) if ids else []
    forwarded = {s.forwarded_message_id: s for s in shares if s.forwarded_message_id}
    share_by_message = {s.message_id: s for s in shares}
    by_id = {m.id: m for m in messages}
    out = []
    for m in messages:
        sender_name = (
            AGENT_TITLES.get(m.mode, "Travel agent") if m.sender == SENDER_AGENT else await name_of(m.sender_user_id)
        )
        row = {
            "id": m.id,
            "mode": m.mode,
            "sender": m.sender,
            "sender_name": sender_name,
            "mine": (m.sender == SENDER_AGENT) if viewer_user_id is None else (m.sender_user_id == viewer_user_id),
            "kind": m.kind,
            "body": m.body,
            "leg_sequence": m.leg_sequence,
            "leg_label": _leg_label(req, m.leg_sequence),
            "leg_heading": leg_heading(req, m.leg_sequence),
            "leg_date": next(
                (s["travel_date"] for s in trs._segments_for_request(req) if s["seq"] == m.leg_sequence), None
            ),
            "options": m.options or [],
            "option_tags": option_tags(req, m.leg_sequence, m.options or []) if m.kind == KIND_OPTIONS else [],
            "reply_to_id": m.reply_to_id,
            "option_index": m.option_index,
            "created_at": m.created_at,
            "files": files.get(m.id, []),
            "chosen_index": None,
            "chosen_by": None,
            "from_traveller": m.id in forwarded,
            # The traveller's pick on a reply passed on to the agent (both sides see it).
            "traveller_option": (
                await _preferred_option(req, forwarded[m.id], db, by_id.get(forwarded[m.id].message_id))
                if m.id in forwarded
                else None
            ),
        }
        if viewer_user_id is not None and m.sender == SENDER_AGENT:
            share = share_by_message.get(m.id)
            row["can_share"] = share is None and can_share(req, m, messages)
            row["share"] = await _share_out(req, m, share, messages, by_id, name_of) if share else None
            if share is not None and m.kind == KIND_OPTIONS:
                row["traveller_pref_index"] = share.reply_option_index
        if m.kind == KIND_OPTIONS and m.id in choices:
            row["chosen_index"] = choices[m.id].option_index
            row["chosen_by"] = await name_of(choices[m.id].sender_user_id)
        if m.kind == KIND_CHOICE:
            offered = next((o for o in messages if o.id == m.reply_to_id), None)
            if offered is not None and m.option_index is not None and m.option_index < len(offered.options or []):
                row["chosen_option"] = offered.options[m.option_index]
                row["leg_label"] = _leg_label(req, offered.leg_sequence)
        out.append(row)
    return out


async def _share_out(req, message, share, messages, by_id, name_of) -> dict:
    """What the admins see of a message sent to the traveller: who sent it and when, their note,
    the traveller's reply, and whether an admin passed that on to the agent."""
    options = message.options or []
    reply = None
    if share.replied_at is not None:
        index = share.reply_option_index
        reply = {
            "body": share.reply_body,
            "option_index": index,
            "option": options[index] if index is not None and 0 <= index < len(options) else None,
            "replied_at": share.replied_at,
        }
    sent_on = by_id.get(share.forwarded_message_id) if share.forwarded_message_id else None
    return {
        "id": share.id,
        "shared_by": await name_of(share.shared_by_user_id),
        "shared_at": share.created_at,
        "note": share.note,
        "open": share.replied_at is None and share_open(req, message, messages),
        "reply": reply,
        "forwarded": {"by": await name_of(sent_on.sender_user_id), "at": sent_on.created_at} if sent_on else None,
    }


def _naive(value):
    return value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value


async def _legs_moved_at(req_id: int, db: AsyncSession) -> dict[int, object]:
    """{leg: when an approved trip change last changed its route or date}."""
    from app.models.travel_change import TravelRequestChange

    rows = (
        await db.execute(
            select(TravelRequestChange.applied_at, TravelRequestChange.diff).where(
                TravelRequestChange.travel_request_id == req_id, TravelRequestChange.applied_at.is_not(None)
            )
        )
    ).all()
    moved: dict[int, object] = {}
    for applied_at, diff in rows:
        for entry in diff or []:
            if entry.get("kind") == "CHANGE" and entry.get("seq") is not None:
                seq = int(entry["seq"])
                moved[seq] = max(moved.get(seq, _naive(applied_at)), _naive(applied_at))
    return moved


async def agreed_choices(req_id: int, mode: str, db: AsyncSession) -> dict[int, dict]:
    """{leg: the option an admin chose for it with "Book this one"} in this agent's conversation —
    the legs the agent may book. Choosing again replaces the earlier choice (the latest wins). A
    choice made before an approved trip change moved the leg (another route or date) no longer
    counts: the admins choose again for the new leg."""
    messages = await _messages(req_id, db, mode)
    by_id = {m.id: m for m in messages}
    names: dict[int | None, str] = {}
    out: dict[int, dict] = {}
    moved = await _legs_moved_at(req_id, db) if any(m.kind == KIND_CHOICE for m in messages) else {}
    for m in messages:  # oldest first, so the latest choice for a leg wins
        if m.kind != KIND_CHOICE or m.leg_sequence is None:
            continue
        if m.leg_sequence in moved and (m.created_at is None or _naive(m.created_at) < moved[m.leg_sequence]):
            out.pop(m.leg_sequence, None)
            continue
        offered = by_id.get(m.reply_to_id)
        options = (offered.options or []) if offered is not None else []
        if m.option_index is None or not 0 <= m.option_index < len(options):
            continue
        if m.sender_user_id not in names:
            user = await db.get(User, m.sender_user_id) if m.sender_user_id else None
            names[m.sender_user_id] = (user.full_name or user.email) if user else "An admin"
        out[m.leg_sequence] = {
            "option_index": m.option_index,
            "option": options[m.option_index],
            "chosen_by": names[m.sender_user_id],
            "chosen_at": m.created_at,
        }
    return out


async def agent_thread(token: str, db: AsyncSession) -> dict:
    """The agent's side: their conversation with the admins about this trip — read only once an IT
    admin switched the trip to self booking."""
    req, link = await trs.resolve_agent_link(token, db, switched_ok=True)
    return {
        # resolve_agent_link only lets an open trip through, or one whose booking is no longer
        # valid (switched to self booking, or this link cancelled by such a switch).
        "can_post": booking_open(req) and not trs.link_cancelled(req, link),
        "admins_reachable": bool(await _admin_users(db)),
        "messages": await _thread_out(req, await _messages(req.id, db, link.mode), db),
    }


async def admin_conversations(token: str, db: AsyncSession) -> dict:
    """Everything the admin's page shows: the trip (as the agents see it — who travels, each leg,
    the traveller's choices, what's booked) and one conversation per agent."""
    req, user = await resolve_admin_link(token, db)
    owner = await db.get(User, req.employee_user_id)
    entitlement = await trs.travel_entitlement(req.employee_user_id, db)
    links = await _agent_links(req.id, db)
    messages = await _messages(req.id, db)
    open_trip = booking_open(req)
    from app.services.admin_edit_service import admin_switch_notice, switched_to_self_at, trip_changes

    switched = (req.booked_by or "COMPANY") == "SELF"
    modes = [m for m in (*trs.AGENT_MODES, trs.LEGACY_ALL_LEGS) if m in links or any(x.mode == m for x in messages)]
    conversations = []
    for mode in modes:
        link = links.get(mode)
        conversations.append(
            {
                "mode": mode,
                "title": AGENT_TITLES.get(mode, "Travel agent"),
                "agent_email": link.agent_email if link else None,
                "can_post": open_trip and link is not None and link.voided_at is None,
                # Cancelled when the trip was switched to self booking, and not sent again since.
                "link_cancelled": link is not None and link.voided_at is not None,
                "legs": [s["seq"] for s in trs.agent_segments(req, mode)],
                "messages": await _thread_out(
                    req, [m for m in messages if m.mode == mode], db, viewer_user_id=user.id
                ),
            }
        )
    segments = trs.build_segments_out(req)
    return {
        "reference": travel_ref(req),
        "status": req.status,
        "open": open_trip,
        # Switched to self booking by an IT admin: the page says so, and nothing more can be sent.
        "switched_to_self": switched,
        "switched_at": await switched_to_self_at(req.id, db) if switched else None,
        "notice": admin_switch_notice(owner) if switched else None,
        # What IT admins changed on the trip, newest first (nobody was emailed about them).
        "changes": await trip_changes(req.id, db),
        "viewer_name": user.full_name or user.email,
        "employee_name": (owner.full_name or owner.email) if owner else "Traveller",
        "trip_type": req.trip_type,
        "notes": req.notes,
        "entitlement_text": trs.entitlement_note_text(entitlement),
        "segments": [
            {
                "seq": s["seq"],
                "label": s["label"],
                "mode": s["mode"],
                "from_city": s["from_city"],
                "to_city": s["to_city"],
                "travel_date": s["travel_date"],
                "ticketed": s["ticket"] is not None,
                "pick": trs.agent_leg_pick(req, s["seq"]),
                # Who books this leg: the traveller themselves (SELF), an agent, or the Travel Desk.
                "booked_by": "SELF"
                if s.get("booked_by") == "SELF"
                else "AGENT"
                if trs.segment_mode(req, s) in trs.AGENT_MODES
                else "DESK",
            }
            for s in segments
        ],
        "conversations": conversations,
    }


# ------------------------------------------------------------------ writing


def _clean_body(body: str | None) -> str | None:
    text = (body or "").strip()
    if len(text) > MAX_BODY_CHARS:
        raise HTTPException(status_code=422, detail=f"Keep the message under {MAX_BODY_CHARS} characters")
    return text or None


def _duration(option: dict) -> str | None:
    """HH:MM between departure and arrival (dates when given; else an arrival earlier than the
    departure is taken as the next day)."""
    dep, arr = trs._minutes(option.get("depart_time", "")), trs._minutes(option.get("arrive_time", ""))
    if dep is None or arr is None:
        return None
    minutes = arr - dep
    if option.get("depart_date") and option.get("arrive_date"):
        days = (date.fromisoformat(option["arrive_date"]) - date.fromisoformat(option["depart_date"])).days
        minutes += days * 24 * 60
    elif minutes < 0:
        minutes += 24 * 60
    if not 0 < minutes < 4 * 24 * 60:
        return None
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def clean_options(options) -> list[dict]:
    """The agent's ticket options, as in the table they send: 1..MAX_OPTIONS, each with the airline
    (or train) name or its number; everything else optional. Times HH:MM, dates YYYY-MM-DD, the
    fare in rupees (paise allowed). The duration is worked out from the times when not given."""
    if not isinstance(options, list) or not options:
        raise HTTPException(status_code=422, detail="Add at least one ticket option")
    if len(options) > MAX_OPTIONS:
        raise HTTPException(status_code=422, detail=f"Offer at most {MAX_OPTIONS} options at a time")
    out = []
    for i, raw in enumerate(options, start=1):
        if not isinstance(raw, dict):
            raise HTTPException(status_code=422, detail=f"Option {i} isn't valid")
        option: dict = {}
        for field, limit in OPTION_TEXT_FIELDS.items():
            value = " ".join(str(raw.get(field) or "").split())
            if len(value) > limit:
                raise HTTPException(status_code=422, detail=f"Option {i}: {field.replace('_', ' ')} is too long")
            if value:
                option[field] = value
        for field in ("depart_time", "arrive_time"):
            if field in option and trs._minutes(option[field]) is None:
                raise HTTPException(status_code=422, detail=f"Option {i}: give times as HH:MM, e.g. 06:10")
        for field in OPTION_DATE_FIELDS:
            value = str(raw.get(field) or "").strip()
            if value:
                try:
                    option[field] = date.fromisoformat(value).isoformat()
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=f"Option {i}: that date isn't valid") from exc
        if "duration" in option and not re.fullmatch(r"\d{1,2}:\d{2}", option["duration"]):
            raise HTTPException(status_code=422, detail=f"Option {i}: give the duration as HH:MM, e.g. 01:15")
        if "duration" not in option and (worked_out := _duration(option)):
            option["duration"] = worked_out
        if not (option.get("name") or option.get("number")):
            raise HTTPException(status_code=422, detail=f"Option {i}: give the airline/train name or its number")
        fare = raw.get("fare_inr")
        if fare not in (None, ""):
            try:
                fare_value = round(float(str(fare).replace(",", "").replace("₹", "").strip()), 2)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"Option {i}: the fare must be an amount") from exc
            if not 0 < fare_value <= MAX_FARE_INR:
                raise HTTPException(status_code=422, detail=f"Option {i}: the fare must be more than zero")
            option["fare_inr"] = int(fare_value) if fare_value == int(fare_value) else fare_value
        out.append(option)
    return out


async def _store_files(req_id: int, message_id: int, files: list[UploadFile], db: AsyncSession) -> list[str]:
    """Saves each file (same types and 10 MB limit as tickets) next to the trip's tickets — all
    checked first, so a refused one never leaves the others on disk."""
    checked = []
    for upload in files:
        content = await upload.read()
        filename = Path(upload.filename or "file").name[:200] or "file"
        _digest, suffix = trs._validate_ticket_file(
            filename, (upload.content_type or "").lower(), content, kind="File"
        )
        checked.append((upload, content, filename, suffix))
    names = []
    folder = Path(settings.travel_ticket_storage_dir) / "agent_messages" / str(req_id)
    for upload, content, filename, suffix in checked:
        path = folder / f"{uuid.uuid4().hex}{suffix}"
        await file_storage.save(path, content, (upload.content_type or "").lower() or None)
        db.add(
            TravelAgentMessageFile(
                message_id=message_id,
                filename=filename,
                content_type=(upload.content_type or "application/octet-stream").lower(),
                size_bytes=len(content),
                storage_path=str(path),
            )
        )
        names.append(filename)
    return names


async def _add_message(req: TravelRequest, mode: str, *, files: list[UploadFile] | None = None, db, **fields):
    files = [f for f in (files or []) if f is not None and (f.filename or "")]
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=422, detail=f"Attach at most {MAX_FILES} files to a message")
    if fields.get("kind", KIND_MESSAGE) == KIND_MESSAGE and not fields.get("body") and not files:
        raise HTTPException(status_code=422, detail="Write a message or attach a file")
    message = TravelAgentMessage(travel_request_id=req.id, mode=mode, created_at=trs.now_ist(), **fields)
    db.add(message)
    await db.flush()
    names = await _store_files(req.id, message.id, files, db) if files else []
    return message, names


async def agent_post_message(token: str, body: str | None, files: list[UploadFile] | None, db: AsyncSession) -> dict:
    req, link = await trs.resolve_agent_link(token, db)
    message, names = await _add_message(
        req, link.mode, files=files, db=db,
        sender=SENDER_AGENT, sender_email=link.agent_email, kind=KIND_MESSAGE, body=_clean_body(body),
    )
    await db.commit()
    await _email_admins(req, message, names, db)
    return await agent_thread(token, db)


async def agent_offer_options(
    token: str, leg_sequence: int, options, body: str | None, db: AsyncSession
) -> dict:
    """The agent offers tickets for one of their legs that isn't booked yet."""
    req, link = await trs.resolve_agent_link(token, db)
    trs._assert_agents_leg(req, link, leg_sequence)
    if trs._ticket_for_leg(req, leg_sequence) is not None:
        raise HTTPException(status_code=409, detail="That leg is already booked")
    message, _names = await _add_message(
        req, link.mode, db=db,
        sender=SENDER_AGENT, sender_email=link.agent_email, kind=KIND_OPTIONS,
        body=_clean_body(body), leg_sequence=leg_sequence, options=clean_options(options),
    )
    await db.commit()
    await _email_admins(req, message, [], db)
    return await agent_thread(token, db)


# Reading options with Gemini (options_reader) costs per call and the agent's link needs no sign-in,
# so each link gets at most this many reads an hour (kept in memory: a restart resets it).
AI_READS_PER_HOUR = 20
MAX_PASTE_CHARS = 30_000
_ai_reads: dict[str, list[float]] = {}


def _allow_ai_read(token: str) -> bool:
    import time

    now = time.monotonic()
    recent = [t for t in _ai_reads.get(token, []) if now - t < 3600]
    if len(recent) >= AI_READS_PER_HOUR:
        _ai_reads[token] = recent
        return False
    _ai_reads[token] = [*recent, now]
    return True


async def agent_read_options(
    token: str, leg_sequence: int, text: str | None, file: UploadFile | None, db: AsyncSession
) -> dict:
    """Gemini reads the options the agent pasted (text) or attached (a screenshot / PDF of their
    booking screen) for one of their legs into rows for the options form. Stores nothing — the
    agent checks the rows and sends them. For what the page's own table reader couldn't read."""
    import asyncio

    from app.services.options_reader import read_options_sync

    req, link = await trs.resolve_agent_link(token, db)
    trs._assert_agents_leg(req, link, leg_sequence)
    segment = next(s for s in trs._segments_for_request(req) if s["seq"] == leg_sequence)
    text = (text or "").strip()
    if len(text) > MAX_PASTE_CHARS:
        raise HTTPException(status_code=413, detail="That's too much to read at once — paste just the options table")
    content = content_type = None
    if file is not None and (file.filename or ""):
        content = await file.read()
        content_type = (file.content_type or "").lower()
        trs._validate_ticket_file(file.filename or "screenshot", content_type, content, kind="Screenshot")
    if not text and not content:
        raise HTTPException(status_code=422, detail="Paste the options or attach a screenshot of them")
    if not settings.gemini_api_key:
        raise HTTPException(status_code=503, detail="Reading options isn't set up — add them by hand")
    if not _allow_ai_read(token.strip()):
        raise HTTPException(status_code=429, detail="That's a lot of reading for one hour — add the options by hand, or try later")
    try:
        options = await asyncio.to_thread(
            read_options_sync,
            text=text or None,
            file_bytes=content,
            content_type=content_type,
            leg={**segment, "mode": trs.segment_mode(req, segment)},
            api_key=settings.gemini_api_key,
            models=[settings.gemini_invoice_model_primary, settings.gemini_invoice_model_fallback],
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="Couldn't read that — add the options by hand") from exc
    if not options:
        raise HTTPException(status_code=422, detail="No flight or train options found in that")
    return {"options": options[:MAX_OPTIONS]}


async def agent_read_sheet(token: str, file: UploadFile, db: AsyncSession) -> dict:
    """An options spreadsheet the agent uploads (.xlsx / .csv), as rows of cell texts for their page
    to read like a pasted table (sheet_reader). No Gemini, nothing stored."""
    import asyncio

    from app.services.sheet_reader import read_sheet

    await trs.resolve_agent_link(token, db)
    content = await file.read()
    return await asyncio.to_thread(read_sheet, file.filename or "", content)


async def _open_conversation(req: TravelRequest, mode: str, db: AsyncSession) -> TravelAgentLink:
    if (req.booked_by or "COMPANY") == "SELF":
        from app.services.admin_edit_service import admin_switch_notice

        owner = await db.get(User, req.employee_user_id)
        raise HTTPException(status_code=409, detail=admin_switch_notice(owner))
    if req.status not in _OPEN_STATUSES:
        raise HTTPException(status_code=409, detail=CLOSED_DETAIL)
    link = (await _agent_links(req.id, db)).get(str(mode or "").upper())
    if link is None:
        raise HTTPException(status_code=404, detail="That agent hasn't been sent this trip")
    if link.voided_at is not None:
        raise HTTPException(status_code=409, detail=CANCELLED_LINK_DETAIL)
    return link


async def admin_post_message(
    token: str,
    mode: str,
    body: str | None,
    files: list[UploadFile] | None,
    db: AsyncSession,
    *,
    from_share_id: int | None = None,
) -> dict:
    """An admin's message to the agent. `from_share_id`: it passes on the traveller's reply to a
    message of this agent's that was sent to the traveller (the admin may have edited it) — the
    agent sees it marked as the traveller's reply; each reply is passed on at most once."""
    req, user = await resolve_admin_link(token, db)
    link = await _open_conversation(req, mode, db)
    share = None
    if from_share_id is not None:
        share = await db.get(TravelTravellerShare, from_share_id)
        shared = await db.get(TravelAgentMessage, share.message_id) if share else None
        if share is None or share.travel_request_id != req.id or shared is None or shared.mode != link.mode:
            raise HTTPException(status_code=404, detail="That reply isn't in this conversation")
        if share.replied_at is None:
            raise HTTPException(status_code=409, detail="The traveller hasn't replied to that yet")
        if share.forwarded_message_id is not None:
            raise HTTPException(status_code=409, detail="That reply has already been sent to the agent")
    message, names = await _add_message(
        req, link.mode, files=files, db=db,
        sender=SENDER_ADMIN, sender_user_id=user.id, kind=KIND_MESSAGE, body=_clean_body(body),
    )
    if share is not None:
        share.forwarded_message_id = message.id
    await db.commit()
    await _email_agent(
        req, link, message, names, user, db,
        from_traveller=share is not None, preferred=await _preferred_option(req, share, db),
    )
    return await admin_conversations(token, db)


async def admin_choose_option(
    token: str, message_id: int, option_index: int, body: str | None, db: AsyncSession
) -> dict:
    """An admin's "Book this one" on an option the agent offered. Choosing again (the same or
    another option of that offer) replaces the earlier choice."""
    req, user = await resolve_admin_link(token, db)
    offered = await db.get(TravelAgentMessage, message_id)
    if offered is None or offered.travel_request_id != req.id or offered.kind != KIND_OPTIONS:
        raise HTTPException(status_code=404, detail="Those options aren't on this trip")
    if not 0 <= option_index < len(offered.options or []):
        raise HTTPException(status_code=422, detail="Choose one of the options offered")
    if offered.leg_sequence is not None and trs._ticket_for_leg(req, offered.leg_sequence) is not None:
        raise HTTPException(status_code=409, detail="That leg is already booked")
    link = await _open_conversation(req, offered.mode, db)
    message, _names = await _add_message(
        req, link.mode, db=db,
        sender=SENDER_ADMIN, sender_user_id=user.id, kind=KIND_CHOICE, body=_clean_body(body),
        reply_to_id=offered.id, option_index=option_index, leg_sequence=offered.leg_sequence,
    )
    await db.commit()
    await _email_agent(req, link, message, [], user, db, chosen_from=offered)
    return await admin_conversations(token, db)


# ------------------------------------------------------------------ files


async def _file(file_id: int, req_id: int, db: AsyncSession, mode: str | None = None):
    row = await db.get(TravelAgentMessageFile, file_id)
    message = await db.get(TravelAgentMessage, row.message_id) if row else None
    if message is None or message.travel_request_id != req_id or (mode is not None and message.mode != mode):
        raise HTTPException(status_code=404, detail="File not found")
    content = await file_storage.read(row.storage_path)
    if content is None:
        raise HTTPException(status_code=404, detail="File not found")
    return content, row.filename, row.content_type


async def agent_file(token: str, file_id: int, db: AsyncSession):
    """A file in the agent's own conversation only."""
    req, link = await trs.resolve_agent_link(token, db)
    return await _file(file_id, req.id, db, mode=link.mode)


async def admin_file(token: str, file_id: int, db: AsyncSession):
    req, _user = await resolve_admin_link(token, db)
    return await _file(file_id, req.id, db)


# ------------------------------------------------------------------ emails


async def _admin_users(db: AsyncSession) -> list[User]:
    users = (
        await db.execute(select(User).where(User.role == Role.ADMIN, User.is_active.is_(True)).order_by(User.id))
    ).scalars().all()
    return [u for u in users if (u.email or "").strip()]


async def _company_name(db: AsyncSession) -> str:
    from app.models.expense_category import CompanyProfile

    profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    return ((profile.company_name if profile else None) or "").strip() or "Your client"


async def _email_context(req: TravelRequest, db: AsyncSession) -> dict:
    owner = await db.get(User, req.employee_user_id)
    from_city, to_city, _start, _end = trs._trip_route_and_dates(req)
    return {
        "reference": travel_ref(req),
        "traveller": (owner.full_name or owner.email) if owner else "An employee",
        "route": f"{from_city or '—'} → {to_city or '—'}",
        "company_name": await _company_name(db),
    }


async def _send(to: str, subject: str, text: str, html: str) -> None:
    """Sent in the background: the message shows at once, the email goes out a moment later
    (the mail server takes seconds per email — each admin gets their own)."""
    from app.services.notification_service import send_email_in_background

    try:
        send_email_in_background(to, f"[Travora] {subject}", text, html)
    except Exception as e:  # noqa: BLE001 — the message is saved; a mail failure mustn't undo it
        logger.exception("Failed to email %s about a booking conversation: %s", to, e)


async def _email_admins(req: TravelRequest, message: TravelAgentMessage, file_names: list[str], db: AsyncSession) -> None:
    """Each active admin, with their own private link to this conversation. Never raises."""
    try:
        context = await _email_context(req, db)
        admins = await _admin_users(db)
        tokens = {user.id: await admin_link_token(req.id, user.id, db) for user in admins}
        await db.commit()
        for user in admins:
            subject, text, html = build_message_email(
                **context,
                sender_label=AGENT_TITLES.get(message.mode, "Travel agent"),
                kind=message.kind,
                body=message.body,
                file_names=file_names,
                leg_label=_leg_label(req, message.leg_sequence),
                leg_heading=leg_heading(req, message.leg_sequence),
                mode=_leg_mode(req, message.leg_sequence) or message.mode,
                options=message.options,
                chosen=None,
                link=admin_link_url(tokens[user.id], message.mode),
                to_agent=False,
            )
            await _send(user.email.strip(), subject, text, html)
    except Exception as e:  # noqa: BLE001
        logger.exception("Failed to email admins about a message on TR-%s: %s", req.id, e)


async def _email_agent(
    req: TravelRequest,
    link: TravelAgentLink,
    message: TravelAgentMessage,
    file_names: list[str],
    admin: User,
    db: AsyncSession,
    *,
    chosen_from: TravelAgentMessage | None = None,
    from_traveller: bool = False,
    preferred: dict | None = None,
) -> None:
    """The agent the conversation is with, at the address their current link went to. Never raises."""
    try:
        if not (link.agent_email or "").strip():
            return
        chosen = None
        if chosen_from is not None:
            chosen = {
                "index": message.option_index,
                "option": chosen_from.options[message.option_index],
                "leg_label": _leg_label(req, chosen_from.leg_sequence),
            }
        subject, text, html = build_message_email(
            **await _email_context(req, db),
            sender_label=f"{admin.full_name or admin.email} (Admin)"
            + (", passing on the traveller's reply" if from_traveller else ""),
            kind=message.kind,
            body=message.body,
            file_names=file_names,
            leg_label=_leg_label(req, message.leg_sequence),
            options=None,
            chosen=chosen,
            link=agent_link_url(link.token),
            to_agent=True,
            preferred=preferred,
        )
        await _send(link.agent_email.strip(), subject, text, html)
    except Exception as e:  # noqa: BLE001
        logger.exception("Failed to email the agent about a message on TR-%s: %s", req.id, e)


async def admin_links_for_sent_email(req_id: int, db: AsyncSession) -> dict[int, str]:
    """{admin user id: their conversation link} for the "Sent for booking" email. Flushes."""
    return {user.id: admin_link_url(await admin_link_token(req_id, user.id, db)) for user in await _admin_users(db)}
