"""role permissions — give IT Admin the new "delete_travel_requests" permission

Deleting any travel request for good (travel_request_deletion_service). A saved Role permissions
config replaces each role's code defaults wholesale (a new permission never reaches a role an admin
has already customised — see permission_config_service), so IT Admin gets it here, as with
delete_claims (b4e1d7a3c9f2). Admins can still take it away in Role permissions.

Revision ID: d7a4c2e9f1b5
Revises: c1f5a8e3d2b7
Create Date: 2026-12-07
"""

import json

import sqlalchemy as sa

from alembic import op

revision = "d7a4c2e9f1b5"
down_revision = "c1f5a8e3d2b7"
branch_labels = None
depends_on = None

PERMISSION = "delete_travel_requests"


def _update(add: bool) -> None:
    conn = op.get_bind()
    row = conn.execute(sa.text("SELECT id, config_json FROM role_permission_config WHERE id = 1")).first()
    if row is None or row.config_json is None:
        return  # no saved config: the code defaults (which include it) apply
    config = row.config_json if isinstance(row.config_json, dict) else json.loads(row.config_json)
    saved = (config.get("permissions") or {}).get("IT_ADMIN")
    if saved is None:
        return  # IT Admin not customised: its code defaults (which include it) apply
    perms = list(saved)
    if add and PERMISSION not in perms:
        perms.append(PERMISSION)
    elif not add and PERMISSION in perms:
        perms.remove(PERMISSION)
    else:
        return
    config.setdefault("permissions", {})["IT_ADMIN"] = perms
    conn.execute(
        sa.text("UPDATE role_permission_config SET config_json = :cfg WHERE id = 1"), {"cfg": json.dumps(config)}
    )


def upgrade() -> None:
    _update(add=True)


def downgrade() -> None:
    _update(add=False)
