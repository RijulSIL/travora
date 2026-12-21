import asyncio
import html
import smtplib
from contextlib import contextmanager
from contextvars import ContextVar
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.auth import User
from app.models.claim_workflow import Notification


def _addresses(value: str | list[str] | None) -> list[str]:
    """One address or several, trimmed, blanks and repeats dropped, in order."""
    items = [value] if isinstance(value, str) else list(value or [])
    return list(dict.fromkeys(a.strip() for a in items if a and a.strip()))


def send_email_sync(
    to_email: str | list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    attachments: list[dict] | None = None,
    bcc: list[str] | None = None,
) -> bool:
    """
    Synchronous SMTP dispatch block. Returns whether the email went out (the simulator counts).
    If smtp_host is unset/empty or matches placeholder, functions in SIMULATOR mode.
    `to_email` can be several addresses: one email, everyone in To (people of the same role get
    the same email together, not one each — send_group_email).
    `bcc` addresses get it too but are never written into the message, so no recipient sees them.
    """
    to = _addresses(to_email)
    if not to:
        return False
    to_email = ", ".join(to)
    bcc = [address for address in _addresses(bcc) if address not in to]
    host = settings.smtp_host
    if not host or host == "smtp.example.com" or "example.com" in host.lower():
        print("\n==================================================")
        print("[SMTP SIMULATOR] OUTGOING EMAIL")
        print(f"To:      {to_email}")
        if bcc:
            print(f"Bcc:     {len(bcc)} recipient(s)")
        print(f"Subject: {subject}")
        print(f"Body:\n{body_text}")
        if attachments:
            names = ", ".join(a["filename"] for a in attachments)
            print(f"Attachments: {names}")
        print("==================================================\n")
        return True

    # Real SMTP send — "mixed" so attachments and the text/html alternative can coexist.
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from_email))
    msg["To"] = to_email

    alt = MIMEMultipart("alternative")
    # Plaintext fallback
    alt.attach(MIMEText(body_text, "plain"))

    # HTML body
    if body_html:
        alt.attach(MIMEText(body_html, "html"))
    else:
        # Default simple template if none provided. The text can hold what people typed (cities,
        # project codes), so it's escaped, never read as HTML.
        safe_text = html.escape(body_text).replace("\n", "<br>")
        simple_html = f"""
        <html>
        <body style="font-family: Arial, sans-serif; color: #333333; line-height: 1.6;">
            <div style="max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e2e8f0; border-radius: 8px;">
                <h2 style="color: #116149; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px;">Travora Notification</h2>
                <p>{safe_text}</p>
                <div style="margin-top: 30px; padding-top: 15px; border-top: 1px solid #e2e8f0; font-size: 12px; color: #718096;">
                    This is an automated system email. Please do not reply to this address.
                </div>
            </div>
        </body>
        </html>
        """
        alt.attach(MIMEText(simple_html, "html"))
    msg.attach(alt)

    for attachment in attachments or []:
        part = MIMEApplication(attachment["content"], Name=attachment["filename"])
        part["Content-Disposition"] = f'attachment; filename="{attachment["filename"]}"'
        msg.attach(part)

    try:
        # Connect to SMTP
        port = settings.smtp_port
        use_ssl = (port == 465)
        
        if use_ssl:
            server_class = smtplib.SMTP_SSL
        else:
            server_class = smtplib.SMTP

        with server_class(host, port, timeout=10) as server:
            if not use_ssl and port != 1025:
                server.ehlo()
                try:
                    server.starttls()
                    server.ehlo()
                except Exception as te:
                    print(f"[SMTP WARNING] STARTTLS failed or unsupported: {te}")

            user = settings.smtp_user
            password = settings.smtp_password
            if user and password and "dummy" not in user:
                server.login(user, password)

            server.sendmail(settings.smtp_from_email, [*to, *bcc], msg.as_string())
            extra = f" (+{len(bcc)} Bcc)" if bcc else ""
            print(f"[SMTP SUCCESS] Email successfully dispatched to {to_email}{extra}")
        return True
    except Exception as e:
        print(f"[SMTP ERROR] Failed to send email to {to_email} via {host}:{port}: {e}")
        return False


async def send_email_async(
    to_email: str | list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    attachments: list[dict] | None = None,
    bcc: list[str] | None = None,
) -> bool:
    """
    Dispatches the email asynchronously via a separate thread worker. Returns whether it went out.
    """
    if bcc:
        return await asyncio.to_thread(send_email_sync, to_email, subject, body_text, body_html, attachments, bcc)
    return await asyncio.to_thread(send_email_sync, to_email, subject, body_text, body_html, attachments)


async def send_group_email(
    addresses: list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    attachments: list[dict] | None = None,
) -> int:
    """The same email to a group (every admin, every HRBP, an approver pool): one email with all of
    them in To, not one each. Returns how many it reached (0 when it didn't go out)."""
    to = _addresses(addresses)
    if not to:
        return 0
    sent = await send_email_async(
        to_email=to[0] if len(to) == 1 else to,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        attachments=attachments,
    )
    return len(to) if sent else 0


# ---------------------------------------------------------------- one email per role, not per person

# A notification often goes to everyone in a role at once (an approval step open to any HRBP or
# anyone in Finance, a reminder to that pool, every HRBP told about a booking). Their emails are
# identical, so they're sent as one with all of them in To: identical emails to people of the
# same role, made within GROUP_EMAIL_WAIT_SECONDS of each other (one loop over the pool), join up.
# People in different roles, or getting different text, still get their own email.
GROUP_EMAIL_WAIT_SECONDS = 1.5
_GROUP_EMAILS: dict[tuple, list[str]] = {}
_GROUP_TASKS: set[asyncio.Task] = set()  # kept so a waiting send isn't garbage-collected


def _queue_role_email(role: str, address: str, subject: str, text: str, html: str) -> None:
    key = (id(asyncio.get_running_loop()), role, subject, text, html)
    waiting = _GROUP_EMAILS.get(key)
    if waiting is not None:
        if address not in waiting:
            waiting.append(address)
        return
    _GROUP_EMAILS[key] = [address]
    task = asyncio.create_task(_send_role_email_later(key))
    _GROUP_TASKS.add(task)
    task.add_done_callback(_GROUP_TASKS.discard)


async def _send_role_email_later(key: tuple) -> None:
    await asyncio.sleep(GROUP_EMAIL_WAIT_SECONDS)
    addresses = _GROUP_EMAILS.pop(key, [])
    _loop, _role, subject, text, html = key
    try:
        await send_group_email(addresses, subject, text, html)
    except Exception as e:  # noqa: BLE001 — a mail failure never breaks what made the notice
        print(f"[SMTP DISPATCH WARNING] Could not send a notification email: {e}")


def queue_email(user: User | None, subject: str, text: str, html: str) -> None:
    """Emails `user` a moment later — together with anyone of the same role getting the very same
    email (as create_notification does). Nothing when they have no email address."""
    if user is not None and (user.email or "").strip():
        _queue_role_email(_role_key(user), user.email.strip(), subject, text, html)


def send_email_in_background(
    to_email: str | list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    attachments: list[dict] | None = None,
    bcc: list[str] | None = None,
) -> None:
    """Sends the email without waiting for it: the mail server can take seconds (connect, TLS, log
    in), and whoever clicked shouldn't wait for that (21/12/2026: the agent conversations, ticket
    uploads, sending a trip to the agents, the admins' travel emails, approve-all). Kept with the
    other waiting sends, so send_waiting_emails() still waits for it at shutdown. A failure is
    printed, never raised."""

    async def _go() -> None:
        try:
            extra = {"bcc": bcc} if bcc else {}
            await send_email_async(
                to_email=to_email, subject=subject, body_text=body_text, body_html=body_html,
                attachments=attachments, **extra,
            )
        except Exception as e:  # noqa: BLE001
            print(f"[SMTP DISPATCH WARNING] Could not send an email to {to_email}: {e}")

    task = asyncio.create_task(_go())
    _GROUP_TASKS.add(task)
    task.add_done_callback(_GROUP_TASKS.discard)


def send_group_email_in_background(
    addresses: list[str],
    subject: str,
    body_text: str,
    body_html: str | None = None,
    attachments: list[dict] | None = None,
) -> int:
    """send_group_email without waiting for the mail server (one email, everyone in To). Returns
    how many it's going to."""
    to = _addresses(addresses)
    if not to:
        return 0
    send_email_in_background(to[0] if len(to) == 1 else to, subject, body_text, body_html, attachments)
    return len(to)


async def send_waiting_emails() -> None:
    """Waits for any emails still being gathered (at shutdown, or the end of a one-off job), so
    none is lost when the event loop stops."""
    if _GROUP_TASKS:
        await asyncio.gather(*list(_GROUP_TASKS), return_exceptions=True)


def _role_key(user: User) -> str:
    return getattr(user.role, "value", None) or str(user.role)


# The status pill on a notification email, by keywords in its title (first match wins): (label,
# text colour, background). The email itself is in the brand green like every other Travora email;
# colour here only where it means something — red for a rejection, amber when someone must act.
_STATUS_RULES = (
    (("approved", "settled"), ("Approved", "#116149", "#e7f3ee")),
    (("rejected",), ("Rejected", "#b42318", "#fef3f2")),
    (("sent back", "clarification"), ("Revision required", "#b54708", "#fffaeb")),
    (("pending", "approval"), ("Waiting on you", "#116149", "#e7f3ee")),
    (("breach", "critical"), ("Escalated", "#b42318", "#fef3f2")),
    (("advance", "reminder"), ("Action required", "#b54708", "#fffaeb")),
    # Something from the travel agent an admin sent the traveller (traveller_share_service).
    (("to check",), ("Waiting on you", "#116149", "#e7f3ee")),
)
_STATUS_INFO = ("For your information", "#475569", "#f1f5f9")
# A trailing "Reason: …" (etc.) in a notification's body is shown in its own box.
_REASON_SEPARATORS = (
    ("Reason:", "Reason"),
    ("Reason :", "Reason"),
    ("Remarks:", "Remarks"),
    ("Remarks :", "Remarks"),
    ("Comment:", "Approver's comment"),
    ("Comment :", "Approver's comment"),
    ("Note from the travel desk:", "Note from the travel desk"),
)


def build_notification_email(*, title: str, body: str | None, link: str | None, category: str) -> tuple[str, str, str]:
    """(subject, plain text, html) for an in-app notification's email — in the same layout and
    brand green as Travora's other emails (admin_travel_email._shell). Everything from the
    notification is escaped: titles and bodies can carry what people typed (reasons, comments)."""
    import re
    from html import escape

    from app.services.admin_travel_email import _facts_block, _notes_block, _shell
    from app.services.agent_message_email import _button

    message = (body or title).strip()
    lowered = title.lower()
    status_label, status_colour, status_background = next(
        (style for words, style in _STATUS_RULES if any(w in lowered for w in words)), _STATUS_INFO
    )

    main_message, reason_label, reason_text = message, None, None
    for separator, label in _REASON_SEPARATORS:
        if separator in message:
            main_message, reason_text = (part.strip() for part in message.split(separator, 1))
            reason_label = label
            break

    # The item it's about (SIL-102-007, SIL-TR-102-007, CLM-2026-0017, TR-0007), with a route when
    # the message has one.
    reference = None
    ref_match = re.search(
        r"\b(SIL-(?:TR-)?[0-9A-Z]+-\d{3,}|CLM-\d{4}-\d+|CLM-?\d+|TR-?\d+|REL-?\d+)\b", f"{title} {message}"
    )
    # City names are capitalised words: "New Delhi -> Navi Mumbai", not "your request Delhi".
    city = r"[A-Z][A-Za-z.]*(?:\s[A-Z][A-Za-z.]*)*"
    route_match = re.search(rf"({city})\s*(?:->|→)\s*({city})", main_message)
    route = f"{route_match.group(1).strip()} → {route_match.group(2).strip()}" if route_match else None
    if ref_match:
        reference = f"{ref_match.group(1)} ({route})" if route else ref_match.group(1)
    elif route:
        reference = route

    pill = (
        f'<span style="display:inline-block;padding:2px 10px;border-radius:999px;background:{status_background};'
        f'color:{status_colour};font-size:12px;line-height:18px;font-weight:700;">{escape(status_label)}</span>'
    )
    facts = ([("Reference", escape(reference))] if reference else []) + [("Status", pill)]
    html_body = _facts_block(facts)
    if reason_text:
        html_body += _notes_block(reason_label, reason_text)
    url = None
    if link:
        # APP_URL is where people open Travora (same as the welcome email's link).
        url = link if link.startswith("http") else f"{settings.app_url}/{link.lstrip('/')}"
        html_body += _button(url, "Open in Travora")
    html_body += '<tr><td style="height:18px;line-height:18px;font-size:0;">&nbsp;</td></tr>'

    support = (settings.smtp_from_email or "").strip()
    footer = "Simon India Ltd. (SIL) · Travora"
    if support:
        footer += f'<br>Questions? <a href="mailto:{escape(support, quote=True)}" style="color:#116149;">{escape(support)}</a>'
    html = _shell(
        subject=title,
        preheader=main_message[:140],
        badge=category.replace("_", " ").capitalize(),
        heading=title,
        intro=escape(main_message),
        body=html_body,
        footer=footer,
    )
    text = "\n".join(
        [title, "", main_message]
        + ([f"{reason_label}: {reason_text}"] if reason_text else [])
        + ([f"Reference: {reference}"] if reference else [])
        + [f"Status: {status_label}"]
        + ([f"Open in Travora: {url}"] if url else [])
    )
    return f"[Travora] {title}", text, html


# ---------------------------------------------------------------- an approver's "your turn" email, held

# While an admin approves every remaining step at once (override_service), the "approval required"
# emails each step would send as it opens are held here instead: the steps it then approves have
# no use for them (one Bcc email tells all those approvers instead), and any left over — a step
# after the approvers', such as Finance — are sent as usual (send_held_turn_emails).
_HELD_TURN_EMAILS: ContextVar[list | None] = ContextVar("held_turn_emails", default=None)


@contextmanager
def holding_turn_emails():
    """Holds the "your turn" emails sent inside it; yields the list they're held in."""
    held: list[dict] = []
    token = _HELD_TURN_EMAILS.set(held)
    try:
        yield held
    finally:
        _HELD_TURN_EMAILS.reset(token)


def send_turn_email_now(*, user_id: int, title: str, body: str | None, link: str | None, category: str) -> bool:
    """For an approver's "your turn" notice: whether to email it now (create_notification's
    send_email). False while held, when it's kept for send_held_turn_emails. The in-app notice is
    made either way."""
    held = _HELD_TURN_EMAILS.get()
    if held is None:
        return True
    held.append({"user_id": user_id, "title": title, "body": body, "link": link, "category": category})
    return False


async def send_held_turn_emails(entries: list[dict], db: AsyncSession) -> int:
    """Sends held "your turn" emails as create_notification would have: people of the same role
    getting the same email share one. Returns how many people it reached. Never raises."""
    groups: dict[tuple, list[str]] = {}
    for entry in entries:
        try:
            user = await db.get(User, entry["user_id"])
            if not (user and user.email):
                continue
            email = build_notification_email(
                title=entry["title"], body=entry["body"], link=entry["link"], category=entry["category"]
            )
            groups.setdefault((_role_key(user), *email), []).append(user.email)
        except Exception as e:  # noqa: BLE001 — one failed email never stops the others
            print(f"[SMTP DISPATCH WARNING] Could not send a held approval email: {e}")
    sent = 0
    for (_role, subject, text, html_content), addresses in groups.items():
        try:
            sent += await send_group_email(addresses, subject, text, html_content)
        except Exception as e:  # noqa: BLE001
            print(f"[SMTP DISPATCH WARNING] Could not send a held approval email: {e}")
    return sent


async def create_notification(
    user_id: int,
    title: str,
    body: str | None,
    link: str | None,
    category: str,
    db: AsyncSession,
    send_email: bool = True,
) -> Notification:
    row = Notification(
        user_id=user_id,
        title=title.strip(),
        body=body.strip() if body else None,
        link=link.strip() if link else None,
        category=category,
        is_read=False,
    )
    db.add(row)
    await db.flush()

    # Email dispatch logic
    try:
        user_result = await db.execute(select(User).where(User.id == user_id))
        user = user_result.scalar_one_or_none()
        if send_email and user and user.email:
            subject, text, html_content = build_notification_email(
                title=title, body=body, link=link, category=category
            )
            # Sent a moment later, in one email with anyone else of the same role getting the
            # same notice (_queue_role_email).
            _queue_role_email(_role_key(user), user.email, subject, text, html_content)
    except Exception as email_err:
        print(f"[SMTP DISPATCH WARNING] Could not trigger email notification: {email_err}")

    return row


async def mark_read(notification_id: int, user_id: int, db: AsyncSession) -> Notification:
    row = await db.get(Notification, notification_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    row.is_read = True
    await db.commit()
    await db.refresh(row)
    return row


async def mark_all_read(user_id: int, db: AsyncSession) -> int:
    result = await db.execute(
        select(Notification).where(Notification.user_id == user_id, Notification.is_read.is_(False))
    )
    rows = list(result.scalars().all())
    for row in rows:
        row.is_read = True
    await db.commit()
    return len(rows)


async def _shown(user_id: int, db: AsyncSession) -> list:
    """The user's notifications that are shown right now: not advance ones while advances are
    turned off (they come back when advances are turned on)."""
    from app.models.claim_workflow import NotificationCategory
    from app.services.advance_service import is_advances_enabled

    conditions = [Notification.user_id == user_id]
    if not await is_advances_enabled(db):
        conditions.append(Notification.category != NotificationCategory.ADVANCE.value)
    return conditions


async def list_notifications(user_id: int, db: AsyncSession, limit: int = 20) -> list[Notification]:
    safe_limit = max(1, min(limit, 100))
    result = await db.execute(
        select(Notification)
        .where(*await _shown(user_id, db))
        .order_by(Notification.created_at.desc(), Notification.sqlid.desc())
        .limit(safe_limit)
    )
    return list(result.scalars().all())


async def unread_count(user_id: int, db: AsyncSession) -> int:
    result = await db.execute(
        select(func.count(Notification.sqlid)).where(*await _shown(user_id, db), Notification.is_read.is_(False))
    )
    return int(result.scalar_one() or 0)
