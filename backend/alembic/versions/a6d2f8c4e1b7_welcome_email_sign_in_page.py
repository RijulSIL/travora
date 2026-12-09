# ruff: noqa: E501 — the template text below keeps its own line breaks.
"""Welcome email: Open Travora, then Sign in with Microsoft (asked for on 09/12/2026)

Travora signs people in by itself only when they come from Simon Connect; anyone else opening it
gets the landing page, so the welcome email's button now opens the sign-in page and its first step
says to click Sign in with Microsoft there. Only where the "user_welcome" template still has the
text f3a9c2e5b8d1 gave it; an edited template is left alone.

Revision ID: a6d2f8c4e1b7
Revises: f3a9c2e5b8d1
Create Date: 2026-12-09
"""

import sqlalchemy as sa

from alembic import op

revision = "a6d2f8c4e1b7"
down_revision = "f3a9c2e5b8d1"
branch_labels = None
depends_on = None

OLD_BODY = """Hi {{first_name}},

Your Travora account is ready. Travora is where you raise travel requests, claim expenses and follow them through approval and payment.

Your first sign-in
1. Click Open Travora below.
2. If Microsoft asks, sign in with your work account. There's no separate Travora password.
3. Add your meal preference and ID for travel, then take a 2-minute tour of Travora.

Didn't expect this email? Contact your HR or IT team."""

NEW_BODY = """Hi {{first_name}},

Your Travora account is ready. Travora is where you raise travel requests, claim expenses and follow them through approval and payment.

Your first sign-in
1. Click Open Travora below, then Sign in with Microsoft.
2. If Microsoft asks, sign in with your work account. There's no separate Travora password.
3. Add your meal preference and ID for travel, then take a 2-minute tour of Travora.

Didn't expect this email? Contact your HR or IT team."""


def _swap_welcome_body(conn, old: str, new: str) -> None:
    row = conn.execute(sa.text("SELECT id, body_text FROM notification_templates WHERE template_key = 'user_welcome'")).first()
    if row is not None and (row.body_text or "").replace("\r\n", "\n").strip() == old:
        conn.execute(sa.text("UPDATE notification_templates SET body_text = :body WHERE id = :id"), {"body": new, "id": row.id})


def upgrade() -> None:
    _swap_welcome_body(op.get_bind(), OLD_BODY, NEW_BODY)


def downgrade() -> None:
    _swap_welcome_body(op.get_bind(), NEW_BODY, OLD_BODY)
