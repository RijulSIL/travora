"""Conversations between the admins and the travel agents about a trip's tickets.

- travel_admin_links: each admin's private, no-sign-in link to a trip's conversations.
- travel_agent_messages: the messages (text, ticket options the agent offers, an admin's choice),
  one conversation per trip per agent (mode FLIGHT / TRAIN, or ALL for a pre-split link).
- travel_agent_message_files: files sent with a message.

New tables only; nothing existing changes, so this rolls back cleanly.

Revision ID: d5e2b8f4a7c3
Revises: c7f1d3b8e2a4
Create Date: 2026-12-01
"""

import sqlalchemy as sa

from alembic import op

revision = "d5e2b8f4a7c3"
down_revision = "c7f1d3b8e2a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "travel_admin_links",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("travel_request_id", sa.Integer(), sa.ForeignKey("travel_requests.id"), nullable=False, index=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("token", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("travel_request_id", "user_id", name="uq_travel_admin_links_request_user"),
    )
    op.create_table(
        "travel_agent_messages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("travel_request_id", sa.Integer(), sa.ForeignKey("travel_requests.id"), nullable=False, index=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("sender", sa.String(16), nullable=False),
        sa.Column("sender_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("sender_email", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="MESSAGE"),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("leg_sequence", sa.Integer(), nullable=True),
        sa.Column("options", sa.JSON(), nullable=True),
        sa.Column("reply_to_id", sa.Integer(), sa.ForeignKey("travel_agent_messages.id"), nullable=True),
        sa.Column("option_index", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "travel_agent_message_files",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "message_id", sa.Integer(), sa.ForeignKey("travel_agent_messages.id"), nullable=False, index=True
        ),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("travel_agent_message_files")
    op.drop_table("travel_agent_messages")
    op.drop_table("travel_admin_links")
