"""Switching a trip between company and self booking, both ways (asked for on 08/12/2026)

- request_admin_edits.switched_to_company: an IT admin's edit that switched a self-booked trip to
  company booking (switched_to_self is the other way).
- travel_agent_links.voided_at: when an agent's booking link was cancelled because the trip was
  switched to self booking. The link still opens, saying the booking is no longer valid; it stays
  cancelled even if the trip is later switched back to company booking, until the Travel Desk sends
  that agent a fresh one.

Links of trips already switched to self booking are marked cancelled now.

Revision ID: c5f1a8d3e7b2
Revises: a3e7c1f9b5d2
Create Date: 2026-12-08
"""

import sqlalchemy as sa

from alembic import op

revision = "c5f1a8d3e7b2"
down_revision = "a3e7c1f9b5d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "request_admin_edits",
        sa.Column("switched_to_company", sa.Boolean(), nullable=False, server_default="0"),
    )
    op.add_column("travel_agent_links", sa.Column("voided_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE travel_agent_links SET voided_at = NOW() WHERE voided_at IS NULL AND travel_request_id IN "
        "(SELECT id FROM travel_requests WHERE booked_by = 'SELF')"
    )


def downgrade() -> None:
    op.drop_column("travel_agent_links", "voided_at")
    op.drop_column("request_admin_edits", "switched_to_company")
