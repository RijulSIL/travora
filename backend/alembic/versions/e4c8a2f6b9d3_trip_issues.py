"""Trip issues: a traveller reports a problem with a trip that's under way or over (21/12/2026)

One new table, trip_issues: what the traveller wrote, where it stands (OPEN with IT Admin,
REOPENED for one change, CHANGE_REQUESTED once that change is sent, CLOSED with a reply), who
handled it and the change it led to. Nothing existing changes. The table is only created when it
isn't there yet, so a rerun is harmless.

Revision ID: e4c8a2f6b9d3
Revises: d8f2b6c4e1a9
Create Date: 2026-12-21
"""

import sqlalchemy as sa

from alembic import op

revision = "e4c8a2f6b9d3"
down_revision = "d8f2b6c4e1a9"
branch_labels = None
depends_on = None

TABLE = "trip_issues"


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "travel_request_id",
            sa.Integer(),
            sa.ForeignKey("travel_requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("raised_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="OPEN"),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column("handled_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.Column(
            "change_id",
            sa.Integer(),
            sa.ForeignKey("travel_request_changes.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_trip_issues_travel_request_id", TABLE, ["travel_request_id"])
    op.create_index("ix_trip_issues_status", TABLE, ["status"])


def downgrade() -> None:
    if TABLE not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.drop_table(TABLE)  # its indexes go with it (MySQL won't drop one a foreign key uses first)
