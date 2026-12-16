"""What admins get about trips the company books, now that they don't approve travel requests
(workflow_service.NO_ADMIN_TRAVEL_ROUTES): an email when an approved trip goes to the travel agent,
and a final one once every leg is booked, with the tickets and any other booking documents
attached and the notes that came with them. And one whenever an IT admin switches a trip between
company and self booking (admin_edit_service).

Every active user with the Admin role gets each. Neither ever gets in the way of the booking: a
failure is logged, not raised. Email-client safe, in the same style as the agent's email
(agent_booking_email): tables and inline styles only."""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime
from decimal import Decimal
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import storage as file_storage
from app.core.references import travel_ref
from app.core.timezone import format_datetime
from app.models.auth import Role, User
from app.services.agent_booking_email import (
    BRAND,
    BRAND_DARK,
    INK,
    LINE,
    MODE_LABELS,
    MUTED,
    SOFT,
    TRIP_TYPE_LABELS,
    _day,
    _fact,
    _leg_rows,
    pick_lines,
)

logger = logging.getLogger(__name__)

# Attachments stop here (the whole email): encoding adds about a third, which keeps the email
# inside common mail-server limits (~25 MB). Files past it are listed by name instead. Admins
# read these in their own inbox and needn't sign in to Travora: the only link is each admin's own
# private one to talk to the agents (agent_conversation_service), which needs no sign-in either.
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024

ROLE_LABELS = {
    "REPORTING_MANAGER": "Manager",
    "DEPARTMENT_HEAD": "Department head",
    "FUNCTION_HEAD": "Function head",
    "HRBP_HR": "HRBP",
    "CEO": "CEO",
    "GROUP_HEAD_HR": "Group Head HR",
    "PAYROLL": "Payroll",
    "FINANCE": "Finance",
    "IT_ADMIN": "IT Admin",
    "RECRUITER": "Recruiter",
}


def _trip_label(trip_type: str | None) -> str:
    return TRIP_TYPE_LABELS.get(trip_type or "", (trip_type or "Trip").replace("_", " ").title())


def _route(legs: list[dict]) -> str:
    first = legs[0] if legs else {}
    return f"{first.get('from_city') or '—'} → {first.get('to_city') or '—'}"


def _money(value) -> str:
    return f"₹{Decimal(str(value)):,.2f}"


def _shell(*, subject: str, preheader: str, badge: str, heading: str, intro: str, body: str, footer: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{escape(subject)}</title>
</head>
<body style="margin:0;padding:0;background:#eef2f0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;-webkit-text-size-adjust:100%;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#eef2f0;">{escape(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#eef2f0;">
<tr><td align="center" style="padding:32px 12px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid {LINE};">
    <tr><td bgcolor="{BRAND}" style="background:{BRAND};background-image:linear-gradient(135deg,{BRAND} 0%,{BRAND_DARK} 100%);padding:22px 32px;">
      <div style="font-size:20px;line-height:26px;font-weight:800;color:#ffffff;letter-spacing:-0.3px;">Travora</div>
    </td></tr>
    <tr><td style="padding:30px 32px 6px 32px;">
      <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:#e7f3ee;color:{BRAND};font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">{escape(badge)}</div>
      <h1 style="margin:14px 0 0 0;font-size:24px;line-height:31px;font-weight:800;color:{INK};letter-spacing:-0.4px;">{escape(heading)}</h1>
      <p style="margin:8px 0 0 0;font-size:15px;line-height:23px;color:{MUTED};">{intro}</p>
    </td></tr>
    {body}
    <tr><td style="padding:18px 32px;background:{SOFT};border-top:1px solid {LINE};font-size:12px;line-height:18px;color:{MUTED};text-align:center;">
      {footer}<br>This is an automated email; replies to it aren't monitored.
    </td></tr>
  </table>
</td></tr>
</table>
</body>
</html>"""


def _facts_block(rows: list[tuple[str, str]]) -> str:
    """rows: (label, html-safe value)."""
    facts = "".join(_fact(label, value, i > 0) for i, (label, value) in enumerate(rows))
    return f"""
    <tr><td style="padding:20px 32px 8px 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{facts}</table>
    </td></tr>"""


def _section(title: str, inner: str) -> str:
    return f"""
    <tr><td style="padding:16px 32px 8px 32px;">
      <div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{MUTED};margin-bottom:8px;">{escape(title)}</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid {LINE};border-radius:10px;">{inner}</table>
    </td></tr>"""


def _notes_block(title: str, notes: str) -> str:
    return f"""
    <tr><td style="padding:16px 32px 8px 32px;">
      <div style="padding:14px 16px;border-left:3px solid {BRAND};background:{SOFT};border-radius:0 8px 8px 0;">
        <div style="font-size:10px;line-height:14px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{BRAND};">{escape(title)}</div>
        <div style="font-size:14px;line-height:21px;color:{INK};margin-top:4px;">{escape(notes)}</div>
      </div>
    </td></tr>"""


AGENT_TITLES = {"FLIGHT": "Flight agent", "TRAIN": "Train agent"}


def _talk_block(link: str) -> str:
    """The admin's way into the booking conversation with the agents."""
    return f"""
    <tr><td style="padding:18px 32px 4px 32px;">
      <div style="padding:16px;border:1px solid {LINE};border-radius:10px;">
        <div style="font-size:14px;line-height:21px;font-weight:700;color:{INK};">Talk to the agent about the tickets</div>
        <div style="font-size:13px;line-height:19px;color:{MUTED};margin-top:4px;">The agent sends you ticket options, and books a leg only once one of you chooses its ticket (&ldquo;Book this one&rdquo;). You'll get an email whenever they write.</div>
        <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin-top:12px;"><tr>
          <td bgcolor="{BRAND}" style="border-radius:8px;">
            <a href="{escape(link, quote=True)}" style="display:inline-block;padding:11px 22px;font-size:14px;line-height:18px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:8px;">Open the conversation &rarr;</a>
          </td>
        </tr></table>
        <div style="font-size:11px;line-height:16px;color:{MUTED};margin-top:10px;">This link is yours alone and needs no sign-in &mdash; don't forward it.</div>
      </div>
    </td></tr>"""


def build_sent_to_agent_email(
    *,
    reference: str,
    traveller: str,
    route: str,
    trip_type: str | None,
    agents: list[dict],
    desk_legs: list[dict],
    approved_by: list[str],
    sent_at: datetime,
    notes: str | None,
    talk_link: str | None = None,
) -> tuple[str, str, str]:
    """(subject, plain text, html): who books which leg of an approved trip. `agents`: [{mode,
    email, legs}] — each agent's legs as emailed to them; `desk_legs`: the legs the Travel Desk
    books (bus legs, or an agent's while their email isn't set). Legs as for the agent's email:
    [{label, mode, from_city, to_city, travel_date, pick}]. `approved_by`: "Name (Role)" in order.
    `talk_link`: this admin's private link to talk to the agents about the trip (no sign-in)."""
    subject = f"Sent for booking: {traveller}, {route} — {reference}"
    when = format_datetime(sent_at)
    approvals = " → ".join(approved_by) or "—"
    intro = (
        f"{escape(reference)} was approved and sent for booking. You'll get another email with the "
        "tickets once it's booked. There's nothing you have to do."
    )

    def leg_line(leg: dict) -> str:
        return (
            f"  {leg['label']} ({MODE_LABELS.get(leg['mode'], leg['mode'])}): "
            f"{leg['from_city']} -> {leg['to_city']}, {_day(leg.get('travel_date'))}"
        )

    text_lines = [
        f"{reference} was approved and sent for booking.",
        "You'll get another email with the tickets once it's booked. There's nothing for you to do.",
        "",
        f"Traveller: {traveller}",
        f"Trip: {_trip_label(trip_type)}",
        f"Approved by: {approvals}",
        f"Sent: {when}",
    ]
    for agent in agents:
        text_lines += ["", f"{AGENT_TITLES.get(agent['mode'], 'Travel agent')} ({agent['email']}) books:"]
        text_lines += [leg_line(leg) for leg in agent["legs"]]
    if desk_legs:
        text_lines += ["", "The Travel Desk books:"]
        text_lines += [leg_line(leg) for leg in desk_legs]
    if notes:
        text_lines += ["", f"Traveller's notes: {notes}"]
    if talk_link:
        text_lines += [
            "",
            "The agent sends you ticket options and books a leg only once one of you chooses its ticket:",
            talk_link,
            "This link is yours alone and needs no sign-in — don't forward it.",
        ]

    body = _facts_block(
        [
            ("Traveller", escape(traveller)),
            ("Trip", escape(_trip_label(trip_type))),
            ("Approved by", escape(approvals)),
            ("Sent", escape(when)),
        ]
    )
    for agent in agents:
        body += _section(f"{AGENT_TITLES.get(agent['mode'], 'Travel agent')} · {agent['email']}", _leg_rows(agent["legs"]))
    if desk_legs:
        body += _section("The Travel Desk books", _leg_rows(desk_legs))
    if notes:
        body += _notes_block("Notes from the traveller", notes)
    if talk_link:
        body += _talk_block(talk_link)
    body += '<tr><td style="height:22px;line-height:22px;font-size:0;">&nbsp;</td></tr>'
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route} · sent for booking",
        badge=f"Sent for booking · {reference}",
        heading=f"{traveller}'s trip has been sent for booking",
        intro=intro,
        body=body,
        footer="Sent to admins for every trip the company books.",
    )
    return subject, "\n".join(text_lines), html


def build_booked_email(
    *,
    reference: str,
    traveller: str,
    trip_type: str | None,
    legs: list[dict],
    documents: list[dict],
    booked_by: str,
    left_out: list[str],
) -> tuple[str, str, str]:
    """(subject, plain text, html). `legs`: [{label, mode, from_city, to_city, travel_date, pnr,
    travel_class, amount, notes, filename}] — filename None when it isn't attached. `documents`:
    other booking documents, [{description, filename}]. `left_out`: files not attached (too big
    for one email, or missing on the server), named."""
    route = _route(legs)
    subject = f"Booked: {traveller}, {route} — {reference}"
    amounts = [Decimal(str(leg["amount"])) for leg in legs if leg.get("amount") is not None]
    total = _money(sum(amounts, Decimal("0"))) if amounts else None
    attached_any = any(leg.get("filename") for leg in legs) or any(d.get("filename") for d in documents)
    intro = (
        f"Every leg of {escape(reference)} is booked by {escape(booked_by)}."
        + (" The tickets are attached" + (" with the other booking documents." if documents else ".") if attached_any else "")
    )

    text_lines = [
        f"Every leg of {reference} is booked by {booked_by}.",
        "",
        f"Traveller: {traveller}",
        f"Trip: {_trip_label(trip_type)}",
        *([f"Total fare: {total}"] if total else []),
        "",
    ]
    for leg in legs:
        text_lines.append(
            f"{leg['label']} ({MODE_LABELS.get(leg['mode'], leg['mode'])}): "
            f"{leg['from_city']} -> {leg['to_city']}, {_day(leg.get('travel_date'))}"
        )
        details = " · ".join(
            x
            for x in (
                f"PNR / booking ref {leg['pnr']}" if leg.get("pnr") else None,
                leg.get("travel_class"),
                _money(leg["amount"]) if leg.get("amount") is not None else None,
            )
            if x
        )
        if details:
            text_lines.append(f"  {details}")
        if leg.get("notes"):
            text_lines.append(f"  Notes: {leg['notes']}")
        if leg.get("filename"):
            text_lines.append(f"  Ticket attached: {leg['filename']}")
    if documents:
        text_lines += ["", "Other booking documents:"]
        text_lines += [f"  {d.get('description') or 'Document'}: {d.get('filename') or 'not attached'}" for d in documents]
    if left_out:
        text_lines += ["", "Not attached (the Travel Desk has them on the trip): " + ", ".join(left_out)]

    leg_rows = []
    for i, leg in enumerate(legs):
        top = "" if i == 0 else f"border-top:1px solid {LINE};"
        details = " · ".join(
            escape(x)
            for x in (
                f"PNR {leg['pnr']}" if leg.get("pnr") else None,
                leg.get("travel_class"),
                _money(leg["amount"]) if leg.get("amount") is not None else None,
            )
            if x
        )
        notes = (
            f'<div style="margin-top:8px;padding:8px 10px;background:{SOFT};border-radius:8px;font-size:13px;line-height:19px;color:{INK};">'
            f'<b style="color:{BRAND};">Notes:</b> {escape(leg["notes"])}</div>'
            if leg.get("notes")
            else ""
        )
        attached = (
            f'<div style="font-size:12px;line-height:18px;color:{MUTED};margin-top:4px;">Attached: {escape(leg["filename"])}</div>'
            if leg.get("filename")
            else ""
        )
        leg_rows.append(
            f"""
            <tr><td style="padding:16px 20px;{top}">
              <div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:{MUTED};">{escape(leg['label'])} · {escape(MODE_LABELS.get(leg['mode'], str(leg['mode']).title()))}</div>
              <div style="font-size:17px;line-height:24px;font-weight:700;color:{INK};margin-top:2px;">{escape(leg['from_city'] or '—')} &rarr; {escape(leg['to_city'] or '—')}</div>
              <div style="font-size:13px;line-height:19px;color:{MUTED};margin-top:1px;">{escape(_day(leg.get('travel_date')))}</div>
              {f'<div style="font-size:13px;line-height:19px;color:{INK};font-weight:600;margin-top:6px;">{details}</div>' if details else ''}
              {notes}{attached}
            </td></tr>"""
        )
    doc_rows = "".join(
        f"""<tr><td style="padding:12px 20px;{'' if i == 0 else f'border-top:1px solid {LINE};'}font-size:13px;line-height:19px;color:{INK};">
              <b>{escape(d.get('description') or 'Document')}</b>
              <div style="font-size:12px;line-height:18px;color:{MUTED};">{escape(('Attached: ' + d['filename']) if d.get('filename') else 'Not attached')}</div>
            </td></tr>"""
        for i, d in enumerate(documents)
    )
    left_out_block = (
        f"""
    <tr><td style="padding:16px 32px 0 32px;">
      <div style="padding:12px 14px;background:#fff8eb;border:1px solid #f5dfb3;border-radius:8px;font-size:12px;line-height:18px;color:#7a5512;">
        <b>Not attached:</b> {escape(', '.join(left_out))}. The Travel Desk has them on the trip.
      </div>
    </td></tr>"""
        if left_out
        else ""
    )
    body = (
        _facts_block(
            [
                ("Traveller", escape(traveller)),
                ("Trip", escape(_trip_label(trip_type))),
                ("Booked by", escape(booked_by)),
                *([("Total fare", escape(total))] if total else []),
            ]
        )
        + _section("Tickets", "".join(leg_rows))
        + (_section("Other booking documents", doc_rows) if documents else "")
        + left_out_block
        + '<tr><td style="height:22px;line-height:22px;font-size:0;">&nbsp;</td></tr>'
    )
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route} · booked",
        badge=f"Booked · {reference}",
        heading=f"{traveller}'s trip is booked",
        intro=intro,
        body=body,
        footer="Sent to admins for every trip the company books.",
    )
    return subject, "\n".join(text_lines), html


async def admin_email_addresses(db: AsyncSession) -> list[str]:
    """Every active Admin's email address."""
    rows = (
        await db.execute(select(User.email).where(User.role == Role.ADMIN, User.is_active.is_(True)).order_by(User.id))
    ).scalars().all()
    return list(dict.fromkeys(e.strip() for e in rows if e and e.strip()))


async def _send_to_admins(db: AsyncSession, subject: str, text: str, html: str, attachments=None) -> int:
    from app.services.notification_service import send_email_async

    sent = 0
    for address in await admin_email_addresses(db):
        try:
            if await send_email_async(
                to_email=address, subject=f"[Travora] {subject}", body_text=text, body_html=html, attachments=attachments
            ):
                sent += 1
        except Exception as e:  # noqa: BLE001 — one admin's mail failing never stops the others
            logger.exception("Failed to email admin %s: %s", address, e)
    return sent


async def _approved_by(travel_request_id: int, db: AsyncSession) -> list[str]:
    """Who approved the request, in order: its approval steps, or the exception route's steps when
    it went that way instead. "Name (Role)"."""
    from app.models.claim_workflow import ExceptionApproval, ExceptionRequest
    from app.models.travel_request import TravelRequestApprovalStage

    stages = (
        await db.execute(
            select(TravelRequestApprovalStage.decided_by_user_id, TravelRequestApprovalStage.required_role)
            .where(
                TravelRequestApprovalStage.travel_request_id == travel_request_id,
                TravelRequestApprovalStage.status == "APPROVED",
            )
            .order_by(TravelRequestApprovalStage.stage_number, TravelRequestApprovalStage.id)
        )
    ).all()
    steps = (
        await db.execute(
            select(ExceptionApproval.acted_by_user_id, ExceptionApproval.required_role)
            .join(ExceptionRequest, ExceptionRequest.id == ExceptionApproval.exception_request_id)
            .where(ExceptionRequest.travel_request_id == travel_request_id, ExceptionApproval.status == "APPROVED")
            .order_by(ExceptionApproval.acted_at, ExceptionApproval.id)
        )
    ).all()
    out = []
    for user_id, role in [*stages, *steps]:
        user = await db.get(User, user_id) if user_id else None
        name = (user.full_name or user.email) if user else "Someone"
        entry = f"{name} ({ROLE_LABELS.get(role, str(role).replace('_', ' ').title())})"
        if entry not in out:
            out.append(entry)
    return out


async def email_admins_sent_to_agent(
    req, *, agents: list[dict], desk_legs: list[dict], sent_at: datetime, db: AsyncSession
) -> int:
    """Tell the admins an approved trip has been sent for booking, and who books which leg (see
    build_sent_to_agent_email). Once per trip, on approval. Returns how many got it; never raises."""
    from app.services.travel_request_service import _trip_route_and_dates

    try:
        if not agents and not desk_legs:
            return 0
        owner = await db.get(User, req.employee_user_id)
        from_city, to_city, _start, _end = _trip_route_and_dates(req)
        fields = dict(
            reference=travel_ref(req),
            traveller=(owner.full_name or owner.email) if owner else "An employee",
            route=f"{from_city or '—'} → {to_city or '—'}",
            trip_type=req.trip_type,
            agents=agents,
            desk_legs=desk_legs,
            approved_by=await _approved_by(req.id, db),
            sent_at=sent_at,
            notes=req.notes,
        )
        if not agents:  # the Travel Desk books it all: nobody to talk to
            return await _send_to_admins(db, *build_sent_to_agent_email(**fields))
        # With an agent: each admin gets their own private link to talk to them.
        from app.services.agent_conversation_service import admin_link_token, admin_link_url
        from app.services.notification_service import send_email_async

        sent = 0
        admins = (
            await db.execute(select(User).where(User.role == Role.ADMIN, User.is_active.is_(True)).order_by(User.id))
        ).scalars().all()
        for user in admins:
            address = (user.email or "").strip()
            if not address:
                continue
            subject, text, html = build_sent_to_agent_email(
                **fields, talk_link=admin_link_url(await admin_link_token(req.id, user.id, db))
            )
            try:
                if await send_email_async(
                    to_email=address, subject=f"[Travora] {subject}", body_text=text, body_html=html
                ):
                    sent += 1
            except Exception as e:  # noqa: BLE001 — one admin's mail failing never stops the others
                logger.exception("Failed to email admin %s: %s", address, e)
        return sent
    except Exception as e:  # noqa: BLE001 — never undo or block sending the trip for booking
        logger.exception("Failed to email admins that TR-%s was sent for booking: %s", req.id, e)
        return 0


SWITCH_STATUS_TEXT = {
    "PENDING": "Waiting for approval",
    "PENDING_EXCEPTION": "Waiting for exception approval",
    "APPROVED": "Approved",
    "PARTIALLY_BOOKED": "Partly booked",
}


def _changes_rows(changes: list[dict]) -> str:
    rows = []
    for i, c in enumerate(changes):
        top = "" if i == 0 else f"border-top:1px solid {LINE};"
        rows.append(
            f"""<tr><td style="padding:10px 16px;{top}font-size:13px;line-height:19px;color:{INK};">
              <b>{escape(str(c.get('label') or ''))}:</b>
              <span style="color:{MUTED};text-decoration:line-through;">{escape(str(c.get('before') or '—'))}</span>
              &rarr; <b>{escape(str(c.get('after') or '—'))}</b>
            </td></tr>"""
        )
    return "".join(rows)


def build_booking_switch_email(
    *,
    reference: str,
    traveller: str,
    route: str,
    trip_type: str | None,
    status: str,
    to_self: bool,
    legs: list[dict],
    other_changes: list[dict],
    agents_had_it: list[str],
    agents_book_it: bool,
    changed_at: datetime,
    mixed: bool = False,
    self_legs: list[str] | None = None,
) -> tuple[str, str, str]:
    """(subject, plain text, html): an IT admin switched a trip — or some of its legs — between
    company and self booking. `legs` as for the agent's email; `other_changes`: what else that edit
    changed, [{label, before, after}]; `agents_had_it`: the agents (FLIGHT / TRAIN) whose booking
    link it cancelled; `agents_book_it`: some leg is the travel agent's to book. `mixed`: the trip
    is now booked some legs each way, the employee booking `self_legs` (their names)."""
    approved = status in ("APPROVED", "PARTIALLY_BOOKED")
    when = format_datetime(changed_at)
    whose = [f"the {AGENT_TITLES.get(m, 'Travel agent').lower()}'s" for m in agents_had_it]
    links = "booking links now say" if len(whose) > 1 else "booking link now says"
    if mixed:
        names = [n for n in (self_legs or []) if n]
        theirs = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names) or "some legs"
        subject = f"Changed who books: {traveller}, {route} — {reference}"
        heading = f"{traveller} is booking some legs themselves now"
        badge = f"Company + self booking · {reference}"
        lead = (
            f"{reference} has been changed by IT Admin, with permission: {traveller} books {theirs} "
            "themselves, and the company books the rest."
        )
        what = (
            f"It stays approved. {traveller} books and uploads the tickets for their legs; the Travel Desk sends "
            "the rest for booking."
            if approved
            else f"It's still waiting for approval; once it's approved, {traveller} books their legs and the "
            "rest goes for booking."
        )
        agent_line = (
            f"{' and '.join(whose).capitalize()} {links} the booking for {traveller} is no longer valid, as "
            "the company doesn't book any of that agent's legs now."
            if whose
            else ""
        )
        sentences = [lead, what, agent_line, "There's nothing you have to do."]
    elif to_self:
        subject = f"Changed to self booking: {traveller}, {route} — {reference}"
        heading = f"{traveller} is booking their own tickets now"
        badge = f"Self booking · {reference}"
        lead = f"{reference} has been changed from corporate booking to self booking by IT Admin, with permission."
        what = (
            f"It stays approved, and {traveller} books and uploads their own tickets."
            if approved
            else f"It's still waiting for approval; once it's approved, {traveller} books and uploads their own "
            "tickets."
        )
        agent_line = (
            f"{' and '.join(whose).capitalize()} {links} the booking for {traveller} is no longer valid, so "
            "it won't be booked there."
            if whose
            else ""
        )
        sentences = [lead, what, agent_line, "There's nothing you have to do."]
    else:
        subject = f"Changed to corporate booking: {traveller}, {route} — {reference}"
        heading = f"The company is booking {traveller}'s trip now"
        badge = f"Corporate booking · {reference}"
        lead = f"{reference} has been changed from self booking to corporate booking by IT Admin, with permission."
        if approved:
            what = (
                "It stays approved. The Travel Desk sends it to the travel agent, who'll send you ticket "
                "options to choose from; you'll get the tickets by email once it's booked."
                if agents_book_it
                else "It stays approved, and the Travel Desk books it; you'll get the tickets by email once it's "
                "booked."
            )
        else:
            what = (
                "It's still waiting for approval; once it's approved it goes for booking and you'll get the "
                "usual emails."
            )
        sentences = [lead, what]
    intro_text = " ".join(s for s in sentences if s)

    text_lines = [
        intro_text,
        "",
        f"Traveller: {traveller}",
        f"Trip: {_trip_label(trip_type)}",
        f"Status: {SWITCH_STATUS_TEXT.get(status, status.replace('_', ' ').title())}",
        f"Changed: {when}",
        "",
        "The trip:",
    ]
    for leg in legs:
        text_lines.append(
            f"  {leg['label']} ({MODE_LABELS.get(leg['mode'], leg['mode'])}): "
            f"{leg['from_city']} -> {leg['to_city']}, {_day(leg.get('travel_date'))}"
        )
        asked = pick_lines(leg.get("pick"))
        if asked:
            text_lines.append("    Traveller asked for:")
            text_lines += [f"      {line}" for line in asked]
    if other_changes:
        text_lines += ["", "Also changed:"]
        text_lines += [
            f"  {c.get('label')}: {c.get('before') or '—'} -> {c.get('after') or '—'}" for c in other_changes
        ]

    body = _facts_block(
        [
            ("Traveller", escape(traveller)),
            ("Trip", escape(_trip_label(trip_type))),
            ("Status", escape(SWITCH_STATUS_TEXT.get(status, status.replace("_", " ").title()))),
            ("Changed", escape(when)),
            ("Changed by", "IT Admin, with permission"),
        ]
    )
    if legs:
        body += _section("The trip", _leg_rows(legs))
    if other_changes:
        body += _section("Also changed", _changes_rows(other_changes))
    body += '<tr><td style="height:22px;line-height:22px;font-size:0;">&nbsp;</td></tr>'
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route} · now "
        f"{'company + self' if mixed else 'self' if to_self else 'company'} booking",
        badge=badge,
        heading=heading,
        intro=escape(intro_text),
        body=body,
        footer="Sent to admins whenever a trip is switched between company and self booking.",
    )
    return subject, "\n".join(text_lines), html


async def email_admins_booking_switched(
    req, *, to_self: bool, changes: list[dict], agents_had_it: list[str], db: AsyncSession, mixed: bool = False
) -> int:
    """Tell every active admin, once, that an IT admin switched this trip — or some of its legs —
    between company and self booking (build_booking_switch_email). `req` with its legs loaded.
    Returns how many got it; never raises."""
    from app.core.timezone import now_ist
    from app.services.leg_booking import BOOKED_BY_SELF
    from app.services.travel_request_service import (
        AGENT_MODES,
        _agent_email_legs,
        _segments_for_request,
        _trip_route_and_dates,
        segment_mode,
    )

    try:
        owner = await db.get(User, req.employee_user_id)
        from_city, to_city, _start, _end = _trip_route_and_dates(req)
        segments = _segments_for_request(req)
        legs = _agent_email_legs(req, segments)
        if mixed:
            # Who books each leg, beside it.
            for leg, seg in zip(legs, segments, strict=False):
                who = "booked by the employee" if seg.get("booked_by") == BOOKED_BY_SELF else "booked by the company"
                leg["label"] = f"{leg['label']} · {who}"
        subject, text, html = build_booking_switch_email(
            reference=travel_ref(req),
            traveller=(owner.full_name or owner.email) if owner else "An employee",
            route=f"{from_city or '—'} → {to_city or '—'}",
            trip_type=req.trip_type,
            status=req.status,
            to_self=to_self,
            legs=legs,
            # The switch itself, and the choices of travel it drops or needs (the legs show those).
            other_changes=[
                {k: c.get(k) for k in ("label", "before", "after")}
                for c in changes
                if c.get("field") != "booked_by"
                and not str(c.get("field") or "").endswith("_booked_by")
                and not str(c.get("field") or "").startswith("pick_")
            ],
            agents_had_it=agents_had_it,
            agents_book_it=any(
                segment_mode(req, s) in AGENT_MODES for s in segments if s.get("booked_by") != BOOKED_BY_SELF
            ),
            changed_at=now_ist(),
            mixed=mixed,
            self_legs=[s["label"] for s in segments if s.get("booked_by") == BOOKED_BY_SELF],
        )
        return await _send_to_admins(db, subject, text, html)
    except Exception as e:  # noqa: BLE001 — the edit is saved either way
        logger.exception("Failed to email admins that TR-%s switched company / self booking: %s", req.id, e)
        return 0


def _attachment_name(reference: str, prefix: str, filename: str, taken: set[str]) -> str:
    """'TR-0012 Leg 1 - ticket.pdf': plain ASCII (safe in a mail header in every mail app) and
    unique in this email."""
    ascii_name = unicodedata.normalize("NFKD", filename or "file").encode("ascii", "ignore").decode()
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", ascii_name).strip() or "file"
    name = f"{reference} {prefix} - {clean}"[:180]
    base, n = name, 2
    while name.lower() in taken:
        stem, dot, ext = base.rpartition(".")
        name = f"{stem} ({n}).{ext}" if dot else f"{base} ({n})"
        n += 1
    taken.add(name.lower())
    return name


async def email_admins_trip_booked(request_id: int, db: AsyncSession) -> int:
    """Tell the admins a trip the company booked is fully booked, with every leg's ticket and the
    other booking documents attached (up to MAX_ATTACHMENT_BYTES in all) and the notes that came
    with them. Not for a trip the employee booked themselves. Returns how many got it; never
    raises."""
    from app.models.travel_request import TravelRequest
    from app.services.travel_request_service import _leg_position, _segments_for_request

    try:
        req = (
            await db.execute(
                select(TravelRequest)
                .options(
                    selectinload(TravelRequest.legs),
                    selectinload(TravelRequest.tickets),
                    selectinload(TravelRequest.supporting_documents),
                )
                .where(TravelRequest.id == request_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if getattr(req, "booked_by", None) == "SELF":
            return 0
        if not await admin_email_addresses(db):
            return 0
        reference = travel_ref(req)
        owner = await db.get(User, req.employee_user_id)
        traveller = (owner.full_name or owner.email) if owner else "An employee"

        latest: dict[int, object] = {}
        for ticket in sorted(req.tickets, key=lambda t: (t.uploaded_at or datetime.min, t.id)):
            latest[ticket.leg_sequence] = ticket
        attachments: list[dict] = []
        left_out: list[str] = []
        taken: set[str] = set()
        budget = MAX_ATTACHMENT_BYTES

        attached_paths: dict[str, str | None] = {}

        async def attach(path: str, filename: str, prefix: str) -> str | None:
            # One ticket covering several legs (shared_ticket) is attached once, named for each.
            if path in attached_paths:
                return attached_paths[path]
            attached_paths[path] = name = await attach_file(path, filename, prefix)
            return name

        async def attach_file(path: str, filename: str, prefix: str) -> str | None:
            nonlocal budget
            content = await file_storage.read(path)
            if content is None:
                left_out.append(f"{filename} (missing on the server)")
                return None
            size = len(content)
            if size > budget:
                left_out.append(f"{filename} (too large to attach)")
                return None
            name = _attachment_name(reference, prefix, filename, taken)
            attachments.append({"filename": name, "content": content})
            budget -= size
            return name

        legs = []
        segments = _segments_for_request(req)
        for i, seg in enumerate(segments):
            ticket = latest.get(seg["seq"])
            # Labelled as in the agent's email ("Journey", "1 of 2"); attachments "Ticket" / "Leg 1".
            prefix = "Ticket" if len(segments) == 1 else f"Leg {i + 1}"
            legs.append(
                {
                    "label": _leg_position(i, len(segments)),
                    "mode": seg["mode"] or req.travel_mode,
                    "from_city": seg["from_city"],
                    "to_city": seg["to_city"],
                    "travel_date": seg["travel_date"],
                    "pnr": getattr(ticket, "pnr_or_booking_ref", None),
                    "travel_class": getattr(ticket, "ticket_travel_class", None),
                    "amount": getattr(ticket, "ticket_amount", None),
                    "notes": (getattr(ticket, "notes_for_employee", None) or "").strip() or None,
                    "filename": await attach(ticket.storage_path, ticket.original_filename, prefix) if ticket else None,
                }
            )
        documents = [
            {
                "description": (doc.description or "").strip() or doc.original_filename,
                "filename": await attach(doc.storage_path, doc.original_filename, "Booking"),
            }
            for doc in sorted(req.supporting_documents or [], key=lambda d: (d.uploaded_at or datetime.min, d.id))
        ]
        # Who booked the legs: the travel agent, the Travel Desk, and/or the employee (their own legs).
        bookers = []
        for seg in segments:
            ticket = latest.get(seg["seq"])
            if seg.get("booked_by") == "SELF":
                who = "the employee"
            elif getattr(ticket, "external_booking_source", None) == "agent":
                who = "the travel agent"
            else:
                who = "the Travel Desk"
            if who not in bookers:
                bookers.append(who)
        order = ["the travel agent", "the Travel Desk", "the employee"]
        bookers.sort(key=order.index)
        booked_by = " and ".join(bookers) if len(bookers) < 3 else f"{bookers[0]}, {bookers[1]} and {bookers[2]}"
        subject, text, html = build_booked_email(
            reference=reference,
            traveller=traveller,
            trip_type=req.trip_type,
            legs=legs,
            documents=documents,
            booked_by=booked_by,
            left_out=left_out,
        )
        return await _send_to_admins(db, subject, text, html, attachments)
    except Exception as e:  # noqa: BLE001 — never undo or block the booking itself
        logger.exception("Failed to email admins that TR-%s is booked: %s", request_id, e)
        return 0


# ---------------------------------------------------------------- an approved trip change


def _line_rows(lines: list[str]) -> str:
    return "".join(
        f'<tr><td style="padding:10px 16px;{"" if i == 0 else f"border-top:1px solid {LINE};"}'
        f'font-size:13px;line-height:19px;color:{INK};">{escape(line)}</td></tr>'
        for i, line in enumerate(lines)
    )


def _agent_lines(parts: dict) -> list[str]:
    """One agent's part of a change, as lines: 'Cancel Delhi → Goa · 20/01/2027 (PNR ABC123)'."""
    out = []
    for item in parts.get("cancel", []):
        old = item["old"]
        pnr = (old.get("ticket") or {}).get("pnr")
        out.append(f"Cancel {old.get('label')}" + (f" (PNR {pnr})" if pnr else ""))
    for item in parts.get("reschedule", []):
        old, new = item["old"], item["new"]
        pnr = (old.get("ticket") or {}).get("pnr")
        out.append(f"Reschedule {old.get('label')}" + (f" (PNR {pnr})" if pnr else "") + f" to {new.get('label')}")
    out += [f"Book {item['new'].get('label')}" for item in parts.get("book", [])]
    out += [f"No longer needed: {item['old'].get('label')}" for item in parts.get("gone", [])]
    return out


def build_change_approved_email(
    *,
    reference: str,
    change_reference: str,
    traveller: str,
    reason: str,
    changes: list[str],
    agents: list[dict],
    desk: list[str],
    traveller_lines: list[str],
) -> tuple[str, str, str]:
    """(subject, text, html) for the admins: a trip change was approved, what it changed and who
    does what. `agents`: [{mode, parts}] as emailed (travel_change_apply.send_change_to_agents)."""
    subject = f"Trip changed: {traveller} — {change_reference}"
    whose = []
    for agent in agents:
        title = f"{AGENT_TITLES.get(agent['mode'], 'Travel agent')} (emailed a new link)"
        whose.append((title, _agent_lines(agent["parts"])))
    if desk:
        whose.append(("Travel Desk", desk))
    if traveller_lines:
        whose.append((f"{traveller} (booked these themselves)", traveller_lines))

    text_lines = [
        f"{reference} was changed: {change_reference} was approved.",
        "",
        f"Traveller: {traveller}",
        f"Reason: {reason}",
        "",
        "What changed:",
        *[f"- {line}" for line in changes],
    ]
    for title, lines in whose:
        text_lines += ["", f"{title}:", *[f"- {line}" for line in lines]]
    text = "\n".join(text_lines)

    body = _facts_block(
        [("Traveller", escape(traveller)), ("Trip", escape(reference)), ("Change", escape(change_reference))]
    )
    body += _notes_block("Why it changed", reason)
    body += _section("What changed", _line_rows(changes))
    for title, lines in whose:
        body += _section(title, _line_rows(lines))
    html = _shell(
        subject=subject,
        preheader=f"{change_reference} · {traveller}",
        badge=f"Trip changed · {reference}",
        heading=f"{traveller}'s trip was changed",
        intro="A change to a trip the company books was approved and made to the trip. Each agent was emailed "
        "their part; the cancellation and rescheduling charges are recorded on the trip as they're entered.",
        body=body,
        footer="Sent to admins for every trip the company books.",
    )
    return subject, text, html


async def email_admins_change_approved(
    change, req, *, agents: list[dict], desk: list[str], traveller_lines: list[str], db: AsyncSession
) -> int:
    """Emails every admin that `change` was approved and who does what. Never raises."""
    try:
        from app.services.travel_change_service import diff_lines

        owner = await db.get(User, req.employee_user_id)
        traveller = (owner.full_name or owner.email) if owner else "An employee"
        subject, text, html = build_change_approved_email(
            reference=travel_ref(req),
            change_reference=change.reference,
            traveller=traveller,
            reason=change.reason or "",
            changes=diff_lines(change.diff or []),
            agents=agents,
            desk=desk,
            traveller_lines=traveller_lines,
        )
        return await _send_to_admins(db, subject, text, html)
    except Exception as e:  # noqa: BLE001 — never in the way of the change
        logger.exception("Failed to email admins about %s: %s", getattr(change, "reference", "a change"), e)
        return 0


# ---------------------------------------------------------------- a ticket cancelled / rescheduled after a change

TICKET_OUTCOME_TITLES = {
    "CANCELLED": "Ticket cancelled",
    "RESCHEDULED": "Ticket rescheduled",
    "REBOOKED": "Ticket cancelled and booked again",
}


def _ticket_line(ticket: dict | None, provider_word: str = "With") -> list[tuple[str, str]]:
    """(label, value) rows for one ticket: PNR, who it's with, fare. Rows without a value left out."""
    ticket = ticket or {}
    rows = []
    if ticket.get("pnr"):
        rows.append(("PNR", str(ticket["pnr"])))
    if ticket.get("provider"):
        rows.append((provider_word, str(ticket["provider"])))
    if ticket.get("amount") not in (None, ""):
        rows.append(("Fare", _money(ticket["amount"])))
    return rows


def build_ticket_change_email(
    *,
    reference: str,
    traveller: str,
    change_reference: str | None,
    outcome: str,
    old_label: str,
    old_ticket: dict | None,
    new_label: str | None,
    new_ticket: dict | None,
    charges,
    by_whom: str,
    note: str | None,
    trip_charges,
    attached: list[str],
    left_out: list[str],
) -> tuple[str, str, str]:
    """(subject, text, html) for the admins: one old ticket of an approved trip change was cancelled,
    or rescheduled onto the leg's new route or date, with its charges and the new ticket."""
    title = TICKET_OUTCOME_TITLES.get(outcome, "Ticket changed")
    charges_text = _money(charges or 0)
    subject = f"{title}: {traveller} — {reference} · charges {charges_text}"

    facts = [("Traveller", traveller), ("Trip", reference)]
    if change_reference:
        facts.append(("Change", change_reference))
    facts += [("Done by", by_whom), ("Charges", charges_text)]
    if trip_charges is not None and Decimal(str(trip_charges)) != Decimal(str(charges or 0)):
        facts.append(("Trip's charges so far", _money(trip_charges)))

    old_rows = [("Leg", old_label)] + _ticket_line(old_ticket)
    new_rows = []
    if new_ticket is not None:
        new_rows = ([("Leg", new_label)] if new_label else []) + _ticket_line(new_ticket)

    if outcome == "CANCELLED":
        what = f"{by_whom} cancelled the ticket for {old_label}."
    elif outcome == "RESCHEDULED":
        what = f"{by_whom} rescheduled the ticket for {old_label} to {new_label or 'the new date'}."
    else:
        what = f"{by_whom} cancelled the ticket for {old_label} and booked {new_label or 'the new date'} again."

    text_lines = [
        f"{reference}: {what}",
        f"Charges: {charges_text}",
        "",
        *[f"{label}: {value}" for label, value in facts if label not in ("Charges",)],
        "",
        "Old ticket:",
        *[f"- {label}: {value}" for label, value in old_rows],
    ]
    if new_rows:
        text_lines += ["", "New ticket:", *[f"- {label}: {value}" for label, value in new_rows]]
    if note:
        text_lines += ["", f"Note: {note}"]
    if attached:
        text_lines += ["", "Attached: " + ", ".join(attached)]
    if left_out:
        text_lines += ["Not attached: " + ", ".join(left_out)]
    text = "\n".join(text_lines)

    def rows_html(rows: list[tuple[str, str]]) -> str:
        return "".join(_fact(label, escape(value), i > 0) for i, (label, value) in enumerate(rows))

    def box(rows: list[tuple[str, str]]) -> str:
        return f'<tr><td style="padding:2px 16px;"><table role="presentation" width="100%" cellpadding="0" ' \
               f'cellspacing="0" border="0">{rows_html(rows)}</table></td></tr>'

    body = _facts_block([(label, escape(value)) for label, value in facts])
    body += _section("Old ticket" + (" (cancelled)" if outcome != "RESCHEDULED" else ""), box(old_rows))
    if new_rows:
        body += _section("New ticket", box(new_rows))
    if note:
        body += _notes_block("Note", note)
    files = [f"Attached: {name}" for name in attached] + [f"Not attached: {name}" for name in left_out]
    if files:
        body += _section("Files", _line_rows(files))
    html = _shell(
        subject=subject,
        preheader=f"{what} Charges {charges_text}.",
        badge=f"{title} · {reference}",
        heading=title,
        intro=escape(what) + f" Charges: <b>{escape(charges_text)}</b>.",
        body=body,
        footer="Sent to admins whenever a ticket is cancelled or rescheduled after a trip change.",
    )
    return subject, text, html


async def email_admins_ticket_change(task_id: int, db: AsyncSession) -> int:
    """Emails every admin that a ticket task (travel_ticket_task_service) was done: the old ticket
    cancelled or rescheduled, its charges, the new ticket, and who did it, with the charges' receipt
    and the new ticket attached. Every booker (agent, Travel Desk or the traveller). Never raises."""
    from sqlalchemy import func

    from app.models.travel_booking import TravelTrip
    from app.models.travel_change import TravelTicketTask
    from app.models.travel_request import TravelRequest, TravelRequestTicket

    try:
        task = await db.get(TravelTicketTask, task_id)
        if task is None or task.status != "DONE":
            return 0
        if not await admin_email_addresses(db):
            return 0
        req = await db.get(TravelRequest, task.travel_request_id)
        if req is None:
            return 0
        reference = travel_ref(req)
        owner = await db.get(User, req.employee_user_id)
        traveller = (owner.full_name or owner.email) if owner else "An employee"
        mode_word = {"FLIGHT": "flight", "TRAIN": "train", "BUS": "bus"}.get((task.mode or "").upper(), "travel")
        if task.booker == "SELF":
            by_whom = f"{traveller} (booked it themselves)"
        elif task.done_by_agent_email:
            by_whom = f"The {mode_word} agent ({task.done_by_agent_email})"
        else:
            desk_user = await db.get(User, task.done_by_user_id) if task.done_by_user_id else None
            who = (desk_user.full_name or desk_user.email) if desk_user else None
            by_whom = f"The Travel Desk ({who})" if who else "The Travel Desk"

        old = task.old_leg or {}
        new_ticket = None
        ticket_row = None
        if task.outcome != "CANCELLED":
            trip = await db.get(TravelTrip, task.travel_trip_id) if task.travel_trip_id else None
            ticket_row = (
                await db.execute(
                    select(TravelRequestTicket)
                    .where(
                        TravelRequestTicket.travel_request_id == req.id,
                        TravelRequestTicket.leg_sequence == task.leg_sequence,
                    )
                    .order_by(TravelRequestTicket.uploaded_at.desc(), TravelRequestTicket.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            new_ticket = {
                "pnr": getattr(ticket_row, "pnr_or_booking_ref", None) or getattr(trip, "reference_id", None),
                "provider": getattr(trip, "provider", None),
                "amount": getattr(ticket_row, "ticket_amount", None) or getattr(trip, "amount", None),
            }
        trip_charges = (
            await db.execute(
                select(func.coalesce(func.sum(TravelTicketTask.charges), 0)).where(
                    TravelTicketTask.travel_request_id == req.id, TravelTicketTask.status == "DONE"
                )
            )
        ).scalar_one()

        attachments: list[dict] = []
        attached: list[str] = []
        left_out: list[str] = []
        taken: set[str] = set()
        budget = MAX_ATTACHMENT_BYTES
        files = []
        if task.receipt_path:
            files.append((task.receipt_path, task.receipt_filename or "receipt", "Charges receipt"))
        if ticket_row is not None and ticket_row.storage_path:
            files.append((ticket_row.storage_path, ticket_row.original_filename or "ticket", "New ticket"))
        for path, filename, prefix in files:
            content = await file_storage.read(path)
            if content is None:
                left_out.append(f"{filename} (missing on the server)")
                continue
            if len(content) > budget:
                left_out.append(f"{filename} (too large to attach)")
                continue
            name = _attachment_name(reference, prefix, filename, taken)
            attachments.append({"filename": name, "content": content})
            attached.append(name)
            budget -= len(content)

        subject, text, html = build_ticket_change_email(
            reference=reference,
            traveller=traveller,
            change_reference=old.get("change_reference"),
            outcome=task.outcome or "",
            old_label=old.get("label") or "the leg",
            old_ticket=old.get("ticket"),
            new_label=(task.new_leg or {}).get("label"),
            new_ticket=new_ticket,
            charges=task.charges,
            by_whom=by_whom,
            note=task.note,
            trip_charges=trip_charges,
            attached=attached,
            left_out=left_out,
        )
        return await _send_to_admins(db, subject, text, html, attachments or None)
    except Exception as e:  # noqa: BLE001 — the ticket change is saved either way
        logger.exception("Failed to email admins about ticket task %s: %s", task_id, e)
        return 0
