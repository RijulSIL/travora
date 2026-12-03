"""Agent messages an admin sends on to the traveller, and the traveller's reply.

- travel_traveller_shares: one row per agent message an admin sent to the trip's employee (with an
  optional note), the employee's one reply (text and/or the option they'd prefer) — seen only by
  the admins — and, when an admin passed that reply on to the agent, the message it went as.

A new table only; nothing existing changes, so this rolls back cleanly.

Revision ID: e9b3f6a1c4d8
Revises: d5e2b8f4a7c3
Create Date: 2026-12-02
"""

import sqlalchemy as sa

from alembic import op

revision = "e9b3f6a1c4d8"
down_revision = "d5e2b8f4a7c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "travel_traveller_shares",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("travel_request_id", sa.Integer(), sa.ForeignKey("travel_requests.id"), nullable=False, index=True),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("travel_agent_messages.id"), nullable=False),
        sa.Column("shared_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("reply_body", sa.Text(), nullable=True),
        sa.Column("reply_option_index", sa.Integer(), nullable=True),
        sa.Column("replied_at", sa.DateTime(), nullable=True),
        sa.Column(
            "forwarded_message_id", sa.Integer(), sa.ForeignKey("travel_agent_messages.id"), nullable=True
        ),
        sa.UniqueConstraint("message_id", name="uq_travel_traveller_shares_message"),
    )


def downgrade() -> None:
    op.drop_table("travel_traveller_shares")
