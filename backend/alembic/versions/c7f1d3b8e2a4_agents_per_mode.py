"""Travel agents per mode: a flight agent and a train agent (bus legs are booked on the Travel
Desk, with no agent).

- company_profile gets flight_agent_email and train_agent_email, both starting as the current
  travel_agent_email so nothing changes on deploy until an admin sets them apart.
- travel_agent_links: a booking link per request per agent (mode FLIGHT / TRAIN), so a trip that
  flies out and comes back by train sends each agent only their legs. A link already emailed to the
  agent before this is kept as mode ALL (covering every leg), so it still works.

Expand only: travel_requests.agent_token / agent_sent_at / agent_sent_by_user_id and
company_profile.travel_agent_email are left in place (no longer used) so this release can be rolled
back; a later migration can drop them.

Revision ID: c7f1d3b8e2a4
Revises: a4d8e2f6c1b9
Create Date: 2026-12-01
"""

import sqlalchemy as sa

from alembic import op

revision = "c7f1d3b8e2a4"
down_revision = "a4d8e2f6c1b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("company_profile", sa.Column("flight_agent_email", sa.String(255), nullable=True))
    op.add_column("company_profile", sa.Column("train_agent_email", sa.String(255), nullable=True))
    op.execute(
        "UPDATE company_profile SET flight_agent_email = travel_agent_email, train_agent_email = travel_agent_email "
        "WHERE travel_agent_email IS NOT NULL AND TRIM(travel_agent_email) <> ''"
    )

    op.create_table(
        "travel_agent_links",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("travel_request_id", sa.Integer(), sa.ForeignKey("travel_requests.id"), nullable=False, index=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("token", sa.String(64), nullable=False, unique=True),
        sa.Column("agent_email", sa.String(255), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.UniqueConstraint("travel_request_id", "mode", name="uq_travel_agent_links_request_mode"),
    )
    op.execute(
        "INSERT INTO travel_agent_links (travel_request_id, mode, token, agent_email, sent_at, sent_by_user_id) "
        "SELECT r.id, 'ALL', r.agent_token, (SELECT p.travel_agent_email FROM company_profile p ORDER BY p.id LIMIT 1), "
        "COALESCE(r.agent_sent_at, NOW()), r.agent_sent_by_user_id "
        "FROM travel_requests r WHERE r.agent_token IS NOT NULL"
    )


def downgrade() -> None:
    # The old columns were never removed, so the previous release reads them again; links sent
    # after this upgrade aren't copied back.
    op.drop_table("travel_agent_links")
    op.drop_column("company_profile", "train_agent_email")
    op.drop_column("company_profile", "flight_agent_email")
