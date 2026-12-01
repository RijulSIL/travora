"""advance_config: the switch for advances on Admin -> Company Profile (models.AdvanceConfig).
No row is added — no row means advances are on, as they are today, until an admin turns them off.

Revision ID: a4d8e2f6c1b9
Revises: e6b1c9d4a2f7
Create Date: 2026-11-30
"""

import sqlalchemy as sa

from alembic import op

revision = "a4d8e2f6c1b9"
down_revision = "e6b1c9d4a2f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "advance_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("advance_config")
