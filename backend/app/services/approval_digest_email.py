"""The daily approval reminder: one email per approver listing everything still waiting on them.

The SLA monitor (app.workers.sla_monitor) gathers each approver's due reminders at 10 am on a
working day and sends them here as one email instead of one email per request. Everything from
the requests is escaped: step names and references can carry what admins typed.
"""

from __future__ import annotations

from datetime import datetime
from html import escape

from app.core.config import settings
from app.core.timezone import format_datetime
from app.services.admin_travel_email import _section, _shell
from app.services.agent_booking_email import INK, LINE, MUTED
from app.services.agent_message_email import _button

PENDING_APPROVALS_LINK = "/claims/pending"
OVERDUE_RED = "#b42318"


def _url(link: str) -> str:
    return link if link.startswith("http") else f"{settings.app_url}/{link.lstrip('/')}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def sort_items(items: list[dict], now: datetime) -> list[dict]:
    """Past their SLA first, then the soonest deadline first."""
    return sorted(items, key=lambda item: (item["deadline"] is None, item["deadline"] or now, item["ref"]))


def _due_text(item: dict, now: datetime) -> tuple[str, bool]:
    deadline = item["deadline"]
    if deadline is None:
        return "No SLA", False
    if deadline <= now:
        return f"Past its SLA since {format_datetime(deadline)}", True
    return f"Due {format_datetime(deadline)}", False


def build_approval_digest_email(items: list[dict], now: datetime) -> tuple[str, str, str]:
    """(subject, plain text, html). items: {ref, kind, step, link, deadline} — kind such as "Claim"
    or "Travel request", step the approval step it's waiting at, link where to open it."""
    items = sort_items(items, now)
    count = len(items)
    overdue = sum(1 for item in items if item["deadline"] is not None and item["deadline"] <= now)
    heading = f"{_plural(count, 'request')} {'is' if count == 1 else 'are'} waiting for you"
    subject = f"[Travora] Reminder: {heading}"
    intro = "Here's everything still waiting on your approval, the earliest deadline first."
    if overdue:
        intro += f" {_plural(overdue, 'request')} {'is' if overdue == 1 else 'are'} already past the SLA."

    rows = []
    for i, item in enumerate(items):
        due, late = _due_text(item, now)
        top = "" if i == 0 else f"border-top:1px solid {LINE};"
        href = escape(_url(item["link"]), quote=True)
        due_style = f"font-size:12px;line-height:17px;color:{OVERDUE_RED if late else MUTED};"
        if late:
            due_style += "font-weight:700;"
        rows.append(
            f"""<tr><td style="padding:10px 16px;{top}font-size:13px;line-height:19px;color:{INK};">
              <a href="{href}" style="color:{INK};font-weight:700;text-decoration:none;">{escape(item['ref'])}</a>
              <span style="color:{MUTED};"> &middot; {escape(item['kind'])} &middot; {escape(item['step'])}</span>
              <div style="{due_style}">{escape(due)}</div>
            </td></tr>"""
        )
    body = _section("Waiting on you", "".join(rows))
    body += _button(_url(PENDING_APPROVALS_LINK), "Open Pending Approvals")
    body += '<tr><td style="height:18px;line-height:18px;font-size:0;">&nbsp;</td></tr>'

    html = _shell(
        subject=subject,
        preheader=intro,
        badge="Daily reminder",
        heading=heading,
        intro=escape(intro),
        body=body,
        footer="Sent once each working day at 10 am while anything is waiting on you.",
    )
    text = "\n".join(
        [heading, "", intro, ""]
        + [f"- {item['ref']} · {item['kind']} · {item['step']} — {_due_text(item, now)[0]}" for item in items]
        + ["", f"Open Pending Approvals: {_url(PENDING_APPROVALS_LINK)}"]
    )
    return subject, text, html
