"""Sign in with Microsoft (asked for on 09/12/2026)

- users.microsoft_oid: the person's Microsoft (Entra ID) object ID, saved at their first Microsoft
  sign-in. Unique; empty for everyone until then.

Revision ID: d8b3f6a1c4e9
Revises: c5f1a8d3e7b2
Create Date: 2026-12-09
"""

import sqlalchemy as sa

from alembic import op

revision = "d8b3f6a1c4e9"
down_revision = "c5f1a8d3e7b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("microsoft_oid", sa.String(length=64), nullable=True))
    op.create_index("ix_users_microsoft_oid", "users", ["microsoft_oid"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_users_microsoft_oid", table_name="users")
    op.drop_column("users", "microsoft_oid")
