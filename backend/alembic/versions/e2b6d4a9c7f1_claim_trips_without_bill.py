"""Trips without a bill on travel claims (claim_vehicle_trips reshaped)

The own vehicle trips table now also holds autos, cabs and public transport paid in cash: those
have the amount typed in and no km or rate, so distance_km and rate_per_km may be empty. Trips no
longer have a date of their own (the trip's dates say when).

Revision ID: e2b6d4a9c7f1
Revises: c5a1e8d3f9b2
Create Date: 2026-12-10
"""

import sqlalchemy as sa

from alembic import op

revision = "e2b6d4a9c7f1"
down_revision = "c5a1e8d3f9b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("claim_vehicle_trips", "travel_date")
    op.alter_column("claim_vehicle_trips", "distance_km", existing_type=sa.Numeric(10, 2), nullable=True)
    op.alter_column("claim_vehicle_trips", "rate_per_km", existing_type=sa.Numeric(10, 2), nullable=True)


def downgrade() -> None:
    # Cash rides have no km or rate, which the old table can't hold.
    op.execute("DELETE FROM claim_vehicle_trips WHERE distance_km IS NULL OR rate_per_km IS NULL")
    op.alter_column("claim_vehicle_trips", "rate_per_km", existing_type=sa.Numeric(10, 2), nullable=False)
    op.alter_column("claim_vehicle_trips", "distance_km", existing_type=sa.Numeric(10, 2), nullable=False)
    op.add_column("claim_vehicle_trips", sa.Column("travel_date", sa.Date(), nullable=True))
    op.execute(
        "UPDATE claim_vehicle_trips t JOIN claim_drafts c ON c.id = t.claim_id "
        "SET t.travel_date = COALESCE(c.departure_date, DATE(t.created_at))"
    )
    op.alter_column("claim_vehicle_trips", "travel_date", existing_type=sa.Date(), nullable=False)
