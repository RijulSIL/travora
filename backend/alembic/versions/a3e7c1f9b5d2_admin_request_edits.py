"""IT admin edits of travel requests and claims — table request_admin_edits, and the new
"edit_requests" permission for IT Admin

An IT admin can edit anyone's travel request until it's booked and any claim until it's paid, with
a reason and an optional proof (admin_edit_service); each edit is one row here. A saved Role
permissions config replaces each role's code defaults wholesale, so IT Admin gets the permission
here, as with delete_travel_requests (d7a4c2e9f1b5). Admins can still take it away in Role
permissions.

Revision ID: a3e7c1f9b5d2
Revises: f2b8d4a6c9e1
Create Date: 2026-12-08
"""

import json

import sqlalchemy as sa

from alembic import op

revision = "a3e7c1f9b5d2"
down_revision = "f2b8d4a6c9e1"
branch_labels = None
depends_on = None

PERMISSION = "edit_requests"


def _update_permission(add: bool) -> None:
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
    op.create_table(
        "request_admin_edits",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("entity_type", sa.String(length=24), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("switched_to_self", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("proof_storage_path", sa.String(length=512), nullable=True),
        sa.Column("proof_filename", sa.String(length=255), nullable=True),
        sa.Column("proof_content_type", sa.String(length=128), nullable=True),
        sa.Column("proof_size_bytes", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_request_admin_edits_entity_id", "request_admin_edits", ["entity_id"])
    op.create_index("ix_request_admin_edits_actor_user_id", "request_admin_edits", ["actor_user_id"])
    _update_permission(add=True)


def downgrade() -> None:
    _update_permission(add=False)
    op.drop_index("ix_request_admin_edits_actor_user_id", table_name="request_admin_edits")
    op.drop_index("ix_request_admin_edits_entity_id", table_name="request_admin_edits")
    op.drop_table("request_admin_edits")
