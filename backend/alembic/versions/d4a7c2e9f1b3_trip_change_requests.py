"""Trip change requests and their approval (asked for on 14/12/2026)

A traveller can ask to change an approved or booked trip: remove a leg, add one, or change one
(its date, cities or mode, or who books it). The change goes through the travel requests' approval
route; the trip itself stays as it is until the change is approved.

- travel_request_changes: one row per change asked for. change_number counts a trip's changes
  (1, 2, ...). `legs` is the trip as the traveller wants it; `diff` what that does to each leg
  (kept, changed, removed, added), worked out when they asked and kept as it was, with the old
  leg's ticket. status: PENDING (on the approval route), PENDING_EXCEPTION (on the travel
  exception route: a new flight for someone whose level needs air travel approved), APPROVED,
  REJECTED, WITHDRAWN (by the traveller) or CANCELLED (the trip was cancelled first).
- travel_change_approval_stages: a change's approval steps, the same shape as a trip's
  (travel_request_approval_stages).
- exception_requests.travel_change_id: set when the exception was raised by a change, not by
  the trip itself — deciding it decides the change and never touches the trip.

Revision ID: d4a7c2e9f1b3
Revises: b7e3d1a9c5f2
Create Date: 2026-12-14
"""

import sqlalchemy as sa

from alembic import op

revision = "d4a7c2e9f1b3"
down_revision = "b7e3d1a9c5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "travel_request_changes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "travel_request_id",
            sa.Integer(),
            sa.ForeignKey("travel_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("change_number", sa.Integer(), nullable=False),
        sa.Column("employee_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("requested_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("legs", sa.JSON(), nullable=False),
        sa.Column("diff", sa.JSON(), nullable=False),
        sa.Column("days_before_travel", sa.Integer(), nullable=True),
        sa.Column("current_approval_stage", sa.Integer(), nullable=True),
        sa.Column("approval_route", sa.String(32), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("decided_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("applied_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("travel_request_id", "change_number", name="uq_travel_request_changes_number"),
    )
    op.create_index("ix_travel_request_changes_travel_request_id", "travel_request_changes", ["travel_request_id"])
    op.create_index("ix_travel_request_changes_employee_user_id", "travel_request_changes", ["employee_user_id"])
    op.create_index("ix_travel_request_changes_status", "travel_request_changes", ["status"])

    op.create_table(
        "travel_change_approval_stages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "change_id",
            sa.Integer(),
            sa.ForeignKey("travel_request_changes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stage_number", sa.Integer(), nullable=False),
        sa.Column("stage_label", sa.String(128), nullable=False),
        sa.Column("required_role", sa.String(64), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="NOT_STARTED"),
        sa.Column("sla_deadline_at", sa.DateTime(), nullable=True),
        sa.Column("last_notified_at", sa.DateTime(), nullable=True),
        sa.Column("sla_breached_at", sa.DateTime(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("decided_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
    )
    op.create_index("ix_travel_change_approval_stages_change_id", "travel_change_approval_stages", ["change_id"])
    op.create_index(
        "ix_travel_change_approval_stages_required_role", "travel_change_approval_stages", ["required_role"]
    )

    op.add_column("exception_requests", sa.Column("travel_change_id", sa.Integer(), nullable=True))
    # The index first, so the foreign key uses it (MySQL would add one of its own otherwise).
    op.create_index("ix_exception_requests_travel_change_id", "exception_requests", ["travel_change_id"])
    op.create_foreign_key(
        "fk_exception_requests_travel_change_id",
        "exception_requests",
        "travel_request_changes",
        ["travel_change_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_exception_requests_travel_change_id", "exception_requests", type_="foreignkey")
    op.drop_index("ix_exception_requests_travel_change_id", table_name="exception_requests")
    op.drop_column("exception_requests", "travel_change_id")
    op.drop_table("travel_change_approval_stages")
    op.drop_table("travel_request_changes")
