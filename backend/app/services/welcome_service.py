# ruff: noqa: E501 — the email's inline-styled HTML (email clients ignore stylesheets) runs long.
"""The welcome email for people added to Travora (Add user, CSV import, Resend in User
management). Everyone added starts with TEMPORARY_PASSWORD (users.must_change_password).

With Sign in with Microsoft set up (since 09/12/2026) the email tells them to sign in with their
Microsoft work account and shows no password; otherwise it gives the temporary password, which they
replace with their own at their first sign-in.

The subject and message come from the editable "user_welcome" notification template; the details
(sign-in email, how to sign in or the temporary password, role, department, manager) and the Sign in
button are always added below the message, so nobody gets a welcome email without their sign-in
details.

Many at once (User management → select people → Send welcome email): one shared email instead of
one each — addressed to the admin sending it, with everyone selected in Bcc (so nobody sees the
others' addresses), BCC_BATCH people per email. Since it's the same email for all, it reads like a
personal one with no name in it (nothing hints it went to many: "Welcome to Travora", "Hi,",
"Welcome aboard") and says "Your work email" where the personal one has their address, with the
temporary password (the same for everyone) and no role / department / manager."""

import asyncio
import html
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timezone import now_ist
from app.models.auth import User
from app.models.claim_workflow import NotificationTemplate
from app.models.employee import Employee
from app.models.expense_category import CompanyProfile
from app.services.microsoft_auth_service import microsoft_configured
from app.services.notification_service import send_email_async

TEMPORARY_PASSWORD = "Welcome@123"
TEMPLATE_KEY = "user_welcome"
# People per shared email (plus the admin it's addressed to): mail servers cap recipients per
# message — Gmail at 100 — so a big selection goes out as a few emails, a short pause apart.
BCC_BATCH = 90
SHARED_SIGN_IN_EMAIL = "Your work email"
# Same names the app shows (frontend formatters.js).
_ROLE_NAMES = {
    "EMPLOYEE": "Employee",
    "REPORTING_MANAGER": "Manager",
    "HRBP_HR": "HRBP / HR",
    "PAYROLL": "Payroll",
    "FINANCE": "Finance",
    "IT_ADMIN": "IT Admin",
    "CEO": "CEO",
    "GROUP_HEAD_HR": "Group Head HR",
    "RECRUITER": "Recruiter",
}

_DEFAULT_SUBJECT = "Welcome to Travora, {{first_name}}"
# Used when the "user_welcome" template has no message saved. The Microsoft one is also what
# migration e1c4a7b9d2f6 put in the saved template (where it hadn't been edited).
_DEFAULT_BODY_MICROSOFT = (
    "Hi {{first_name}},\n\nYour Travora account is ready. Travora is where you raise travel requests, "
    "claim expenses and follow them through approval and payment.\n\nYour first sign-in\n"
    "1. Click Open Travora below.\n"
    "2. If Microsoft asks, sign in with your work account. There's no separate Travora password.\n"
    "3. Add your meal preference and ID for travel, then take a 2-minute tour of Travora.\n\n"
    "Didn't expect this email? Contact your HR or IT team."
)


def _login_link() -> str:
    """Where the email's button goes. With Microsoft sign-in, the site itself: it signs them in
    straight away (silently if they're already signed in to Microsoft). Otherwise the login page."""
    return f"{settings.app_url}/" if microsoft_configured() else f"{settings.app_url}/login"
_DEFAULT_BODY_PASSWORD = (
    "Hi {{first_name}},\n\nYour Travora account is ready.\n\nYour first sign-in\n"
    "1. Sign in with your email and the temporary password below.\n2. Enter the code we email you.\n"
    "3. Set your own password. The temporary one stops working after that.\n"
    "4. Add your meal preference and ID for travel, then take a 2-minute tour of Travora."
)


def _render(template: str, values: dict[str, str]) -> str:
    """Fills {{placeholders}}; unknown ones are left as they are."""
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: values.get(m.group(1), m.group(0)), template)


# A name placeholder with the comma or space in front of it: "Welcome to Travora, {{first_name}}",
# "Hi {{first_name}},".
_NAME_PLACEHOLDER = re.compile(r"(?:[ \t]*,[ \t]*|[ \t]+)?\{\{\s*(?:first_name|name)\s*\}\}")


def _without_names(template: str) -> str:
    """The template with the person's name taken out, and the comma or space that went with it —
    "Welcome to Travora, {{first_name}}" → "Welcome to Travora", "Hi {{first_name}}," → "Hi,". A
    name that started a line takes the comma after it too ("{{first_name}}, welcome" → "welcome")."""
    text = _NAME_PLACEHOLDER.sub("", template)
    return re.sub(r"(?m)^([ \t]*),[ \t]*", r"\1", text)


async def _values(user: User, db: AsyncSession) -> dict[str, str]:
    employee = await db.get(Employee, user.employee_id) if user.employee_id else None
    manager_name = ""
    if employee and employee.reporting_manager_id:
        manager = (await db.execute(select(User).where(User.employee_id == employee.reporting_manager_id))).scalars().first()
        manager_employee = await db.get(Employee, employee.reporting_manager_id)
        manager_name = (manager.full_name if manager else None) or (manager_employee.full_name if manager_employee else "")
    profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    name = user.full_name or (employee.full_name if employee else None) or user.email
    return {
        "name": name,
        "first_name": name.split()[0] if name else "",
        "email": user.email,
        "temporary_password": TEMPORARY_PASSWORD,
        "role": _ROLE_NAMES.get(user.role.value, user.role.value.replace("_", " ").title())
        + (" · Manager" if user.is_manager and user.role.value not in ("CEO", "REPORTING_MANAGER") else ""),
        "department": (employee.department if employee else None) or "",
        "manager": manager_name or "",
        "company_name": (profile.company_name if profile else "") or "",
        "login_link": _login_link(),
    }


# The look shared with Travora's other emails (agent_booking_email / admin_travel_email).
_BRAND = "#116149"
_BRAND_DARK = "#0b4434"
_BRAND_TINT = "#e7f3ee"
_INK = "#1f2a37"
_TEXT = "#334155"
_MUTED = "#64748b"
_LINE = "#e5e9ee"
_SOFT = "#f6f8f7"
_FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_STEP = re.compile(r"^\s*(\d+)[.)]\s+(.+)$")


def _paragraph(block: str, *, muted: bool = False) -> str:
    size, colour = ("13px;line-height:20px", _MUTED) if muted else ("15px;line-height:24px", _TEXT)
    text = html.escape(block.strip()).replace("\n", "<br>")
    return f'<p style="margin:0 0 16px 0;font-size:{size};color:{colour};">{text}</p>'


def _steps(heading: str | None, items: list[tuple[str, str]]) -> str:
    """A numbered list from the template ("1. Sign in ...") as numbered circles."""
    rows = "".join(
        f"""<tr>
          <td valign="top" width="34" style="padding:0 0 12px 0;">
            <div style="width:24px;height:24px;border-radius:12px;background:{_BRAND_TINT};color:{_BRAND};font-size:12px;line-height:24px;font-weight:800;text-align:center;">{number}</div>
          </td>
          <td valign="top" style="padding:2px 0 12px 0;font-size:14px;line-height:21px;color:{_TEXT};">{html.escape(text)}</td>
        </tr>"""
        for number, text in items
    )
    title = (
        f'<div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:{_MUTED};margin:4px 0 12px 0;">{html.escape(heading)}</div>'
        if heading
        else ""
    )
    return f'{title}<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 8px 0;">{rows}</table>'


def _message_html(message: str) -> tuple[str, str]:
    """The template's message as (before the sign-in details, after the button). Paragraphs as
    they are; a numbered list (optionally under a one-line heading) as numbered steps. Anything
    after the steps — "Didn't expect this email? ..." — goes below the button, as small print."""
    blocks = [b for b in re.split(r"\n\s*\n", message.strip()) if b.strip()]
    parts: list[tuple[str, bool]] = []  # (html, is_steps)
    for block in blocks:
        lines = [line for line in block.strip().split("\n") if line.strip()]
        heading = None
        if len(lines) > 1 and not _STEP.match(lines[0]) and all(_STEP.match(line) for line in lines[1:]):
            heading, lines = lines[0].strip(), lines[1:]
        if lines and all(_STEP.match(line) for line in lines):
            parts.append((_steps(heading, [_STEP.match(line).groups() for line in lines]), True))
        else:
            parts.append((block, False))
    last_steps = max((i for i, (_, steps) in enumerate(parts) if steps), default=None)
    before, after = [], []
    for i, (part, steps) in enumerate(parts):
        if steps:
            before.append(part)
        elif last_steps is not None and i > last_steps:
            after.append(_paragraph(part, muted=True))
        else:
            before.append(_paragraph(part))
    return "".join(before), "".join(after)


def _html(message: str, values: dict[str, str], microsoft: bool) -> str:
    e = {k: html.escape(v) for k, v in values.items()}
    body, small_print = _message_html(message)
    sign_in = f'<span style="font-size:15px;font-weight:700;color:{_INK};">{e["email"]}</span>'
    if values["email"] == SHARED_SIGN_IN_EMAIL:
        sign_in += f'<div style="font-size:12px;line-height:18px;color:{_MUTED};margin-top:2px;">The address this email came to.</div>'
    if microsoft:
        # Which account to use is all they need; the steps and the button say the rest.
        details = [("Microsoft work account", sign_in)]
        button = "Open Travora"
        preheader = "Your Travora account is ready. Sign in with your Microsoft work account."
    else:
        details = [
            ("Sign-in email", sign_in),
            (
                "Temporary password",
                f'<span style="display:inline-block;padding:6px 12px;border:1px dashed {_BRAND};border-radius:8px;'
                f"background:#ffffff;font-family:'SFMono-Regular',Consolas,'Courier New',monospace;font-size:17px;"
                f'font-weight:700;letter-spacing:1px;color:{_INK};">{e["temporary_password"]}</span>',
            ),
        ]
        button = "Sign in to Travora"
        preheader = "Your Travora account is ready. Sign in with your work email and the temporary password inside."
    for label, key in (("Role", "role"), ("Department", "department"), ("Reports to", "manager")):
        if e[key]:
            details.append((label, f'<span style="font-size:14px;color:{_INK};">{e[key]}</span>'))
    detail_rows = "".join(
        f"""<tr><td style="padding:{'0' if i == 0 else '14px'} 0 0 0;">
            <div style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;color:{_MUTED};margin-bottom:4px;">{label}</div>
            {value}
          </td></tr>"""
        for i, (label, value) in enumerate(details)
    )
    heading = f"Welcome aboard, {e['first_name']}" if e["first_name"] else "Welcome aboard"
    company = e["company_name"]
    sender = f"Sent by {company} through Travora." if company else "Sent by Travora."
    small_print_row = (
        f'<tr><td align="center" style="padding:14px 32px 0 32px;text-align:center;">{small_print}</td></tr>'
        if small_print
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>{heading}</title>
</head>
<body style="margin:0;padding:0;background:#eef2f0;font-family:{_FONT};-webkit-text-size-adjust:100%;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:#eef2f0;">{preheader}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#eef2f0;">
<tr><td align="center" style="padding:32px 12px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid {_LINE};">
    <tr><td bgcolor="{_BRAND}" style="background:{_BRAND};background-image:linear-gradient(135deg,{_BRAND} 0%,{_BRAND_DARK} 100%);padding:22px 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
        <td style="font-size:20px;line-height:26px;font-weight:800;color:#ffffff;letter-spacing:-0.3px;">Travora</td>
        <td align="right" style="font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.8px;text-transform:uppercase;color:#cfe5da;">{company}</td>
      </tr></table>
    </td></tr>
    <tr><td style="padding:30px 32px 8px 32px;">
      <div style="display:inline-block;padding:4px 10px;border-radius:999px;background:{_BRAND_TINT};color:{_BRAND};font-size:11px;line-height:16px;font-weight:700;letter-spacing:0.5px;text-transform:uppercase;">Your account is ready</div>
      <h1 style="margin:14px 0 18px 0;font-size:26px;line-height:33px;font-weight:800;color:{_INK};letter-spacing:-0.4px;">{heading}</h1>
      {body}
    </td></tr>
    <tr><td style="padding:4px 32px 8px 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f4faf7;border:1px solid #cfe5da;border-radius:12px;">
        <tr><td style="padding:18px 20px 20px 20px;">
          <div style="font-size:12px;line-height:16px;font-weight:800;letter-spacing:0.8px;text-transform:uppercase;color:{_BRAND};margin-bottom:14px;">Your sign-in details</div>
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{detail_rows}</table>
        </td></tr>
      </table>
    </td></tr>
    <tr><td align="center" style="padding:22px 32px 6px 32px;">
      <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
        <td bgcolor="{_BRAND}" style="border-radius:10px;background:{_BRAND};">
          <a href="{e["login_link"]}" style="display:inline-block;padding:14px 34px;font-size:15px;line-height:20px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:10px;">{button} &rarr;</a>
        </td>
      </tr></table>
      <div style="font-size:12px;line-height:18px;color:{_MUTED};margin-top:14px;">Button not working? Paste this link into your browser:<br>
        <a href="{e["login_link"]}" style="color:{_BRAND};text-decoration:underline;word-break:break-all;">{e["login_link"]}</a>
      </div>
    </td></tr>
    {small_print_row}
    <tr><td style="padding:24px 32px 0 32px;"></td></tr>
    <tr><td style="padding:18px 32px;background:{_SOFT};border-top:1px solid {_LINE};font-size:12px;line-height:18px;color:{_MUTED};text-align:center;">
      {sender}<br>This is an automatic email; replies to it aren't read.
    </td></tr>
  </table>
</td></tr>
</table>
</body>
</html>"""


async def _build(values: dict[str, str], db: AsyncSession) -> tuple[str, str, str]:
    """(subject, text, html) from the editable template and `values`. Without a first name (the
    shared email) the name placeholders are taken out with their comma (_without_names)."""
    template = (
        await db.execute(select(NotificationTemplate).where(NotificationTemplate.template_key == TEMPLATE_KEY))
    ).scalar_one_or_none()
    microsoft = microsoft_configured()
    default_body = _DEFAULT_BODY_MICROSOFT if microsoft else _DEFAULT_BODY_PASSWORD
    subject_template = template.subject if template and template.subject else _DEFAULT_SUBJECT
    body_template = template.body_text if template and template.body_text else default_body
    if not values["first_name"]:
        subject_template, body_template = _without_names(subject_template), _without_names(body_template)
    subject = _render(subject_template, values)
    message = _render(body_template, values)
    if microsoft:
        details = [f"Microsoft work account: {values['email']}"]
    else:
        details = [f"Sign-in email: {values['email']}", f"Temporary password: {values['temporary_password']}"]
    if values["role"]:
        details.append(f"Role: {values['role']}")
    if values["department"]:
        details.append(f"Department: {values['department']}")
    if values["manager"]:
        details.append(f"Reports to: {values['manager']}")
    link_label = "Open Travora" if microsoft else "Sign in"
    text = f"{message}\n\n" + "\n".join(details) + f"\n\n{link_label}: {values['login_link']}"
    return subject, text, _html(message, values, microsoft)


async def send_welcome_email(user: User, db: AsyncSession) -> bool:
    """Sends the welcome email and records when. Returns whether it went out. Doesn't commit."""
    subject, text, body_html = await _build(await _values(user, db), db)
    try:
        sent = await send_email_async(user.email, subject, text, body_html)
    except Exception:  # noqa: BLE001 — a failed email must never undo adding the person
        sent = False
    if sent:
        user.welcome_email_sent_at = now_ist()
    return bool(sent)


async def _shared_values(db: AsyncSession) -> dict[str, str]:
    """The same for everyone: no name, address, role, department or manager."""
    profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    return {
        "name": "",
        "first_name": "",
        "email": SHARED_SIGN_IN_EMAIL,
        "temporary_password": TEMPORARY_PASSWORD,
        "role": "",
        "department": "",
        "manager": "",
        "company_name": (profile.company_name if profile else "") or "",
        "login_link": _login_link(),
    }


async def send_shared_welcome_email(
    *, to_email: str, users: list[User], db: AsyncSession
) -> tuple[list[User], list[User]]:
    """One welcome email to `to_email` (the admin sending it) with `users` in Bcc, BCC_BATCH people
    per email with a short pause between (settings.email_send_delay_seconds). Records when each
    person's went out. Returns (sent, failed). Doesn't commit."""
    subject, text, body_html = await _build(await _shared_values(db), db)
    sent: list[User] = []
    failed: list[User] = []
    batches = [users[i : i + BCC_BATCH] for i in range(0, len(users), BCC_BATCH)]
    for index, batch in enumerate(batches):
        try:
            ok = await send_email_async(to_email, subject, text, body_html, bcc=[u.email for u in batch])
        except Exception:  # noqa: BLE001 — that batch is reported as not sent; the rest still go
            ok = False
        if ok:
            stamp = now_ist()
            for user in batch:
                user.welcome_email_sent_at = stamp
            sent.extend(batch)
        else:
            failed.extend(batch)
        if index < len(batches) - 1:
            await asyncio.sleep(settings.email_send_delay_seconds)
    return sent, failed


async def send_welcome_emails_later(user_ids: list[int]) -> None:
    """Background job after a CSV import: emails each person one at a time, with a short pause
    (settings.email_send_delay_seconds) after each — mail servers like Gmail cut the connection
    when a burst of emails arrives at once. Each send uses its own database session (the
    request's has closed by now); one failing never stops the rest."""
    from app.core.database import AsyncSessionLocal

    for index, user_id in enumerate(user_ids):
        try:
            async with AsyncSessionLocal() as db:
                user = await db.get(User, user_id)
                if user is None or not user.is_active or not user.must_change_password or user.last_login_at:
                    continue
                if await send_welcome_email(user, db):
                    await db.commit()
        except Exception:  # noqa: BLE001 — that person's profile shows the email wasn't sent
            pass
        if index < len(user_ids) - 1:
            await asyncio.sleep(settings.email_send_delay_seconds)
