"""Claim and travel request numbers by employee (asked for on 15/12/2026)

New claims are numbered SIL-102-007 and new travel requests SIL-TR-102-007: the employee ID's
digits and that person's own running count (app/core/references.py). Anything numbered before
keeps its old number (CLM-2026-0044, TR-0011).

- reference_counters: the last number handed out, per kind (CLAIM / TRAVEL_REQUEST) and employee
  ID digits.
- travel_requests.reference: a trip's saved number (empty on trips raised before, which keep
  showing TR-0011 from their id). Claims already save theirs in claim_drafts.claim_reference.

Additive only: a new table and a new nullable column; nothing existing is renumbered.

Revision ID: b3d9e1f5a7c2
Revises: f2c7a9e4b1d6
Create Date: 2026-12-15
"""

import sqlalchemy as sa

from alembic import op

revision = "b3d9e1f5a7c2"
down_revision = "f2c7a9e4b1d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reference_counters",
        sa.Column("kind", sa.String(24), primary_key=True),
        sa.Column("owner", sa.String(64), primary_key=True),
        sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("travel_requests", sa.Column("reference", sa.String(80), nullable=True))
    op.create_unique_constraint("uq_travel_requests_reference", "travel_requests", ["reference"])


def downgrade() -> None:
    op.drop_constraint("uq_travel_requests_reference", "travel_requests", type_="unique")
    op.drop_column("travel_requests", "reference")
    op.drop_table("reference_counters")
