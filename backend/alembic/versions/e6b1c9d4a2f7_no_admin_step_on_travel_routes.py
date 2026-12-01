"""Admins no longer approve travel requests: they're emailed when a trip goes to the travel agent
and when it's booked (app.services.admin_travel_email). This takes the Admin step out of the
travel routes an admin saved in the Approval Matrix — the travel request route, the self-booked
travel route and the travel request exception route (with that step's SLA) — renumbering what's
left. A route left with no steps goes back to its default. Nothing else in the saved config is
touched.

Requests already waiting on an Admin step are moved on by the app itself
(workflow_service.release_travel_requests_from_admin_steps), since that sends them to the agent.

Revision ID: e6b1c9d4a2f7
Revises: d8f3b1c5e2a7
Create Date: 2026-11-30
"""

import json

import sqlalchemy as sa

from alembic import op

revision = "e6b1c9d4a2f7"
down_revision = "d8f3b1c5e2a7"
branch_labels = None
depends_on = None

ADMIN = "ADMIN"
STAGE_ROUTES = ("TRAVEL_REQUEST", "SELF_BOOKED_TRAVEL")
EXCEPTION_ROUTE = "TRAVEL_EXCEPTIONS"


def strip_admin_steps(cfg: dict) -> bool:
    """Takes the Admin step out of the travel routes in `cfg` (in place). Returns whether it
    changed anything."""
    changed = False
    overrides = cfg.get("category_overrides")
    if isinstance(overrides, dict):
        for key in STAGE_ROUTES:
            override = overrides.get(key)
            stages = override.get("stages") if isinstance(override, dict) else None
            if not isinstance(stages, list):
                continue
            kept = [s for s in stages if not (isinstance(s, dict) and s.get("route_role") == ADMIN)]
            if len(kept) == len(stages):
                continue
            changed = True
            if kept:
                numbers = sorted({s.get("number") for s in kept if isinstance(s.get("number"), int)})
                renumber = {n: i for i, n in enumerate(numbers, start=1)}
                for i, stage in enumerate(kept, start=1):
                    stage["number"] = renumber.get(stage.get("number"), i)
                override["stages"] = kept
            else:
                del override["stages"]
                if not override:
                    del overrides[key]

    chains = cfg.get("exception_chains")
    route = chains.get(EXCEPTION_ROUTE) if isinstance(chains, dict) else None
    if isinstance(route, list) and ADMIN in route:
        changed = True
        keep = [i for i, role in enumerate(route) if role != ADMIN]
        sla_all = cfg.get("exception_sla_hours")
        sla = sla_all.get(EXCEPTION_ROUTE) if isinstance(sla_all, dict) else None
        if keep:
            chains[EXCEPTION_ROUTE] = [route[i] for i in keep]
            if isinstance(sla, list):
                sla_all[EXCEPTION_ROUTE] = [sla[i] for i in keep if i < len(sla)]
        else:
            del chains[EXCEPTION_ROUTE]
            if isinstance(sla_all, dict):
                sla_all.pop(EXCEPTION_ROUTE, None)
    return changed


def upgrade() -> None:
    conn = op.get_bind()
    row = conn.execute(sa.text("SELECT id, config_json FROM workflow_config WHERE id = 1")).first()
    if row is None or not row.config_json:
        return
    cfg = row.config_json if isinstance(row.config_json, dict) else json.loads(row.config_json)
    if not isinstance(cfg, dict) or not strip_admin_steps(cfg):
        return
    conn.execute(
        sa.text("UPDATE workflow_config SET config_json = :cfg WHERE id = 1"), {"cfg": json.dumps(cfg)}
    )
    print("Approval Matrix: took the Admin step out of the travel routes (admins are emailed instead).")


def downgrade() -> None:
    # Data only: an Admin step can be added back in the Approval Matrix (after reverting the code).
    pass
