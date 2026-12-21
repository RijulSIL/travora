"""Making an approved trip change to the trip, and handing each booker their part (phase 3 of trip
change requests — see travel_change_service).

apply_approved_change, as the change's last approval is saved (same transaction):
- the legs: a changed leg is updated in place (its number, ticket and booked trip stay, so claims
  stay linked), a removed one goes (its number is never handed out again), a new one is added with
  the number the change gave it; the legs' choices of travel follow. The trip's summary columns
  (route, dates, trip type, who books) are worked out again from its legs.
- the tickets: every ticket the change affects becomes a task for whoever booked it
  (travel_ticket_tasks) — CANCEL for a removed leg's (or one whose mode or booker changed),
  RESCHEDULE for a changed leg's. A removed leg's booked trip is cancelled at once (and taken off
  any claim not submitted yet); its charges are recorded when the ticket is cancelled.
- the status: worked out again from the legs (a leg being rescheduled counts as not booked).

Then each booker gets only their part (hand_out_work):
- each travel agent: one email with a fresh link — the tickets to cancel, to reschedule, the new
  ones to book, and the legs no longer needed (their earlier link stops working);
- the Travel Desk (HRBPs): bus legs, and an agent's legs when no agent email is set — in Travora,
  and emailed when there's something to do;
- the traveller: the tickets they booked themselves to cancel or rebook, and new legs of theirs to
  book (ACTION_REQUIRED);
- the admins: one email saying who does what.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import travel_ref
from app.core.timezone import format_date, now_ist
from app.models.auth import Role, User
from app.models.reimbursement import ClaimDraft, ClaimStatus, ClaimTrip
from app.models.travel_booking import TravelTrip, TripStatus
from app.models.travel_change import (
    TASK_CANCEL,
    TASK_RESCHEDULE,
    TicketTaskStatus,
    TravelTicketTask,
)
from app.models.travel_request import TravelRequest, TravelRequestLeg, TripType

logger = logging.getLogger(__name__)

KEEP, CHANGE, REMOVE, ADD = "KEEP", "CHANGE", "REMOVE", "ADD"
COMPANY, SELF = "COMPANY", "SELF"
# Claims a removed leg is taken off (and a newly booked leg put on): not submitted yet.
OPEN_CLAIM_STATUSES = (ClaimStatus.DRAFT, ClaimStatus.SENT_BACK)
MODE_WORDS = {"FLIGHT": "flight", "TRAIN": "train", "BUS": "bus"}


def _now():
    return now_ist().replace(tzinfo=None)


def _day(value) -> date | None:
    if value is None or isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def leg_label(leg: dict) -> str:
    """'Delhi → Agra · 20/01/2027'."""
    return f"{leg.get('from_city') or '—'} → {leg.get('to_city') or '—'} · {format_date(_day(leg.get('travel_date')))}"


def ticket_snapshot(ticket) -> dict | None:
    """A ticket as it was, kept on its task (the reschedule replaces it on the leg)."""
    if ticket is None:
        return None
    return {
        "id": ticket.id,
        "pnr": ticket.pnr_or_booking_ref,
        "provider": ticket.external_booking_source if ticket.external_booking_source not in ("agent",) else None,
        "amount": str(ticket.ticket_amount) if ticket.ticket_amount is not None else None,
        "travel_class": ticket.ticket_travel_class,
        "filename": ticket.original_filename,
        "storage_path": ticket.storage_path,
        "content_type": ticket.content_type,
        "uploaded_at": ticket.uploaded_at.isoformat() if getattr(ticket, "uploaded_at", None) else None,
        "travel_trip_id": ticket.travel_trip_id,
    }


def _row_dict(row: TravelRequestLeg, req: TravelRequest) -> dict:
    leg = {
        "seq": row.leg_sequence,
        "mode": (row.travel_mode or req.travel_mode or "").upper(),
        "from_city": row.from_city,
        "to_city": row.to_city,
        "travel_date": row.travel_date.isoformat() if row.travel_date else None,
        "booked_by": (row.booked_by or COMPANY).upper(),
    }
    leg["label"] = leg_label(leg)
    return leg


def _wanted_dict(raw: dict) -> dict:
    leg = {
        "seq": int(raw["seq"]),
        "mode": str(raw.get("mode") or "").upper(),
        "from_city": raw.get("from_city"),
        "to_city": raw.get("to_city"),
        "travel_date": str(raw.get("travel_date"))[:10] if raw.get("travel_date") else None,
        "booked_by": str(raw.get("booked_by") or COMPANY).upper(),
        "pick": raw.get("pick") if str(raw.get("booked_by") or COMPANY).upper() == COMPANY else None,
    }
    leg["label"] = leg_label(leg)
    return leg


def sync_trip_summary(req: TravelRequest) -> None:
    """The trip's summary columns from its legs: one leg → one way; two legs there and back by the
    same mode → a round trip; anything else → multi-city (whose route lives on its legs only, as on a
    new multi-city request). Who books it is summed up from the legs too."""
    from app.services.leg_booking import sync_booked_by
    from app.services.travel_change_service import _same_city

    legs = sorted(req.legs or [], key=lambda leg: (leg.travel_date or date.min, leg.leg_sequence))
    if not legs:
        return
    first = legs[0]
    mode = (first.travel_mode or req.travel_mode or "").upper() or req.travel_mode
    if len(legs) == 1:
        req.trip_type = TripType.ONE_WAY.value
        req.from_city, req.to_city, req.travel_date, req.return_date = (
            first.from_city, first.to_city, first.travel_date, None
        )
    elif (
        len(legs) == 2
        and (legs[1].travel_mode or mode) == (first.travel_mode or mode)
        and _same_city(legs[1].from_city, first.to_city)
        and _same_city(legs[1].to_city, first.from_city)
    ):
        req.trip_type = TripType.ROUND_TRIP.value
        req.from_city, req.to_city, req.travel_date, req.return_date = (
            first.from_city, first.to_city, first.travel_date, legs[1].travel_date
        )
    else:
        req.trip_type = TripType.MULTI_CITY.value
        req.from_city = req.to_city = req.travel_date = req.return_date = None
    req.travel_mode = mode
    sync_booked_by(req)


def _task(req, change, seq: int, kind: str, old: dict, new: dict | None, ticket) -> TravelTicketTask:
    return TravelTicketTask(
        travel_request_id=req.id,
        change_id=change.id,
        leg_sequence=seq,
        kind=kind,
        mode=old["mode"] or "FLIGHT",
        booker=old["booked_by"],
        status=TicketTaskStatus.OPEN.value,
        ticket_id=ticket.id,
        travel_trip_id=ticket.travel_trip_id,
        old_leg={**old, "ticket": ticket_snapshot(ticket), "change_reference": change.reference},
        new_leg=new,
    )


async def unlink_from_open_claims(trip_ids: list[int], db: AsyncSession) -> int:
    """Takes cancelled legs' trips off claims not submitted yet (a cancelled trip can't be saved on
    a claim). Submitted claims keep them as they were. Returns how many links went."""
    if not trip_ids:
        return 0
    open_claims = select(ClaimDraft.id).where(ClaimDraft.status.in_(OPEN_CLAIM_STATUSES))
    result = await db.execute(
        delete(ClaimTrip).where(ClaimTrip.trip_id.in_(trip_ids), ClaimTrip.claim_id.in_(open_claims))
    )
    return int(result.rowcount or 0)


async def link_new_leg_to_open_claims(trip: TravelTrip, db: AsyncSession) -> int:
    """A newly booked leg of a trip goes on the trip's claims not submitted yet (a claim covers every
    leg of one trip). Returns how many claims it went on."""
    if trip.travel_request_id is None or trip.id is None:
        return 0
    siblings = select(TravelTrip.id).where(
        TravelTrip.travel_request_id == trip.travel_request_id, TravelTrip.id != trip.id
    )
    claim_ids = (
        await db.execute(
            select(ClaimTrip.claim_id)
            .join(ClaimDraft, ClaimDraft.id == ClaimTrip.claim_id)
            .where(
                ClaimTrip.trip_id.in_(siblings),
                ClaimDraft.status.in_(OPEN_CLAIM_STATUSES),
                ClaimDraft.employee_user_id == trip.employee_user_id,
            )
            .distinct()
        )
    ).scalars().all()
    already = set(
        (await db.execute(select(ClaimTrip.claim_id).where(ClaimTrip.trip_id == trip.id))).scalars().all()
    )
    added = 0
    for claim_id in claim_ids:
        if claim_id not in already:
            db.add(ClaimTrip(claim_id=claim_id, trip_id=trip.id))
            added += 1
    if added:
        await db.flush()
    return added


async def apply_approved_change(change, req, actor_id: int | None, db: AsyncSession) -> None:
    """Makes `change` (just approved) to its trip `req` (loaded with its legs and tickets) and hands
    out the work. Doesn't commit. Never applies a change twice.

    The trip may have been booked further while the change waited (agents keep booking), so whether
    a leg has a ticket is read from the trip now, not from when the change was asked."""
    from app.services.audit_service import log_event
    from app.services.travel_change_service import diff_lines
    from app.services.travel_request_service import _compute_booking_status, _ticket_for_leg

    if getattr(change, "applied_at", None) is not None:
        return
    now = _now()
    rows = {leg.leg_sequence: leg for leg in req.legs or []}
    wanted = {int(leg["seq"]): leg for leg in change.legs or [] if leg.get("seq") is not None}
    picks = {
        int(p["seq"]): p for p in (req.leg_picks or []) if isinstance(p, dict) and p.get("seq") is not None
    }
    tasks: list[TravelTicketTask] = []
    work: dict[str, list[dict]] = {"book": [], "gone": []}
    cancelled_trip_ids: list[int] = []

    for entry in change.diff or []:
        kind, seq = entry.get("kind"), int(entry["seq"])
        if kind == KEEP:
            continue
        if kind == REMOVE:
            row = rows.get(seq)
            if row is None:
                continue
            old = _row_dict(row, req)
            ticket = _ticket_for_leg(req, seq)
            if ticket is not None:
                tasks.append(_task(req, change, seq, TASK_CANCEL, old, None, ticket))
                if ticket.travel_trip_id:
                    cancelled_trip_ids.append(ticket.travel_trip_id)
            else:
                work["gone"].append({"old": old, "new": None})
            req.legs.remove(row)
            picks.pop(seq, None)
            continue
        new = _wanted_dict(wanted.get(seq) or {**(entry.get("new") or {}), "seq": seq})
        if new["pick"]:
            picks[seq] = {**new["pick"], "seq": seq}
        else:
            picks.pop(seq, None)
        if kind == CHANGE:
            row = rows.get(seq)
            if row is None:
                continue
            old = _row_dict(row, req)
            row.from_city, row.to_city, row.travel_date = new["from_city"], new["to_city"], _day(new["travel_date"])
            ticket = _ticket_for_leg(req, seq)
            if ticket is not None:
                tasks.append(_task(req, change, seq, TASK_RESCHEDULE, old, new, ticket))
            else:
                work["book"].append({"old": old, "new": new})
        elif kind == ADD:
            req.legs.append(
                TravelRequestLeg(
                    travel_request_id=req.id,
                    leg_sequence=seq,
                    travel_mode=new["mode"],
                    from_city=new["from_city"],
                    to_city=new["to_city"],
                    travel_date=_day(new["travel_date"]),
                    preferred_time=None,
                    booked_by=new["booked_by"],
                )
            )
            work["book"].append({"old": None, "new": new})

    live = sorted(req.legs or [], key=lambda leg: (leg.travel_date or date.min, leg.leg_sequence))
    req.leg_picks = [picks[leg.leg_sequence] for leg in live if leg.leg_sequence in picks] or None
    req.next_leg_seq = max(
        int(getattr(req, "next_leg_seq", None) or 1),
        *(int(s) + 1 for s in wanted),
        *(leg.leg_sequence + 1 for leg in live),
    )
    sync_trip_summary(req)
    for task in tasks:
        db.add(task)

    reason = f"Removed from the trip by {change.reference}"
    for trip_id in cancelled_trip_ids:
        trip = await db.get(TravelTrip, trip_id)
        if trip is not None and trip.status != TripStatus.CANCELLED:
            trip.status = TripStatus.CANCELLED
            trip.cancelled_at = now
            trip.cancellation_reason = reason
    await db.flush()
    unlinked = await unlink_from_open_claims(cancelled_trip_ids, db)

    before = req.status
    req.status, _pending = _compute_booking_status(
        req, rescheduling={t.leg_sequence for t in tasks if t.kind == TASK_RESCHEDULE}
    )
    change.applied_at = now
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="change_applied",
        actor_id=actor_id,
        old={"status": before},
        new={
            "status": req.status,
            "change_id": change.id,
            "change": change.reference,
            "changes": diff_lines(change.diff or []),
            "tickets_to_cancel": sum(1 for t in tasks if t.kind == TASK_CANCEL),
            "tickets_to_reschedule": sum(1 for t in tasks if t.kind == TASK_RESCHEDULE),
            "taken_off_open_claims": unlinked,
        },
        db=db,
    )
    await db.flush()
    try:
        await hand_out_work(change, req, tasks, work, actor_id, db)
    except Exception:  # noqa: BLE001 — the change is made either way; the desk can resend from the trip
        logger.exception("Handing out the work of %s failed", change.reference)


# ---------------------------------------------------------------- who does what


def _task_line(task: TravelTicketTask, *, you: bool = False) -> str:
    old = task.old_leg or {}
    ticket = (old.get("ticket") or {}).get("pnr")
    pnr = f" (PNR {ticket})" if ticket else ""
    if task.kind == TASK_CANCEL:
        return f"Cancel {old.get('label') or leg_label(old)}{pnr}"
    new = task.new_leg or {}
    return f"Reschedule {old.get('label') or leg_label(old)}{pnr} to {new.get('label') or leg_label(new)}"


async def _sender_id(change, req, actor_id: int | None, db: AsyncSession) -> int:
    """Whose name the agents' fresh links go out in (their uploads are attributed to them): the HRBP
    who approved the change, else its last approver, else an HRBP, else the traveller — never
    nobody."""
    from app.services.travel_change_service import change_stages

    stages = await change_stages(change.id, db)
    hrbp = next(
        (s for s in stages if s.required_role == Role.HRBP_HR.value and s.decided_by_user_id), None
    )
    if hrbp is not None:
        return hrbp.decided_by_user_id
    if actor_id:
        return actor_id
    hrbp_id = (
        await db.execute(
            select(User.id).where(User.role == Role.HRBP_HR, User.is_active.is_(True)).order_by(User.id)
        )
    ).scalars().first()
    return hrbp_id or req.employee_user_id


async def send_change_to_agents(
    change, req, by_mode: dict[str, dict], sent_by_user_id: int, db: AsyncSession
) -> list[str]:
    """Emails each agent with work in `by_mode` ({mode: {cancel, reschedule, book, gone}}) their
    part, with a fresh link (their earlier one stops working). Returns the modes emailed."""
    from app.core.config import settings
    from app.models.expense_category import CompanyProfile
    from app.models.travel_request import TravelAgentLink
    from app.services.agent_booking_email import build_agent_change_email
    from app.services.audit_service import log_event
    from app.services.notification_service import send_email_in_background
    from app.services.travel_request_service import LEGACY_ALL_LEGS, agent_emails, refresh_agent_link

    if not by_mode:
        return []
    profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    company_name = ((profile.company_name if profile else None) or "").strip() or "Your client"
    emails = await agent_emails(db)
    links = {
        link.mode: link
        for link in (
            await db.execute(select(TravelAgentLink).where(TravelAgentLink.travel_request_id == req.id))
        ).scalars().all()
    }
    owner = await db.get(User, req.employee_user_id)
    traveller = (owner.full_name or owner.email) if owner else "An employee"
    sent: list[str] = []
    for mode, parts in by_mode.items():
        address = emails.get(mode)
        if not address or not any(parts.values()):
            continue
        link = await refresh_agent_link(req, mode, address, sent_by_user_id, links, db)
        subject, text, html = build_agent_change_email(
            company_name=company_name,
            reference=travel_ref(req),
            change_reference=change.reference,
            traveller=traveller,
            mode=mode,
            cancel=parts["cancel"],
            reschedule=parts["reschedule"],
            book=parts["book"],
            gone=parts["gone"],
            link=f"{settings.app_url}/book/{link.token}",
        )
        try:
            send_email_in_background(address, f"[Travora] {subject}", text, html)  # no wait for the mail server
        except Exception as e:  # noqa: BLE001 — the link is saved; a mail failure shouldn't undo the change
            logger.exception("Failed to email the %s agent about %s: %s", mode, change.reference, e)
        await log_event(
            entity_type="travel_request",
            entity_id=str(req.id),
            action="change_sent_to_agent",
            actor_id=sent_by_user_id,
            old=None,
            new={
                "change": change.reference,
                "agent": mode,
                "agent_email": address,
                **{key: len(items) for key, items in parts.items()},
            },
            db=db,
        )
        sent.append(mode)
    legacy = links.get(LEGACY_ALL_LEGS)
    if sent and legacy is not None:
        await db.delete(legacy)
        await db.flush()
    return sent


async def hand_out_work(
    change, req, tasks: list[TravelTicketTask], work: dict, actor_id: int | None, db: AsyncSession
) -> None:
    """Tells each booker their part of an applied change (see the module docstring)."""
    from app.models.claim_workflow import NotificationCategory
    from app.services.notification_service import create_notification
    from app.services.self_booked_travel_service import upload_link
    from app.services.travel_request_service import AGENT_MODES, agent_emails

    emails = await agent_emails(db)
    live_agents = {link.mode for link in req.live_agent_links} if hasattr(req, "live_agent_links") else set()
    by_mode: dict[str, dict] = defaultdict(lambda: {"cancel": [], "reschedule": [], "book": [], "gone": []})
    desk: list[str] = []
    mine: list[str] = []

    def agents_leg(mode: str) -> bool:
        return mode in AGENT_MODES and bool(emails.get(mode))

    for task in tasks:
        item = {"old": task.old_leg, "new": task.new_leg}
        key = "cancel" if task.kind == TASK_CANCEL else "reschedule"
        if task.booker == SELF:
            mine.append(_task_line(task))
        elif agents_leg(task.mode):
            by_mode[task.mode][key].append(item)
        else:
            desk.append(_task_line(task))
    for item in work.get("book", []):
        leg = item["new"]
        if leg["booked_by"] == SELF:
            mine.append(f"Book {leg['label']} ({MODE_WORDS.get(leg['mode'], '')}) and upload its ticket")
        elif agents_leg(leg["mode"]):
            by_mode[leg["mode"]]["book"].append(item)
        else:
            desk.append(f"Book {leg['label']} ({MODE_WORDS.get(leg['mode'], '')})")
    for item in work.get("gone", []):
        leg = item["old"]
        if leg["booked_by"] == SELF:
            continue
        if agents_leg(leg["mode"]) and (leg["mode"] in live_agents or leg["mode"] in by_mode):
            by_mode[leg["mode"]]["gone"].append(item)
        elif not agents_leg(leg["mode"]):
            desk.append(f"No longer needed: {leg['label']} (not booked yet)")

    sender = await _sender_id(change, req, actor_id, db)
    sent = await send_change_to_agents(change, req, dict(by_mode), sender, db)
    ref = travel_ref(req)

    if mine:
        await create_notification(
            user_id=req.employee_user_id,
            title=f"Update your tickets: {ref}",
            body=f"Your change {change.reference} is approved. For the tickets you book yourself: "
            + "; ".join(mine)
            + ". Enter any charges when you do — you can claim them.",
            link=upload_link(req.id),
            category="ACTION_REQUIRED",
            db=db,
        )

    lines = [f"{change.reference} was approved and made to the trip."]
    if sent:
        lines.append("Sent to the " + " and the ".join(f"{MODE_WORDS[m]} agent" for m in sent) + ".")
    if desk:
        lines.append("For the Travel Desk: " + "; ".join(desk) + ".")
    if mine:
        lines.append("The traveller updates the tickets they booked themselves.")
    hrbps = (
        await db.execute(select(User.id).where(User.role == Role.HRBP_HR, User.is_active.is_(True)))
    ).scalars().all()
    for hrbp_id in hrbps:
        await create_notification(
            user_id=hrbp_id,
            title=f"Changes to make: {ref}" if desk else f"Trip changed: {ref}",
            body=" ".join(lines),
            link=f"/travel-desk?view=all&open={req.id}",
            category="ACTION_REQUIRED" if desk else NotificationCategory.CLAIM_UPDATE.value,
            db=db,
            # Only work for the desk is emailed (as "Pending Travel Booking" is); the rest is in Travora.
            send_email=bool(desk),
        )

    if sent or desk:
        from app.services.admin_travel_email import email_admins_change_approved

        await email_admins_change_approved(
            change,
            req,
            agents=[{"mode": m, "parts": by_mode[m]} for m in sent],
            desk=desk,
            traveller_lines=mine,
            db=db,
        )
