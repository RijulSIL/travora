"""Trip changes, after approval: the tickets to cancel or reschedule (asked for on 14/12/2026)

Once a change to a trip is approved it's made to the trip, and every ticket it affects becomes a
task for whoever booked it — the flight / train agent, the Travel Desk (buses), or the traveller
for a leg they booked themselves:

- travel_ticket_tasks: one per old ticket — CANCEL (a removed leg, or one whose mode or booker
  changed) or RESCHEDULE (a leg moved to another date or route, or a different choice of travel).
  OPEN until it's done with the charges (₹0 allowed) and, for a reschedule, the new ticket, which
  takes the old one's place on the leg; `old_leg` keeps the leg and its ticket as they were. VOID
  when the trip goes before it's done.
- travel_trips.cancellation_charges: what cancelling or rescheduling the leg's ticket cost.

Additive only: a new table and a new nullable column.

Revision ID: f2c7a9e4b1d6
Revises: d4a7c2e9f1b3
Create Date: 2026-12-15
"""

import sqlalchemy as sa

from alembic import op

revision = "f2c7a9e4b1d6"
down_revision = "d4a7c2e9f1b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "travel_ticket_tasks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "travel_request_id",
            sa.Integer(),
            sa.ForeignKey("travel_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "change_id",
            sa.Integer(),
            sa.ForeignKey("travel_request_changes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("leg_sequence", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("booker", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="OPEN"),
        sa.Column(
            "ticket_id",
            sa.Integer(),
            sa.ForeignKey("travel_request_tickets.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("travel_trip_id", sa.Integer(), sa.ForeignKey("travel_trips.id", ondelete="SET NULL"), nullable=True),
        sa.Column("old_leg", sa.JSON(), nullable=False),
        sa.Column("new_leg", sa.JSON(), nullable=True),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("charges", sa.Numeric(12, 2), nullable=True),
        sa.Column("receipt_path", sa.String(512), nullable=True),
        sa.Column("receipt_filename", sa.String(255), nullable=True),
        sa.Column("receipt_content_type", sa.String(128), nullable=True),
        sa.Column("invoice_id", sa.Integer(), sa.ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True),
        sa.Column("done_at", sa.DateTime(), nullable=True),
        sa.Column("done_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("done_by_agent_email", sa.String(255), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_travel_ticket_tasks_travel_request_id", "travel_ticket_tasks", ["travel_request_id"])
    op.create_index("ix_travel_ticket_tasks_change_id", "travel_ticket_tasks", ["change_id"])
    op.create_index("ix_travel_ticket_tasks_status", "travel_ticket_tasks", ["status"])
    op.add_column("travel_trips", sa.Column("cancellation_charges", sa.Numeric(12, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("travel_trips", "cancellation_charges")
    # Its indexes go with it (MySQL won't drop one a foreign key uses on its own).
    op.drop_table("travel_ticket_tasks")
