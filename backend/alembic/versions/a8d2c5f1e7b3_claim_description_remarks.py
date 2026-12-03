"""A description and remarks on General Reimbursement claims, given on the Submit step.

- claim_drafts.description: what the reimbursement is for (required to submit a General claim).
- claim_drafts.remarks: anything else the approvers should know (optional).

Two new nullable columns; existing claims are untouched (NULL), so this rolls back cleanly.

Revision ID: a8d2c5f1e7b3
Revises: f3c7a2d9e1b4
Create Date: 2026-12-03
"""

import sqlalchemy as sa

from alembic import op

revision = "a8d2c5f1e7b3"
down_revision = "f3c7a2d9e1b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claim_drafts", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("claim_drafts", sa.Column("remarks", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("claim_drafts", "remarks")
    op.drop_column("claim_drafts", "description")
