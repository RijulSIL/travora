"""city_group_tiers.is_removed — a city group an admin removed.

Removing a group ends its cities today and deletes its caps from policies that haven't started.
If nothing else still names the group (old city entries, caps in a policy already in effect or
archived, claims), its row is deleted outright; otherwise it stays with is_removed = true, hidden
everywhere, so those older records keep reading as they did.

A new column defaulting to false: every existing group stays as it is, so this rolls back cleanly.

Revision ID: c1f5a8e3d2b7
Revises: b4e1d7a3c9f2
Create Date: 2026-12-07
"""

import sqlalchemy as sa

from alembic import op

revision = "c1f5a8e3d2b7"
down_revision = "b4e1d7a3c9f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "city_group_tiers",
        sa.Column("is_removed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("city_group_tiers", "is_removed")
