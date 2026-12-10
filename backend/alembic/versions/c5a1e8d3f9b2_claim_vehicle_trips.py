"""Own vehicle trips on claims (claim_vehicle_trips)

Trips in the employee's own car or two-wheeler, claimed by the km on a travel or general claim,
paid at their level's per-km rate in the policy version in effect on the day.

Revision ID: c5a1e8d3f9b2
Revises: b8e4c2f7a1d3
Create Date: 2026-12-10
"""

import sqlalchemy as sa

from alembic import op

revision = "c5a1e8d3f9b2"
down_revision = "b8e4c2f7a1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "claim_vehicle_trips",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "claim_id",
            sa.Integer(),
            sa.ForeignKey("claim_drafts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("travel_date", sa.Date(), nullable=False),
        sa.Column("from_place", sa.String(255), nullable=False),
        sa.Column("to_place", sa.String(255), nullable=False),
        sa.Column("distance_km", sa.Numeric(10, 2), nullable=False),
        sa.Column("vehicle_type", sa.String(16), nullable=False),
        sa.Column("rate_per_km", sa.Numeric(10, 2), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_claim_vehicle_trips_claim_id", "claim_vehicle_trips", ["claim_id"])


def downgrade() -> None:
    op.drop_index("ix_claim_vehicle_trips_claim_id", table_name="claim_vehicle_trips")
    op.drop_table("claim_vehicle_trips")
