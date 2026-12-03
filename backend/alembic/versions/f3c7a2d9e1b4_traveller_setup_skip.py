"""The first-sign-in travel details screen (meal preference + ID) can be skipped.

- users.traveller_setup_skipped_at: when they chose "Skip for now"; the screen then doesn't stop
  them again, and they add the details on My profile whenever they like.

One new nullable column; existing rows are untouched (NULL = never skipped), so this rolls back
cleanly.

Revision ID: f3c7a2d9e1b4
Revises: e9b3f6a1c4d8
Create Date: 2026-12-03
"""

import sqlalchemy as sa

from alembic import op

revision = "f3c7a2d9e1b4"
down_revision = "e9b3f6a1c4d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("traveller_setup_skipped_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "traveller_setup_skipped_at")
