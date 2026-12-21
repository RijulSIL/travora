"""Indexes for the lookups that run on every page (asked for on 21/12/2026)

The sidebar counts, approval queues, notification bell and Audit Logs filter or sort on columns
that had no index:

- claim_drafts (status, current_approval_stage): claims waiting at a step.
- exception_requests.status and relocation_requests.status: what's still pending.
- audit_logs.timestamp: Audit Logs newest first.
- notifications (user_id, is_read): one person's unread notifications.

Additive only, nothing changes in the data. An index that already exists (same name) is skipped,
so the migration is safe to run on a database that has some of them.

Revision ID: d8f2b6c4e1a9
Revises: b3d9e1f5a7c2
Create Date: 2026-12-21
"""

import sqlalchemy as sa

from alembic import op

revision = "d8f2b6c4e1a9"
down_revision = "b3d9e1f5a7c2"
branch_labels = None
depends_on = None

INDEXES = [
    ("ix_claim_drafts_status_stage", "claim_drafts", ["status", "current_approval_stage"]),
    ("ix_exception_requests_status", "exception_requests", ["status"]),
    ("ix_relocation_requests_status", "relocation_requests", ["status"]),
    ("ix_audit_logs_timestamp", "audit_logs", ["timestamp"]),
    ("ix_notifications_user_read", "notifications", ["user_id", "is_read"]),
]


def _existing(table: str) -> set[str]:
    return {ix["name"] for ix in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    for name, table, columns in INDEXES:
        if name not in _existing(table):
            op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _columns in reversed(INDEXES):
        if name in _existing(table):
            op.drop_index(name, table_name=table)
