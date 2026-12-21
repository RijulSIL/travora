"""Emails for the admin ↔ travel agent conversations (agent_conversation_service): each new
message is emailed to the other side with a button back to the conversation — the agent's booking
link, or the admin's own private link. Replies go through the page, not by email. Same
email-client-safe style as the agent's booking email (tables and inline styles only)."""

from __future__ import annotations

from datetime import date
from html import escape

from app.core.timezone import format_date
from app.services.admin_travel_email import _notes_block, _section, _shell
from app.services.agent_booking_email import BRAND, INK, LINE, MUTED, SOFT

AGENT_TITLES = {"FLIGHT": "Flight agent", "TRAIN": "Train agent", "ALL": "Travel agent"}


def fare_text(value) -> str:
    """₹10,309.00 — rupees and paise, as agents quote fares."""
    return f"₹{float(value):,.2f}" if isinstance(value, (int, float)) else ""


def _when(option: dict, side: str) -> str:
    """'02/12/2026 05:25' (date and/or time, whatever was given) for side 'depart' / 'arrive'."""
    day = option.get(f"{side}_date")
    shown = format_date(date.fromisoformat(day)) if day else ""
    return " ".join(p for p in (shown, option.get(f"{side}_time") or "") if p)


def flight_no(option: dict) -> str:
    return " ".join(p for p in (option.get("name"), option.get("number")) if p) or "Option"


def option_line(option: dict) -> str:
    """'Air India 2499 · Delhi (T3) 02/12/2026 05:25 → Lucknow (T3) 02/12/2026 06:25 · Corporate
    Fare · 01:00 · Economy · ₹10,309.00' — whatever the option has."""
    dep = " ".join(p for p in (option.get("from_station"), _when(option, "depart")) if p)
    arr = " ".join(p for p in (option.get("to_station"), _when(option, "arrive")) if p)
    route = f"{dep} → {arr}" if dep and arr else dep or arr
    parts = [
        flight_no(option),
        route,
        option.get("fare_type"),
        option.get("duration"),
        option.get("travel_class"),
        fare_text(option.get("fare_inr")),
    ]
    line = " · ".join(p for p in parts if p)
    return f"{line} ({option['note']})" if option.get("note") else line


# The agent's own table: (heading, how to read the cell). A column nobody filled in is left out.
OPTION_COLUMNS = (
    ("Flight No", flight_no),
    ("From", lambda o: o.get("from_station") or ""),
    ("Departure", lambda o: _when(o, "depart")),
    ("To", lambda o: o.get("to_station") or ""),
    ("Arrival", lambda o: _when(o, "arrive")),
    ("Fare Type", lambda o: o.get("fare_type") or ""),
    ("Duration", lambda o: o.get("duration") or ""),
    ("Class", lambda o: o.get("travel_class") or ""),
    ("Fare", lambda o: fare_text(o.get("fare_inr"))),
)


def options_table(options: list[dict], heading: str | None, mode: str | None = None, first_number: int = 1) -> str:
    """The options as the agents' emails lay them out: a heading row ("Outbound: Delhi – Lucknow")
    over Sr No | Flight No | From | Departure | To | Arrival | Fare Type | Duration | Class | Fare.
    `first_number`: the Sr No of the first row (one option out of a list keeps the agent's number)."""
    columns = [(title, read) for title, read in OPTION_COLUMNS if any(read(o) for o in options)]
    if mode == "TRAIN":
        columns = [("Train No" if title == "Flight No" else title, read) for title, read in columns]
    cell = f"padding:7px 6px;border:1px solid {LINE};font-size:12px;line-height:16px;color:{INK};vertical-align:top;"
    head = "".join(
        f'<th align="left" style="{cell}background:{SOFT};font-weight:700;color:{MUTED};">{escape(t)}</th>'
        for t in ("Sr No", *(t for t, _r in columns))
    )
    rows = "".join(
        "<tr>"
        + f'<td style="{cell}">{i + first_number}</td>'
        + "".join(
            f'<td style="{cell}{"font-weight:700;white-space:nowrap;" if title == "Fare" else ""}">{escape(read(o))}</td>'
            for title, read in columns
        )
        + "</tr>"
        for i, o in enumerate(options)
    )
    caption = (
        f'<tr><td colspan="{len(columns) + 1}" style="{cell}font-size:13px;font-weight:700;color:{BRAND};">'
        f"{escape(heading)}</td></tr>"
        if heading
        else ""
    )
    return f"""
    <tr><td style="padding:16px 24px 8px 24px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
        {caption}<tr>{head}</tr>{rows}
      </table>
    </td></tr>"""


def _button(link: str, label: str) -> str:
    return f"""
    <tr><td align="center" style="padding:18px 32px 10px 32px;">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td bgcolor="{BRAND}" style="border-radius:10px;">
          <a href="{escape(link, quote=True)}" style="display:inline-block;padding:14px 30px;font-size:15px;line-height:20px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:10px;">{escape(label)} &rarr;</a>
        </td>
      </tr></table>
      <p style="margin:14px 0 0 0;font-size:12px;line-height:18px;color:{MUTED};">Button not working? Copy this link into your browser:<br>
        <a href="{escape(link, quote=True)}" style="color:{BRAND};word-break:break-all;">{escape(link)}</a></p>
    </td></tr>"""


MODE_WORDS = {"FLIGHT": "Flight", "TRAIN": "Train"}


def build_message_email(
    *,
    reference: str,
    traveller: str,
    route: str,
    sender_label: str,
    kind: str,
    body: str | None,
    file_names: list[str],
    leg_label: str | None,
    options: list[dict] | None,
    chosen: dict | None,
    link: str,
    to_agent: bool,
    company_name: str,
    leg_heading: str | None = None,
    mode: str | None = None,
    preferred: dict | None = None,
) -> tuple[str, str, str]:
    """(subject, plain text, html) for one new message. `sender_label`: who wrote it ("Flight
    agent", "Rohan Mehta (Admin)"). kind OPTIONS: `options` offered for the leg `leg_label`
    ("Delhi → Lucknow · 02/12/2026"), laid out as the agents' own emails are — a table under
    `leg_heading` ("Outbound: Delhi – Lucknow"). kind CHOICE: `chosen` = {"index", "option",
    "leg_label"}. `preferred` (an admin passing on the traveller's reply): {"index", "option",
    "heading", "mode", "traveller"} — the option the traveller would prefer, as one row of the
    agent's own table, with the agent's number."""
    count = len(options or [])
    if kind == "OPTIONS":
        leg = (leg_label or route).replace(" → ", " – ").replace(" · ", ", ")
        subject = f"{MODE_WORDS.get(mode or '', 'Ticket')} options: {leg} · {traveller} — {reference}"
        heading = f"{sender_label} sent {count} option{'s' if count != 1 else ''} to choose from"
    elif kind == "CHOICE":
        subject = f"{sender_label} chose a ticket — {reference}"
        heading = f"{sender_label} chose option {chosen['index'] + 1}" if chosen else f"{sender_label} chose a ticket"
    else:
        subject = f"New message from {sender_label} — {reference}"
        heading = f"New message from {sender_label}"
    intro = escape(f"About {reference}: {traveller}, {route}.")
    action = "Reply or book" if to_agent else ("Choose a ticket" if kind == "OPTIONS" else "Open the conversation")

    text = [f"{heading}.", f"About {reference}: {traveller}, {route}.", ""]
    html_body = ""
    # The message first, then what it's about — as an agent's own email reads.
    if body:
        text += [body, ""]
        # Line breaks kept ("Dear Sir," / "Please find the options below.").
        html_body += _notes_block(f"{sender_label} wrote", body).replace(
            escape(body), escape(body).replace("\n", "<br>")
        )
    if kind == "OPTIONS" and options:
        text.append(leg_heading or (f"Options for {leg_label}" if leg_label else "Options"))
        text += [f"  {i + 1}. {option_line(o)}" for i, o in enumerate(options)]
        text.append("")
        html_body += options_table(options, leg_heading or leg_label, mode)
    if preferred:
        who = preferred.get("traveller") or "The traveller"
        title = f"{who} would prefer option {preferred['index'] + 1}"
        text += [f"{title}: {option_line(preferred['option'])}", ""]
        html_body += (
            f'<tr><td style="padding:14px 24px 0 24px;font-size:14px;line-height:20px;font-weight:700;color:{INK};">'
            f"{escape(title)}</td></tr>"
        ) + options_table(
            [preferred["option"]], preferred.get("heading"), preferred.get("mode"), first_number=preferred["index"] + 1
        )
    if kind == "CHOICE" and chosen:
        line = option_line(chosen["option"])
        text += [f"Chosen for {chosen['leg_label']}: {line}" if chosen.get("leg_label") else f"Chosen: {line}", ""]
        html_body += _section(
            f"Chosen for {chosen['leg_label']}" if chosen.get("leg_label") else "Chosen",
            f'<tr><td style="padding:12px 14px;font-size:15px;line-height:21px;color:{INK};font-weight:700;">'
            f"{escape(line)}</td></tr>",
        )
    if file_names:
        text += ["Files: " + ", ".join(file_names), ""]
        html_body += (
            f'<tr><td style="padding:10px 32px 0 32px;font-size:13px;line-height:19px;color:{MUTED};">'
            f"Files: {escape(', '.join(file_names))} (open the conversation to see them)</td></tr>"
        )
    text += [f"{action}: {link}", "", "Reply through the link above — replies to this email aren't read."]
    html_body += _button(link, action)

    footer = (
        f"Sent by the {escape(company_name)} Travel Desk through Travora."
        if to_agent
        else "Only admins and the travel agent can see this conversation. The link is yours alone — don't forward it."
    )
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route}",
        badge=f"Booking conversation · {reference}",
        heading=heading,
        intro=intro,
        body=html_body + '<tr><td style="height:18px;line-height:18px;font-size:0;">&nbsp;</td></tr>',
        footer=footer,
    )
    return subject, "\n".join(text), html


def build_traveller_reply_email(
    *,
    reference: str,
    traveller: str,
    route: str,
    what: str,
    body: str | None,
    preferred: tuple[int, dict] | None,
    leg_heading: str | None,
    link: str,
) -> tuple[str, str, str]:
    """(subject, plain text, html) to an admin: the traveller replied to `what` ("flight options",
    "a message") an admin sent them from the agent. `preferred`: (index, option) they'd prefer.
    Only the admins see the reply; the link is the admin's own conversation link."""
    about = what if what == "a message" else f"the {what}"
    subject = f"{traveller} replied about {about} — {reference}"
    heading = f"{traveller} replied"
    intro = escape(f"About {reference}: {traveller}, {route}. They replied to {about} you sent them from the agent.")
    text = [f"{heading}.", f"About {reference}: {traveller}, {route}.", ""]
    html_body = ""
    if preferred is not None:
        index, option = preferred
        line = option_line(option)
        label = f"They'd prefer option {index + 1}" + (f" for {leg_heading}" if leg_heading else "")
        text += [f"{label}: {line}", ""]
        html_body += _section(
            label,
            f'<tr><td style="padding:12px 14px;font-size:15px;line-height:21px;color:{INK};font-weight:700;">'
            f"{escape(line)}</td></tr>",
        )
    if body:
        text += [body, ""]
        html_body += _notes_block(f"{traveller} wrote", body).replace(escape(body), escape(body).replace("\n", "<br>"))
    action = "Open the conversation"
    text += [
        "Only admins see this reply. To pass it on, use “Send to agent” in the conversation.",
        "",
        f"{action}: {link}",
    ]
    html_body += (
        f'<tr><td style="padding:12px 32px 0 32px;font-size:13px;line-height:19px;color:{MUTED};">'
        "Only admins see this reply. To pass it on, use “Send to agent” in the conversation.</td></tr>"
    )
    html_body += _button(link, action)
    html = _shell(
        subject=subject,
        preheader=f"{reference} · {traveller} · {route}",
        badge=f"Booking conversation · {reference}",
        heading=heading,
        intro=intro,
        body=html_body + '<tr><td style="height:18px;line-height:18px;font-size:0;">&nbsp;</td></tr>',
        footer="Only admins and the travel agent can see this conversation. "
        "The link is yours alone — don't forward it.",
    )
    return subject, "\n".join(text), html
