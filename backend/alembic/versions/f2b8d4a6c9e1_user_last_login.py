"""users.last_login_at — when someone last signed in.

"Waiting for first sign-in" in User management used to mean "still on the temporary password"
(must_change_password), so someone who signed in and left before setting their own password still
showed as never signed in and could be sent the welcome email again. Sign-ins are recorded from now
on (api/v1/auth.py).

People who signed in before this get a time from what their sign-ins left behind:
- a trusted device: made at every sign-in with the emailed code (created_at, IST);
- a refresh token: made at sign-in and renewed while they used the app; it expires
  refresh_token_expire_days after it was made (expires_at, UTC), which gives when it was made.
The later of the two is used — their last activity, close to when they last signed in. Nobody
else is touched.

Revision ID: f2b8d4a6c9e1
Revises: d7a4c2e9f1b5
Create Date: 2026-12-07
"""

from datetime import datetime, timedelta

import sqlalchemy as sa

from alembic import op

revision = "f2b8d4a6c9e1"
down_revision = "d7a4c2e9f1b5"
branch_labels = None
depends_on = None

IST_OFFSET = timedelta(hours=5, minutes=30)


def _as_datetime(value) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _refresh_days() -> int:
    try:
        from app.core.config import settings

        return int(settings.refresh_token_expire_days)
    except Exception:  # noqa: BLE001 — the app's default
        return 7


def last_sign_ins(device_rows, token_rows, refresh_days: int) -> dict[int, datetime]:
    """user_id -> their latest sign-in, from (user_id, latest trusted device created_at — IST) and
    (user_id, latest refresh token expires_at — UTC)."""
    latest: dict[int, datetime] = {}
    for user_id, created_at in device_rows:
        at = _as_datetime(created_at)
        if at is not None:
            latest[user_id] = max(latest.get(user_id, at), at)
    for user_id, expires_at in token_rows:
        at = _as_datetime(expires_at)
        if at is not None:
            at = at - timedelta(days=refresh_days) + IST_OFFSET
            latest[user_id] = max(latest.get(user_id, at), at)
    return latest


def upgrade() -> None:
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(), nullable=True))
    conn = op.get_bind()
    devices = conn.execute(sa.text("SELECT user_id, MAX(created_at) FROM trusted_devices GROUP BY user_id")).all()
    tokens = conn.execute(sa.text("SELECT user_id, MAX(expires_at) FROM refresh_tokens GROUP BY user_id")).all()
    for user_id, at in last_sign_ins(devices, tokens, _refresh_days()).items():
        conn.execute(
            sa.text("UPDATE users SET last_login_at = :at WHERE id = :id AND last_login_at IS NULL"),
            {"at": at.replace(microsecond=0), "id": user_id},
        )


def downgrade() -> None:
    op.drop_column("users", "last_login_at")
