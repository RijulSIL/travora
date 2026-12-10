"""Invoice remarks: the employee's note on a bill, written on review (asked for on 10/12/2026)

Review now asks for just the total and the expense category; the employee can add a remark per
bill, which approvers and Finance see on the claim. Nullable, so existing bills are untouched.

Revision ID: b8e4c2f7a1d3
Revises: a6d2f8c4e1b7
Create Date: 2026-12-10
"""

import sqlalchemy as sa

from alembic import op

revision = "b8e4c2f7a1d3"
down_revision = "a6d2f8c4e1b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("remarks", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("invoices", "remarks")
