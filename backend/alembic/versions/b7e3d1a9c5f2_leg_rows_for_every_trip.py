"""Leg rows for every trip, and who books each leg (asked for on 14/12/2026)

Who books the tickets — the company (travel agent / Travel Desk) or the employee — is now chosen
per leg, and a traveller will be able to ask for changes to an approved trip's legs. Both need
every leg to be a row of its own, so:

- travel_request_legs.booked_by: COMPANY or SELF for that leg. Multi-city legs take their trip's.
- One-way and round trips get their legs as rows too (before, only multi-city trips had rows and
  the others' legs were worked out from the trip's from/to/dates): leg 1 from → to on the travel
  date and, for a round trip with a return date, leg 2 to → from on the return date — the same
  numbers their tickets already use. The trip's own from/to/date columns stay as they are.
  Leftover leg rows on a trip that isn't multi-city were never read, and are removed first.
- travel_requests.next_leg_seq: the number the next new leg gets. Leg numbers are never reused,
  because tickets, choices of travel and agent messages refer to a leg by its number.
- travel_requests.booked_by now also holds MIXED (some legs each way); nothing to change for it.

Revision ID: b7e3d1a9c5f2
Revises: e2b6d4a9c7f1
Create Date: 2026-12-14
"""

import sqlalchemy as sa

from alembic import op

revision = "b7e3d1a9c5f2"
down_revision = "e2b6d4a9c7f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "travel_request_legs",
        sa.Column("booked_by", sa.String(16), nullable=False, server_default="COMPANY"),
    )
    op.add_column(
        "travel_requests",
        sa.Column("next_leg_seq", sa.Integer(), nullable=False, server_default="1"),
    )
    op.execute(
        "DELETE l FROM travel_request_legs l JOIN travel_requests r ON r.id = l.travel_request_id "
        "WHERE r.trip_type <> 'MULTI_CITY'"
    )
    op.execute(
        "UPDATE travel_request_legs l JOIN travel_requests r ON r.id = l.travel_request_id "
        "SET l.booked_by = r.booked_by"
    )
    # Onward (or only) leg of every one-way and round trip.
    op.execute(
        "INSERT INTO travel_request_legs "
        "(travel_request_id, leg_sequence, travel_mode, from_city, to_city, travel_date, preferred_time, "
        "booked_by, created_at) "
        "SELECT r.id, 1, r.travel_mode, r.from_city, r.to_city, r.travel_date, NULL, r.booked_by, r.requested_at "
        "FROM travel_requests r "
        "WHERE r.trip_type <> 'MULTI_CITY' AND r.from_city IS NOT NULL AND r.to_city IS NOT NULL "
        "AND r.travel_date IS NOT NULL"
    )
    # Return leg of every round trip that has a return date.
    op.execute(
        "INSERT INTO travel_request_legs "
        "(travel_request_id, leg_sequence, travel_mode, from_city, to_city, travel_date, preferred_time, "
        "booked_by, created_at) "
        "SELECT r.id, 2, r.travel_mode, r.to_city, r.from_city, r.return_date, NULL, r.booked_by, r.requested_at "
        "FROM travel_requests r "
        "WHERE r.trip_type = 'ROUND_TRIP' AND r.return_date IS NOT NULL AND r.from_city IS NOT NULL "
        "AND r.to_city IS NOT NULL AND r.travel_date IS NOT NULL"
    )
    # Past every leg and every ticket the trip has (a ticket's leg number is never handed out again).
    op.execute(
        "UPDATE travel_requests r SET r.next_leg_seq = 1 + GREATEST("
        "(SELECT COALESCE(MAX(l.leg_sequence), 0) FROM travel_request_legs l WHERE l.travel_request_id = r.id), "
        "(SELECT COALESCE(MAX(t.leg_sequence), 0) FROM travel_request_tickets t WHERE t.travel_request_id = r.id))"
    )


def downgrade() -> None:
    # One-way and round trips go back to having no leg rows (their legs come from the trip's columns).
    op.execute(
        "DELETE l FROM travel_request_legs l JOIN travel_requests r ON r.id = l.travel_request_id "
        "WHERE r.trip_type <> 'MULTI_CITY'"
    )
    op.drop_column("travel_requests", "next_leg_seq")
    op.drop_column("travel_request_legs", "booked_by")
