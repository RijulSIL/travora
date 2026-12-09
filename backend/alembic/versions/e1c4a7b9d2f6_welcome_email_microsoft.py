# ruff: noqa: E501 — the template text below keeps its own line breaks.
"""Welcome email: sign in with Microsoft (asked for on 09/12/2026)

The "user_welcome" template's first-sign-in steps now say to sign in with Microsoft instead of the
temporary password and the emailed code, but only where the template still has its standard text
(as a1c5e9b3d7f2 left it); an edited template is left alone. The sign-in details under the message
come from the code (welcome_service), not the template.

Revision ID: e1c4a7b9d2f6
Revises: d8b3f6a1c4e9
Create Date: 2026-12-09
"""

import sqlalchemy as sa

from alembic import op

revision = "e1c4a7b9d2f6"
down_revision = "d8b3f6a1c4e9"
branch_labels = None
depends_on = None

PASSWORD_BODY = """Hi {{first_name}},

Your Travora account is ready. Travora is where you raise travel requests, claim expenses and follow them through approval and payment.

Your first sign-in
1. Sign in with your email and the temporary password below.
2. Enter the code we email you.
3. Set your own password. The temporary one stops working after that.
4. Add your meal preference and ID for travel, then take a 2-minute tour of Travora.

Didn't expect this email? Contact your HR or IT team."""

MICROSOFT_BODY = """Hi {{first_name}},

Your Travora account is ready. Travora is where you raise travel requests, claim expenses and follow them through approval and payment.

Your first sign-in
1. Open Travora and click Sign in with Microsoft.
2. Pick your Microsoft work account. There's no password to set or remember.
3. Add your meal preference and ID for travel, then take a 2-minute tour of Travora.

Didn't expect this email? Contact your HR or IT team."""


def _swap_welcome_body(conn, old: str, new: str) -> None:
    row = conn.execute(sa.text("SELECT id, body_text FROM notification_templates WHERE template_key = 'user_welcome'")).first()
    if row is not None and (row.body_text or "").replace("\r\n", "\n").strip() == old:
        conn.execute(sa.text("UPDATE notification_templates SET body_text = :body WHERE id = :id"), {"body": new, "id": row.id})


def upgrade() -> None:
    _swap_welcome_body(op.get_bind(), PASSWORD_BODY, MICROSOFT_BODY)


def downgrade() -> None:
    _swap_welcome_body(op.get_bind(), MICROSOFT_BODY, PASSWORD_BODY)
