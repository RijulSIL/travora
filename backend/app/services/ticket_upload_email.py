"""Who is emailed about a ticket uploaded for a trip the company books (the user, 08/12/2026: the
employee it's booked for, with the ticket, and the HRBP and the agent that it's booked and
uploaded — "rest NOBODY"):

- the traveller: every ticket as it's uploaded (by the travel agent or the Travel Desk), with the
  ticket attached;
- when the travel agent uploaded it, also every active HRBP and the agent themselves: that it's
  booked and uploaded (nothing attached).

Nobody else is emailed about a ticket: not whoever sent the trip to the agent, nor any approver
(the CEO, the reporting manager). The admins' one "trip booked" email (admin_travel_email) and the
project stakeholders' site-visit email are separate. Never raises: a failed email never undoes or
blocks the upload. Same look as the admins' emails (admin_travel_email._shell).

One ticket can cover several legs (shared_ticket): then it's one email per person, with the ticket
attached once and every leg it covers listed (`legs`)."""

from __future__ import annotations

import asyncio
import logging
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.references import trip_ref
from app.models.auth import Role, User
from app.services.admin_travel_email import _attachment_name, _facts_block, _money, _notes_block, _shell
from app.services.agent_booking_email import BRAND, MODE_LABELS, _day

logger = logging.getLogger(__name__)

MODE_WORDS = {"FLIGHT": "flight", "TRAIN": "train", "BUS": "bus"}


def leg_name(index: int, count: int) -> str:
    """'Leg 2 of 3' ('Journey' for a single one)."""
    return f"Leg {index + 1} of {count}" if count > 1 else "Journey"


def _journey(leg: dict) -> str:
    """'flight from Delhi to Goa on Tue, 22/12/2026'."""
    mode = MODE_WORDS.get(str(leg.get("mode") or "").upper(), "journey")
    return f"{mode} from {leg.get('from_city') or '—'} to {leg.get('to_city') or '—'} on {_day(leg.get('travel_date'))}"


def _route(leg: dict) -> str:
    return f"{leg.get('from_city') or '—'} → {leg.get('to_city') or '—'}"


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _journeys(legs: list[dict]) -> str:
    """'flight from Delhi to Goa on …' — or, for one ticket covering several legs, each of them."""
    return _and([_journey(leg) for leg in legs])


def _routes(legs: list[dict]) -> str:
    """'Delhi → Goa', or 'Delhi → Goa · Goa → Delhi' for one ticket covering several legs."""
    return " · ".join(_route(leg) for leg in legs)


def _legs_of(leg: dict | None, legs: list[dict] | None) -> list[dict]:
    return list(legs) if legs else [leg]


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


_BUTTON_STYLE = (
    "display:inline-block;padding:11px 22px;font-size:14px;line-height:18px;font-weight:700;"
    "color:#ffffff;text-decoration:none;border-radius:8px;"
)


def _button(url: str, label: str) -> str:
    return f"""
    <tr><td style="padding:18px 32px 0 32px;">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td bgcolor="{BRAND}" style="border-radius:8px;">
          <a href="{escape(url, quote=True)}" style="{_BUTTON_STYLE}">{escape(label)} &rarr;</a>
        </td>
      </tr></table>
    </td></tr>"""


_SPACER = '<tr><td style="height:22px;line-height:22px;font-size:0;">&nbsp;</td></tr>'


def _leg_facts(leg: dict | list[dict], pnr: str | None, provider: str | None) -> list[tuple[str, str]]:
    legs = leg if isinstance(leg, list) else [leg]
    if len(legs) == 1:
        one = legs[0]
        mode = MODE_LABELS.get(str(one.get("mode") or "").upper(), "")
        rows = [
            ("Leg", escape(f"{one['name']}{' · ' + mode if mode else ''}")),
            ("Route", escape(_route(one))),
            ("Date", escape(_day(one.get("travel_date")))),
        ]
    else:
        # One ticket for several legs: a line for each.
        rows = [
            (one["name"], escape(f"{_route(one)} · {_day(one.get('travel_date'))}"))
            for one in legs
        ]
    if pnr:
        rows.append(("PNR / booking ref", escape(pnr)))
    if provider:
        rows.append(("Booked with", escape(provider)))
    return rows


def _text_facts(rows: list[tuple[str, str]]) -> list[str]:
    from html import unescape

    return [f"{label}: {unescape(value)}" for label, value in rows]


def build_traveller_ticket_email(
    *,
    reference: str,
    leg: dict | None = None,
    legs: list[dict] | None = None,
    pnr: str | None,
    provider: str | None,
    notes: str | None,
    legs_left: int,
    replaced: bool,
    attached: str | None,
) -> tuple[str, str, str]:
    """(subject, plain text, html) to the traveller, with their ticket attached (`attached`: its
    file name, None when it couldn't be). `leg`: {name, mode, from_city, to_city, travel_date}; `legs`:
    every leg the one ticket covers, when it covers several."""
    legs = _legs_of(leg, legs)
    route, day = _routes(legs), _day(legs[0].get("travel_date"))
    several = len(legs) > 1
    if replaced:
        subject = f"Your updated ticket: {route}, {day} — {reference}"
        heading = "Your ticket has been updated"
        lead = (
            f"Your {_journeys(legs)} have a new ticket. Use it instead of the earlier one."
            if several
            else f"Your {_journey(legs[0])} has a new ticket. Use it instead of the earlier one."
        )
    else:
        subject = f"Your ticket: {route}, {day} — {reference}"
        heading = "Your ticket is booked"
        lead = (
            f"Your {_journeys(legs)} are booked, on one ticket." if several else f"Your {_journey(legs[0])} is booked."
        )
    lead += " The ticket is attached." if attached else " You'll find the ticket in Travora, under Travel Requests."
    if not replaced:
        if legs_left:
            lead += (
                f" {legs_left} more {_plural(legs_left, 'leg', 'legs')} of your trip "
                f"{_plural(legs_left, 'is', 'are')} still being booked; you'll get each ticket by email."
            )
        else:
            lead += " Every leg of your trip is now booked."

    facts = [("Trip", escape(reference)), *_leg_facts(legs, pnr, provider)]
    url = f"{settings.app_url}/travel-requests"
    text = [lead, "", *_text_facts(facts)]
    if notes:
        text += ["", f"Notes for you: {notes}"]
    if attached:
        text += ["", f"Attached: {attached}"]
    text += ["", f"Open in Travora: {url}"]

    notes_html = _notes_block("Notes for you", notes) if notes else ""
    body = _facts_block(facts) + notes_html + _button(url, "Open in Travora")
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {route} · {day}",
        badge=f"Ticket · {reference}",
        heading=heading,
        intro=escape(lead),
        body=body + _SPACER,
        footer="Sent to you for each ticket booked for your trip.",
    )
    return subject, "\n".join(text), html


def build_hrbp_ticket_email(
    *,
    reference: str,
    request_id: int,
    traveller: str,
    leg: dict | None = None,
    legs: list[dict] | None = None,
    pnr: str | None,
    provider: str | None,
    amount,
    booked_by: str,
    legs_left: int,
    replaced: bool,
) -> tuple[str, str, str]:
    """(subject, plain text, html) to the HRBPs: the travel agent booked and uploaded a ticket.
    `booked_by`: "flight agent" / "train agent" / "travel agent". `legs`: every leg the one ticket
    covers, when it covers several; `amount` is then its whole fare."""
    legs = _legs_of(leg, legs)
    route = _routes(legs)
    one_ticket = " (one ticket)" if len(legs) > 1 else ""
    if replaced:
        subject = f"Ticket updated: {traveller}, {route} — {reference}"
        heading = f"{traveller}'s ticket has been updated"
        lead = (
            f"The {booked_by} uploaded a new ticket for {traveller}'s {_journeys(legs)}{one_ticket}, in place "
            f"of the earlier one. {traveller} has been emailed it."
        )
    else:
        subject = f"Ticket booked and uploaded: {traveller}, {route} — {reference}"
        heading = f"{traveller}'s ticket is booked and uploaded"
        lead = (
            f"The {booked_by} booked {traveller}'s {_journeys(legs)} and uploaded the ticket{one_ticket}. "
            f"{traveller} has been emailed it."
        )
        lead += (
            f" {legs_left} {_plural(legs_left, 'leg', 'legs')} of {reference} still to be booked."
            if legs_left
            else f" Every leg of {reference} is now booked."
        )

    facts = [("Traveller", escape(traveller)), ("Trip", escape(reference)), *_leg_facts(legs, pnr, provider)]
    if amount is not None:
        facts.append(("Fare", escape(_money(amount))))
    facts.append(("Booked by", escape(f"The {booked_by}")))
    url = f"{settings.app_url}/travel-desk?view=all&open={request_id}"
    text = [lead, "", *_text_facts(facts), "", f"Open the Travel Desk: {url}"]
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route} · booked and uploaded",
        badge=f"Booked · {reference}",
        heading=heading,
        intro=escape(lead),
        body=_facts_block(facts) + _button(url, "Open the Travel Desk") + _SPACER,
        footer="Sent to HRBPs for every ticket the travel agent uploads.",
    )
    return subject, "\n".join(text), html


def build_agent_ticket_email(
    *,
    reference: str,
    traveller: str,
    leg: dict | None = None,
    legs: list[dict] | None = None,
    pnr: str | None,
    legs_left: int,
    replaced: bool,
) -> tuple[str, str, str]:
    """(subject, plain text, html) to the travel agent who uploaded the ticket: it's booked and
    uploaded. `legs_left`: the legs on their link still without a ticket. `legs`: every leg the one
    ticket covers, when it covers several."""
    legs = _legs_of(leg, legs)
    route = _routes(legs)
    if replaced:
        subject = f"Ticket updated: {traveller}, {route} — {reference}"
        heading, badge, state = "Ticket updated", "Updated", "ticket updated"
        lead = (
            f"The new ticket you uploaded for {traveller}'s {_journeys(legs)} is saved in place of the "
            f"earlier one. {traveller} and the Travel Desk have it."
        )
    else:
        subject = f"Booked and uploaded: {traveller}, {route} — {reference}"
        heading, badge, state = "Ticket booked and uploaded", "Booked", "booked and uploaded"
        lead = (
            f"The ticket for {traveller}'s {_journeys(legs)} is booked and uploaded. "
            f"{traveller} and the Travel Desk have it."
        )
        lead += (
            f" {legs_left} more {_plural(legs_left, 'leg', 'legs')} on your link still to book."
            if legs_left
            else " That's every leg on your link booked."
        )
    facts = [("Traveller", escape(traveller)), ("Trip", escape(reference)), *_leg_facts(legs, pnr, None)]
    text = [lead, "", *_text_facts(facts)]
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route} · {state}",
        badge=f"{badge} · {reference}",
        heading=heading,
        intro=escape(lead),
        body=_facts_block(facts) + _SPACER,
        footer="Sent to the travel agent for every ticket they upload.",
    )
    return subject, "\n".join(text), html


async def hrbp_email_addresses(db: AsyncSession) -> list[str]:
    """Every active HRBP's email address."""
    rows = (
        (
            await db.execute(
                select(User.email).where(User.role == Role.HRBP_HR, User.is_active.is_(True)).order_by(User.id)
            )
        )
        .scalars()
        .all()
    )
    return list(dict.fromkeys(e.strip() for e in rows if e and e.strip()))


async def _send(to: str, subject: str, text: str, html: str, attachments=None) -> bool:
    """Sent in the background: the upload doesn't wait for the mail server."""
    from app.services.notification_service import send_email_in_background

    try:
        send_email_in_background(to, f"[Travora] {subject}", text, html, attachments)
        return True
    except Exception as e:  # noqa: BLE001 — one failed email never stops the others
        logger.exception("Failed to email %s about a ticket: %s", to, e)
        return False


async def _send_hrbps(addresses: list[str], subject: str, text: str, html: str) -> int:
    from app.services.notification_service import send_group_email_in_background

    try:
        return send_group_email_in_background(addresses, f"[Travora] {subject}", text, html)
    except Exception as e:  # noqa: BLE001 — a failed email never stops the others
        logger.exception("Failed to email the HRBPs about a ticket: %s", e)
        return 0


async def email_ticket_uploaded(
    *,
    request_id: int,
    request_reference: str | None = None,
    traveller_name: str,
    traveller_email: str | None,
    leg: dict,
    more_legs: list[dict] | None = None,
    pnr: str | None,
    provider: str | None,
    amount,
    notes: str | None,
    file_name: str | None,
    content: bytes | None,
    legs_left: int,
    replaced: bool,
    agent_mode: str | None = None,
    agent_email: str | None = None,
    agent_legs_left: int = 0,
    db: AsyncSession,
) -> dict:
    """Sends a ticket's emails (see the module docstring); `agent_mode` set when the travel agent
    uploaded it (FLIGHT / TRAIN / ALL). `more_legs`: the other legs the same ticket covers (one email
    each all the same, the ticket attached once; `amount` its whole fare). Returns
    {"traveller": bool, "hrbps": n, "agent": bool}. Never raises."""
    from app.services.travel_request_service import AGENT_NAMES

    reference = trip_ref(request_id, request_reference)
    out = {"traveller": False, "hrbps": 0, "agent": False}
    legs = [leg, *(more_legs or [])]
    try:
        sends = []
        if traveller_email:
            attachments = None
            attached = None
            if content:
                prefix = "Ticket" if leg["name"] == "Journey" or len(legs) > 1 else leg["name"].split(" of ")[0]
                attached = _attachment_name(reference, prefix, file_name or "ticket", set())
                attachments = [{"filename": attached, "content": content}]
            subject, text, html = build_traveller_ticket_email(
                reference=reference,
                legs=legs,
                pnr=pnr,
                provider=provider,
                notes=notes,
                legs_left=legs_left,
                replaced=replaced,
                attached=attached,
            )
            sends.append(("traveller", _send(traveller_email, subject, text, html, attachments)))
        if agent_mode:
            booked_by = AGENT_NAMES.get(agent_mode, "travel agent")
            subject, text, html = build_hrbp_ticket_email(
                reference=reference,
                request_id=request_id,
                traveller=traveller_name,
                legs=legs,
                pnr=pnr,
                provider=provider,
                amount=amount,
                booked_by=booked_by,
                legs_left=legs_left,
                replaced=replaced,
            )
            # One email, every HRBP in To.
            sends.append(("hrbps", _send_hrbps(await hrbp_email_addresses(db), subject, text, html)))
            if agent_email:
                subject, text, html = build_agent_ticket_email(
                    reference=reference,
                    traveller=traveller_name,
                    legs=legs,
                    pnr=pnr,
                    legs_left=agent_legs_left,
                    replaced=replaced,
                )
                sends.append(("agent", _send(agent_email, subject, text, html)))
        results = await asyncio.gather(*(send for _, send in sends))
        for (who, _), ok in zip(sends, results, strict=True):
            if who == "hrbps":
                out["hrbps"] += int(ok)
            else:
                out[who] = ok
    except Exception as e:  # noqa: BLE001 — never undo or block the upload
        logger.exception("Failed to email about the ticket on %s: %s", reference, e)
    return out
