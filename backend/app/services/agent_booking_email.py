"""The email the company's travel agent gets when the Travel Desk sends them a trip to book: the
trip at a glance, each leg with what the traveller asked for, and one button to the booking link.
Email-client safe: tables and inline styles only (no flex/grid, no external CSS or images)."""

from __future__ import annotations

from datetime import date
from html import escape

from app.core.timezone import format_weekday_date

BRAND = "#116149"
BRAND_DARK = "#0b4434"
INK = "#1f2a37"
MUTED = "#64748b"
LINE = "#e5e9ee"
SOFT = "#f6f8f7"

TIME_WINDOW_LABELS = {
    "NIGHT": "12 AM–6 AM",
    "MORNING": "6 AM–12 PM",
    "AFTERNOON": "12 PM–6 PM",
    "EVENING": "6 PM–12 AM",
}
BUS_TYPE_LABELS = {
    "AC_SLEEPER": "AC sleeper",
    "AC_SEATER": "AC seater",
    "NON_AC_SLEEPER": "Non-AC sleeper",
    "NON_AC_SEATER": "Non-AC seater",
    "VOLVO": "Volvo",
}
TRIP_TYPE_LABELS = {"ONE_WAY": "One way", "ROUND_TRIP": "Round trip", "MULTI_CITY": "Multi-city"}
MODE_LABELS = {"TRAIN": "Train", "FLIGHT": "Flight", "BUS": "Bus"}
# A traveller's ranked flights for a leg (travel_request_service.MAX_FLIGHT_CHOICES).
CHOICE_LABELS = ("1st", "2nd", "3rd")


def _day(d: date | str | None) -> str:
    # A trip change's legs keep their dates as text ("2027-01-22").
    if isinstance(d, str):
        try:
            d = date.fromisoformat(d[:10])
        except ValueError:
            d = None
    return format_weekday_date(d, "Date to be confirmed")


def _windows(codes) -> str:
    return ", ".join(TIME_WINDOW_LABELS[c] for c in TIME_WINDOW_LABELS if c in set(codes or []))


def pick_lines(pick: dict | None) -> list[str]:
    """What the traveller asked for on one leg, as short plain sentences (already safe text)."""
    if not pick:
        return []
    lines: list[str] = []
    choice = pick.get("choice")
    # Up to three flights, best first (`options`); an older request has just the one `option`.
    options = [o for o in (pick.get("options") or []) if o] or ([pick["option"]] if pick.get("option") else [])
    if choice == "bus":
        kinds = ", ".join(BUS_TYPE_LABELS.get(b, b) for b in pick.get("bus_types") or []) or "Any bus"
        lines.append(f"Bus: {kinds}")
    elif choice == "times":
        lines.append("Train: any train in a class the traveller is entitled to")
    if choice in ("bus", "times"):
        # Since 08/12/2026: the earliest they can leave and the latest they must arrive, with dates.
        from app.services.travel_request_service import journey_time_text

        leave, reach = journey_time_text(pick.get("leave_after")), journey_time_text(pick.get("reach_by"))
        if leave:
            lines.append(f"Leave after {leave}")
        if reach:
            lines.append(f"Reach by {reach}")
    elif choice == "own":
        if pick.get("note"):
            lines.append(f"“{pick['note']}”")
    elif options:
        for rank, option in enumerate(options):
            name = " ".join(x for x in (option.get("name") or option.get("operator"), option.get("number")) if x)
            times = " → ".join(t for t in (option.get("depart_time"), option.get("arrive_time")) if t)
            extra = " · ".join(x for x in (times, option.get("travel_class")) if x)
            label = "Picked" if len(options) == 1 else f"{CHOICE_LABELS[rank]} choice"
            lines.append(f"{label}: {name}" + (f" · {extra}" if extra else ""))
        if len(options) > 1:
            lines.append("Book the first one that's available")
    when = _windows(pick.get("time_windows"))
    if when:
        lines.append(f"Wants to leave {when}")
    return lines


def _leg_rows(legs: list[dict]) -> str:
    rows = []
    for i, leg in enumerate(legs):
        top = "" if i == 0 else f"border-top:1px solid {LINE};"
        prefs = "".join(
            f'<div style="font-size:13px;line-height:19px;color:{INK};margin-top:4px;">{escape(line)}</div>'
            for line in pick_lines(leg.get("pick"))
        )
        pref_block = (
            f'<div style="margin-top:10px;padding:10px 12px;background:{SOFT};border-radius:8px;">'
            f'<div style="font-size:10px;line-height:14px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{BRAND};">Traveller asked for</div>'
            f"{prefs}</div>"
            if prefs
            else ""
        )
        rows.append(
            f"""
            <tr><td style="padding:16px 20px;{top}">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
                <td style="vertical-align:top;">
                  <div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:{MUTED};">{escape(leg['label'])} · {escape(MODE_LABELS.get(leg['mode'], leg['mode'].title()))}</div>
                  <div style="font-size:17px;line-height:24px;font-weight:700;color:{INK};margin-top:2px;">{escape(leg['from_city'] or '—')} &rarr; {escape(leg['to_city'] or '—')}</div>
                  <div style="font-size:13px;line-height:19px;color:{MUTED};margin-top:1px;">{escape(_day(leg.get('travel_date')))}</div>
                </td>
              </tr></table>
              {pref_block}
            </td></tr>"""
        )
    return "".join(rows)


def _fact(label: str, value: str, top: bool) -> str:
    border = f"border-top:1px solid {LINE};" if top else ""
    return (
        f'<tr><td style="padding:10px 0;{border}width:120px;vertical-align:top;font-size:13px;line-height:19px;color:{MUTED};">{escape(label)}</td>'
        f'<td style="padding:10px 0;{border}vertical-align:top;font-size:13px;line-height:19px;color:{INK};font-weight:600;">{value}</td></tr>'
    )


def _eligibility_html(text: str) -> str:
    """'Impact level L6C; Eligible flight cabins: …; Eligible train classes: ….' as stacked lines."""
    parts = [p.strip().rstrip(".") for p in text.split(";") if p.strip()]
    parts = [p.replace("Eligible flight cabins:", "Flights:").replace("Eligible train classes:", "Trains:") for p in parts]
    return "<br>".join(escape(p) for p in parts)


def build_agent_booking_email(
    *,
    company_name: str,
    reference: str,
    traveller: str,
    trip_type: str,
    legs: list[dict],
    id_name: str | None = None,
    id_type: str | None = None,
    meal: str | None = None,
    has_passport: bool = False,
    eligibility: str,
    notes: str | None,
    link: str,
    mode: str | None = None,
) -> tuple[str, str, str]:
    """(subject, plain text, html). `legs`: [{label, mode, from_city, to_city, travel_date, pick}]
    — only this agent's legs. `mode`: FLIGHT for the flight agent, TRAIN for the train agent (None:
    any tickets). `meal`: "Veg" / "Non-veg". The passport number itself is only on the booking
    page, never in the email — `has_passport` just says it's there."""
    first = legs[0] if legs else {}
    route = f"{first.get('from_city') or '—'} → {first.get('to_city') or '—'}"
    kind = {"FLIGHT": "Flight tickets", "TRAIN": "Train tickets"}.get(mode or "", "Tickets")
    subject = f"{kind} needed: {traveller}, {route} — {reference}"
    trip = TRIP_TYPE_LABELS.get(trip_type, trip_type.replace("_", " ").title())
    preheader = f"{reference} · {traveller} · {route} · {_day(first.get('travel_date'))}"

    text_lines = [
        f"{company_name} needs {kind.lower()} booked.",
        "",
        f"Reference: {reference}",
        f"Traveller: {traveller}",
        *([f"Name as per ID: {id_name}" + (f" ({id_type})" if id_type else "")] if id_name else []),
        *([f"Meal preference: {meal}"] if meal else []),
        *(["Passport: on the booking page"] if has_passport else []),
        f"Trip: {trip}",
        f"Eligible for: {eligibility}",
        "",
    ]
    for leg in legs:
        text_lines.append(f"{leg['label']} ({MODE_LABELS.get(leg['mode'], leg['mode'])}): {leg['from_city']} -> {leg['to_city']}, {_day(leg.get('travel_date'))}")
        text_lines += [f"  {line}" for line in pick_lines(leg.get("pick"))]
    if notes:
        text_lines += ["", f"Traveller's notes: {notes}"]
    text_lines += [
        "",
        "Send the company ticket options for each leg through the link below. Once they choose one, "
        "book it and upload the ticket there.",
        f"Booking page (no login needed): {link}",
        "",
        "This link is for this trip only. If the Travel Desk sends a new one, this link stops working.",
    ]
    text = "\n".join(text_lines)

    notes_block = (
        f"""
        <tr><td style="padding:0 32px 24px 32px;">
          <div style="padding:14px 16px;border-left:3px solid {BRAND};background:{SOFT};border-radius:0 8px 8px 0;">
            <div style="font-size:10px;line-height:14px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{BRAND};">Notes from the traveller</div>
            <div style="font-size:14px;line-height:21px;color:{INK};margin-top:4px;">{escape(notes)}</div>
          </div>
        </td></tr>"""
        if notes
        else ""
    )

    html = f"""<!DOCTYPE html>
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
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="font-size:20px;line-height:26px;font-weight:800;color:#ffffff;letter-spacing:-0.3px;">Travora</td>
        <td align="right" style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#bfe3d6;">{escape(company_name)}</td>
      </tr></table>
    </td></tr>

    <tr><td style="padding:30px 32px 6px 32px;">
      <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:#e7f3ee;color:{BRAND};font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">Booking request · {escape(reference)}</div>
      <h1 style="margin:14px 0 0 0;font-size:24px;line-height:31px;font-weight:800;color:{INK};letter-spacing:-0.4px;">{escape(kind)} needed for {escape(traveller)}</h1>
      <p style="margin:8px 0 0 0;font-size:15px;line-height:23px;color:{MUTED};">Please send ticket options for the trip below through the secure link. Once the company chooses one, book it and upload the ticket there. No login or password is needed.{" Issue the tickets in the name as per ID; a copy of the ID is on the booking page." if id_name else ""}</p>
    </td></tr>

    <tr><td style="padding:20px 32px 8px 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
        {_fact("Traveller", escape(traveller), False)}
        {_fact("Name as per ID", escape(id_name + (f" ({id_type})" if id_type else "")), True) if id_name else ""}
        {_fact("Meal preference", escape(meal), True) if meal else ""}
        {_fact("Passport", "Number and expiry are on the booking page", True) if has_passport else ""}
        {_fact("Trip", escape(trip), True)}
        {_fact("Eligible for", _eligibility_html(eligibility), True)}
      </table>
    </td></tr>

    <tr><td style="padding:16px 32px 8px 32px;">
      <div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{MUTED};margin-bottom:8px;">Itinerary</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid {LINE};border-radius:10px;">
        {_leg_rows(legs)}
      </table>
    </td></tr>

    <tr><td style="height:16px;line-height:16px;font-size:0;">&nbsp;</td></tr>
    {notes_block}

    <tr><td align="center" style="padding:4px 32px 10px 32px;">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td bgcolor="{BRAND}" style="border-radius:10px;">
          <a href="{escape(link, quote=True)}" style="display:inline-block;padding:15px 34px;font-size:16px;line-height:20px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:10px;">Book &amp; upload tickets &rarr;</a>
        </td>
      </tr></table>
      <p style="margin:14px 0 0 0;font-size:12px;line-height:18px;color:{MUTED};">Button not working? Copy this link into your browser:<br>
        <a href="{escape(link, quote=True)}" style="color:{BRAND};word-break:break-all;">{escape(link)}</a></p>
    </td></tr>

    <tr><td style="padding:18px 32px 30px 32px;">
      <div style="padding:12px 14px;background:#fff8eb;border:1px solid #f5dfb3;border-radius:8px;font-size:12px;line-height:18px;color:#7a5512;">
        <b>This link is for this trip only.</b> If the Travel Desk sends you a new link for it, this one stops working.
      </div>
    </td></tr>

    <tr><td style="padding:18px 32px;background:{SOFT};border-top:1px solid {LINE};font-size:12px;line-height:18px;color:{MUTED};text-align:center;">
      Sent by the {escape(company_name)} Travel Desk through Travora.<br>This is an automated email; replies to it aren't monitored.
    </td></tr>

  </table>
</td></tr>
</table>
</body>
</html>"""
    return subject, text, html


# ---------------------------------------------------------------- an approved change to a trip


def _money(value) -> str:
    try:
        return f"₹{float(value):,.2f}"
    except (TypeError, ValueError):
        return ""


def _ticket_bits(ticket: dict | None) -> str:
    """'PNR ABC123 · IndiGo · ₹4,200.00' for an old ticket (already safe text)."""
    if not ticket:
        return ""
    bits = [
        f"PNR {ticket['pnr']}" if ticket.get("pnr") else None,
        ticket.get("provider"),
        _money(ticket.get("amount")) if ticket.get("amount") is not None else None,
    ]
    return " · ".join(b for b in bits if b)


def _change_rows(items: list[dict], kind: str) -> str:
    """One section's legs. `kind`: cancel / reschedule / book / gone."""
    rows = []
    for i, item in enumerate(items):
        top = "" if i == 0 else f"border-top:1px solid {LINE};"
        old, new = item.get("old") or {}, item.get("new") or {}
        leg = new if kind == "book" else old
        mode = MODE_LABELS.get(leg.get("mode"), str(leg.get("mode") or "").title())
        route = f"{escape(leg.get('from_city') or '—')} &rarr; {escape(leg.get('to_city') or '—')}"
        lines = []
        ticket = _ticket_bits(old.get("ticket")) if kind != "book" else ""
        if ticket:
            lines.append(f"Current ticket: {escape(ticket)}")
        if kind == "reschedule":
            moved = (old.get("from_city"), old.get("to_city"), str(old.get("travel_date"))) != (
                new.get("from_city"), new.get("to_city"), str(new.get("travel_date"))
            )
            change_to = (
                f"Change to: {escape(new.get('from_city') or '—')} → {escape(new.get('to_city') or '—')}, "
                f"{escape(_day(new.get('travel_date')))}"
                if moved
                else "Same route and date: a different choice of travel"
            )
            lines.append(f"<b>{change_to}</b>")
        prefs = "".join(
            f'<div style="font-size:13px;line-height:19px;color:{INK};margin-top:4px;">{escape(line)}</div>'
            for line in pick_lines(new.get("pick") if kind in ("reschedule", "book") else None)
        )
        pref_block = (
            f'<div style="margin-top:10px;padding:10px 12px;background:{SOFT};border-radius:8px;">'
            f'<div style="font-size:10px;line-height:14px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{BRAND};">Traveller asked for</div>'
            f"{prefs}</div>"
            if prefs
            else ""
        )
        line_style = f"font-size:13px;line-height:19px;color:{INK};margin-top:4px;"
        extra = "".join(f'<div style="{line_style}">{line}</div>' for line in lines)
        strike = "text-decoration:line-through;color:#94a3b8;" if kind in ("cancel", "gone") else f"color:{INK};"
        rows.append(
            f"""
            <tr><td style="padding:14px 18px;{top}">
              <div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:{MUTED};">{escape(mode)}</div>
              <div style="font-size:16px;line-height:23px;font-weight:700;{strike}margin-top:2px;">{route}</div>
              <div style="font-size:13px;line-height:19px;color:{MUTED};margin-top:1px;">{escape(_day(leg.get('travel_date')))}</div>
              {extra}
              {pref_block}
            </td></tr>"""
        )
    return "".join(rows)


CHANGE_SECTIONS = (
    ("cancel", "Cancel these tickets",
     "Cancel each one, then enter the cancellation charges on the link (₹0 if there were none)."),
    ("reschedule", "Reschedule these tickets",
     "Reschedule with the same airline or railway, or cancel and book another — then upload the new ticket and "
     "enter the charges on the link."),
    ("book", "Book these new tickets",
     "As for any booking: send the company options through the link, and book once they choose."),
    ("gone", "No longer needed", "These weren't booked yet. Don't book them."),
)


def build_agent_change_email(
    *,
    company_name: str,
    reference: str,
    change_reference: str,
    traveller: str,
    mode: str | None,
    cancel: list[dict],
    reschedule: list[dict],
    book: list[dict],
    gone: list[dict],
    link: str,
) -> tuple[str, str, str]:
    """(subject, plain text, html): what an approved change to a trip needs from one agent — only
    their mode's legs. Each item: {old: {mode, from_city, to_city, travel_date, ticket: {pnr,
    provider, amount}}, new: {mode, from_city, to_city, travel_date, pick}}; `cancel` / `gone` have
    only old, `book` only new."""
    kind = {"FLIGHT": "Flight", "TRAIN": "Train"}.get(mode or "", "Ticket")
    subject = f"{kind} changes needed: {traveller} — {reference}"
    sections = {"cancel": cancel, "reschedule": reschedule, "book": book, "gone": gone}
    counts = [
        f"{len(items)} to {name}"
        for name, items in (("cancel", cancel), ("reschedule", reschedule), ("book", book))
        if items
    ]
    preheader = f"{change_reference} · {traveller} · " + (", ".join(counts) or "legs no longer needed")

    text_lines = [
        f"{company_name} has changed a trip you're booking for {traveller}.",
        "",
        f"Reference: {reference} ({change_reference})",
        f"Traveller: {traveller}",
    ]
    for key, title, hint in CHANGE_SECTIONS:
        items = sections[key]
        if not items:
            continue
        text_lines += ["", f"{title.upper()} — {hint}"]
        for item in items:
            leg = item.get("new") if key == "book" else item.get("old")
            line = f"- {leg.get('from_city')} -> {leg.get('to_city')}, {_day(leg.get('travel_date'))}"
            ticket = _ticket_bits((item.get("old") or {}).get("ticket")) if key != "book" else ""
            if ticket:
                line += f" ({ticket})"
            text_lines.append(line)
            if key == "reschedule":
                new = item.get("new") or {}
                text_lines.append(
                    f"  Change to: {new.get('from_city')} -> {new.get('to_city')}, {_day(new.get('travel_date'))}"
                )
            if key in ("reschedule", "book"):
                text_lines += [f"  {line}" for line in pick_lines((item.get("new") or {}).get("pick"))]
    text_lines += [
        "",
        f"Changes page (no login needed): {link}",
        "",
        "This link replaces any earlier one for this trip, which no longer works.",
    ]
    text = "\n".join(text_lines)

    blocks = []
    for key, title, hint in CHANGE_SECTIONS:
        items = sections[key]
        if not items:
            continue
        blocks.append(
            f"""
    <tr><td style="padding:16px 32px 4px 32px;">
      <div style="font-size:12px;line-height:17px;font-weight:800;letter-spacing:0.6px;text-transform:uppercase;color:{INK};">{escape(title)} ({len(items)})</div>
      <div style="font-size:13px;line-height:19px;color:{MUTED};margin:2px 0 8px 0;">{escape(hint)}</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid {LINE};border-radius:10px;">
        {_change_rows(items, key)}
      </table>
    </td></tr>"""
        )

    html = f"""<!DOCTYPE html>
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
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="font-size:20px;line-height:26px;font-weight:800;color:#ffffff;letter-spacing:-0.3px;">Travora</td>
        <td align="right" style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:1px;text-transform:uppercase;color:#bfe3d6;">{escape(company_name)}</td>
      </tr></table>
    </td></tr>

    <tr><td style="padding:30px 32px 6px 32px;">
      <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:#fff4e0;color:#8a5a00;font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">Trip changed · {escape(change_reference)}</div>
      <h1 style="margin:14px 0 0 0;font-size:24px;line-height:31px;font-weight:800;color:{INK};letter-spacing:-0.4px;">{escape(kind)} changes for {escape(traveller)}</h1>
      <p style="margin:8px 0 0 0;font-size:15px;line-height:23px;color:{MUTED};">The company approved a change to this trip. Below is what it needs from you; record each one on the secure link. No login or password is needed.</p>
    </td></tr>

    {"".join(blocks)}

    <tr><td style="height:12px;line-height:12px;font-size:0;">&nbsp;</td></tr>
    <tr><td align="center" style="padding:4px 32px 10px 32px;">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td bgcolor="{BRAND}" style="border-radius:10px;">
          <a href="{escape(link, quote=True)}" style="display:inline-block;padding:15px 34px;font-size:16px;line-height:20px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:10px;">Open the changes &rarr;</a>
        </td>
      </tr></table>
      <p style="margin:14px 0 0 0;font-size:12px;line-height:18px;color:{MUTED};">Button not working? Copy this link into your browser:<br>
        <a href="{escape(link, quote=True)}" style="color:{BRAND};word-break:break-all;">{escape(link)}</a></p>
    </td></tr>

    <tr><td style="padding:18px 32px 30px 32px;">
      <div style="padding:12px 14px;background:#fff8eb;border:1px solid #f5dfb3;border-radius:8px;font-size:12px;line-height:18px;color:#7a5512;">
        <b>This link replaces any earlier one for this trip</b>, which no longer works.
      </div>
    </td></tr>

    <tr><td style="padding:18px 32px;background:{SOFT};border-top:1px solid {LINE};font-size:12px;line-height:18px;color:{MUTED};text-align:center;">
      Sent by the {escape(company_name)} Travel Desk through Travora.<br>This is an automated email; replies to it aren't monitored.
    </td></tr>

  </table>
</td></tr>
</table>
</body>
</html>"""
    return subject, text, html
