"""Requests stuck on a Manager step for someone with no manager.

A new request from someone with no manager never gets a Manager step: it goes straight to the next
step, or to HRBP when Manager is the route's only step (workflow_service.without_manager_step).
Requests already in progress can still have one: raised before 01/12/2026, when a Manager-only route
(the travel exception route by default) kept the step with nobody to approve it, or the person's
manager was removed after they submitted. This moves those on the same way, so nothing waits on a
manager who isn't there: an open Manager step is dropped when another step is still to come, and
handed to HRBP when it's the last one left. Runs with the hourly monitors.
"""

from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import Role, User
from app.models.claim_workflow import (
    ClaimApprovalStage,
    ClaimApprovalStageStatus,
    ExceptionApproval,
    ExceptionItemDecision,
    ExceptionRequest,
    ExceptionRequestStatus,
)
from app.models.reimbursement import ClaimDraft, ClaimStatus
from app.models.relocation import RelocationApprovalStage, RelocationRequest, RelocationRequestStatus
from app.models.travel_request import TravelRequest, TravelRequestApprovalStage, TravelRequestStatus
from app.services import workflow_service as ws
from app.services.audit_service import log_event
from app.services.working_time import sla_deadline

RM = Role.REPORTING_MANAGER.value
HRBP = ws.NO_MANAGER_FALLBACK_ROLE
PENDING = ClaimApprovalStageStatus.PENDING.value
OPEN_STAGE = (PENDING, ws.STAGE_STATUS_NOT_STARTED)
OPEN_STEP = (ExceptionRequestStatus.PENDING.value, "AWAITING")
PASSED_ON_NOTE = "They have no manager set, so it has come straight to you."
FALLBACK_NOTE = "They have no manager set, so it has come to HRBP instead."
REASON = "no manager set"


def _hrbp_def(stage_number: int) -> dict:
    return {"number": stage_number, "route_role": HRBP, "label": ws.NO_MANAGER_FALLBACK_LABEL}


async def _restart_clock(row, hours: int | None, db: AsyncSession) -> None:
    now = ws._now()
    row.sla_deadline_at = await sla_deadline(db, hours, now)
    row.last_notified_at = now
    row.sla_breached_at = None


async def _employee_id_of(user_id: int | None, db: AsyncSession) -> str | None:
    user = await db.get(User, user_id) if user_id else None
    return user.employee_id if user else None


async def _move_stages(
    stages: list,
    current: int | None,
    db: AsyncSession,
    *,
    open_next: Callable[[list, int], Awaitable[None]],
    hand_to_hrbp: Callable[[list], Awaitable[None]],
) -> str | None:
    """One request's stage rows (claim, travel or relocation): its open Manager rows dropped when
    another open step remains — the next stage opened if the request was waiting on Manager —
    else turned into HRBP's step. Returns "passed_on", "hrbp", "dropped" (not reached yet), or
    None when there was nothing to do."""
    open_rows = [s for s in stages if s.status in OPEN_STAGE]
    manager_rows = [s for s in open_rows if s.required_role == RM]
    if not manager_rows:
        return None
    others = [s for s in open_rows if s not in manager_rows]
    if not others:
        for row in manager_rows:
            row.required_role = HRBP
            row.stage_label = ws.NO_MANAGER_FALLBACK_LABEL
        waiting = [row for row in manager_rows if row.status == PENDING]
        if waiting:
            await hand_to_hrbp(waiting)
        return "hrbp"
    for row in manager_rows:
        await db.delete(row)
    remaining = [s for s in stages if s not in manager_rows]
    was_waiting = any(row.status == PENDING and row.stage_number == current for row in manager_rows)
    if not was_waiting or any(s.status == PENDING and s.stage_number == current for s in others):
        return "dropped"  # not reached yet, or a parallel branch of this stage is still deciding
    next_number = min(s.stage_number for s in others if s.stage_number > current)
    await open_next(remaining, next_number)
    return "passed_on"


async def _log(entity_type: str, entity_id: int, outcome: str, db: AsyncSession, **extra) -> None:
    await log_event(
        entity_type=entity_type,
        entity_id=str(entity_id),
        action="manager_step_without_manager",
        actor_id=None,
        old={"step": "Manager"},
        new={"outcome": outcome, "reason": REASON, **extra},
        db=db,
    )


async def _claims(db: AsyncSession) -> int:
    ids = (
        await db.execute(
            select(ClaimApprovalStage.claim_id)
            .join(ClaimDraft, ClaimDraft.id == ClaimApprovalStage.claim_id)
            .where(
                ClaimApprovalStage.required_role == RM,
                ClaimApprovalStage.status.in_(OPEN_STAGE),
                ClaimDraft.status == ClaimStatus.IN_APPROVAL,
            )
        )
    ).scalars().all()
    moved = 0
    for claim_id in sorted(set(ids)):
        claim = await db.get(ClaimDraft, claim_id)
        if await ws.has_manager(claim.employee_id, db):
            continue
        cfg = await ws.get_workflow_config(db, category=claim.reimbursement_category.value)
        stage_defs = await ws.claim_stage_defs(claim, cfg, db)

        async def open_next(remaining, number, claim=claim, stage_defs=stage_defs):
            next_rows = [s for s in remaining if s.stage_number == number]
            next_defs = [d for d in stage_defs if int(d["number"]) == number]
            claim.current_approval_stage = number
            is_finance = any(str(d.get("route_role")) == Role.FINANCE.value for d in next_defs)
            if is_finance and await ws.has_pending_claim_exceptions(claim.id, db):
                return  # held from Finance until its exceptions are decided
            if is_finance:
                claim.status = ClaimStatus.READY_FOR_PAYMENT
            await ws._activate_stage_rows(claim, next_rows, next_defs, stage_defs, number, ws._now(), db, PASSED_ON_NOTE)

        async def hand_to_hrbp(rows, claim=claim, stage_defs=stage_defs):
            for row in rows:
                await _restart_clock(row, ws._stage_hours(stage_defs, row.stage_number), db)
                await ws._notify_stage_approver(claim, _hrbp_def(row.stage_number), db, FALLBACK_NOTE)

        stages = await ws._load_stages(claim.id, db)
        outcome = await _move_stages(
            stages, claim.current_approval_stage, db, open_next=open_next, hand_to_hrbp=hand_to_hrbp
        )
        if outcome:
            await _log("claim_draft", claim.id, outcome, db)
            moved += outcome != "dropped"
    return moved


async def _travel(db: AsyncSession) -> int:
    ids = (
        await db.execute(
            select(TravelRequestApprovalStage.travel_request_id)
            .join(TravelRequest, TravelRequest.id == TravelRequestApprovalStage.travel_request_id)
            .where(
                TravelRequestApprovalStage.required_role == RM,
                TravelRequestApprovalStage.status.in_(OPEN_STAGE),
                TravelRequest.status == TravelRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    cfg = await ws.get_workflow_config(db)
    for request_id in sorted(set(ids)):
        req = await db.get(TravelRequest, request_id)
        if await ws.has_manager(await _employee_id_of(req.employee_user_id, db), db):
            continue
        stage_defs = await ws.travel_stage_defs(req, cfg, db)

        async def open_next(remaining, number, req=req, stage_defs=stage_defs):
            req.current_approval_stage = number
            await ws._activate_travel_stage_rows(req, remaining, stage_defs, number, ws._now(), db, PASSED_ON_NOTE)

        async def hand_to_hrbp(rows, req=req, stage_defs=stage_defs):
            for row in rows:
                await _restart_clock(row, ws._stage_hours(stage_defs, row.stage_number), db)
                await ws._notify_travel_stage_approver(req, _hrbp_def(row.stage_number), db, FALLBACK_NOTE)

        stages = await ws._load_travel_stages(req.id, db)
        outcome = await _move_stages(
            stages, req.current_approval_stage, db, open_next=open_next, hand_to_hrbp=hand_to_hrbp
        )
        if outcome:
            await _log("travel_request", req.id, outcome, db)
            moved += outcome != "dropped"
    return moved


async def _travel_changes(db: AsyncSession) -> int:
    """Changes to approved trips (travel_change_service), the same way as the trips' own steps."""
    from app.models.travel_change import TravelChangeApprovalStage, TravelChangeStatus, TravelRequestChange
    from app.services import travel_change_service as changes

    ids = (
        await db.execute(
            select(TravelChangeApprovalStage.change_id)
            .join(TravelRequestChange, TravelRequestChange.id == TravelChangeApprovalStage.change_id)
            .where(
                TravelChangeApprovalStage.required_role == RM,
                TravelChangeApprovalStage.status.in_(OPEN_STAGE),
                TravelRequestChange.status == TravelChangeStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    cfg = await ws.get_workflow_config(db)
    for change_id in sorted(set(ids)):
        change = await db.get(TravelRequestChange, change_id)
        if await ws.has_manager(await _employee_id_of(change.employee_user_id, db), db):
            continue
        stage_defs = await ws.travel_stage_defs(change, cfg, db)

        async def open_next(remaining, number, change=change, stage_defs=stage_defs):
            await changes.activate_stage(change, remaining, stage_defs, number, ws._now(), db, PASSED_ON_NOTE)

        async def hand_to_hrbp(rows, change=change, stage_defs=stage_defs):
            for row in rows:
                await _restart_clock(row, ws._stage_hours(stage_defs, row.stage_number), db)
                await changes._notify_stage_approver(change, _hrbp_def(row.stage_number), db, FALLBACK_NOTE)

        stages = await changes.change_stages(change.id, db)
        outcome = await _move_stages(
            stages, change.current_approval_stage, db, open_next=open_next, hand_to_hrbp=hand_to_hrbp
        )
        if outcome:
            await _log("travel_request", change.travel_request_id, outcome, db, change_id=change.id)
            moved += outcome != "dropped"
    return moved


async def _relocation(db: AsyncSession) -> int:
    from app.services import relocation_service

    ids = (
        await db.execute(
            select(RelocationApprovalStage.relocation_request_id)
            .join(RelocationRequest, RelocationRequest.id == RelocationApprovalStage.relocation_request_id)
            .where(
                RelocationApprovalStage.required_role == RM,
                RelocationApprovalStage.status.in_(OPEN_STAGE),
                RelocationRequest.status == RelocationRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    stage_defs = ws.relocation_request_stage_defs(await ws.get_workflow_config(db))
    for request_id in sorted(set(ids)):
        row = await db.get(RelocationRequest, request_id)
        owner = await db.get(User, row.employee_user_id)
        if await ws.has_manager(owner.employee_id if owner else None, db):
            continue

        async def open_next(remaining, number, row=row):
            await relocation_service.activate_stage(row, remaining, stage_defs, number, db, note=PASSED_ON_NOTE)

        async def hand_to_hrbp(rows, row=row, owner=owner):
            for stage in rows:
                await _restart_clock(stage, ws._stage_hours(stage_defs, stage.stage_number), db)
                await relocation_service._notify_stage_approvers(
                    row, _hrbp_def(stage.stage_number), owner, db, FALLBACK_NOTE
                )

        stages = await relocation_service._stages(row.id, db)
        outcome = await _move_stages(
            stages, row.current_approval_stage, db, open_next=open_next, hand_to_hrbp=hand_to_hrbp
        )
        if outcome:
            await _log("relocation_request", row.id, outcome, db)
            moved += outcome != "dropped"
    return moved


async def _exceptions(db: AsyncSession) -> int:
    """Exception routes (claims' and travel requests'): steps are role lists, in id order."""
    ids = (
        await db.execute(
            select(ExceptionApproval.exception_request_id)
            .join(ExceptionRequest, ExceptionRequest.id == ExceptionApproval.exception_request_id)
            .where(
                ExceptionApproval.required_role == RM,
                ExceptionApproval.status.in_(OPEN_STEP),
                ExceptionRequest.status == ExceptionRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    cfg = await ws.get_workflow_config(db)
    for request_id in sorted(set(ids)):
        req = await db.get(ExceptionRequest, request_id)
        claim = await db.get(ClaimDraft, req.claim_id) if req.claim_id else None
        travel = await db.get(TravelRequest, req.travel_request_id) if req.travel_request_id else None
        if claim is None and travel is None:
            continue
        employee_id = claim.employee_id if claim else await _employee_id_of(travel.employee_user_id, db)
        if await ws.has_manager(employee_id, db):
            continue

        approvals = sorted(
            (
                await db.execute(select(ExceptionApproval).where(ExceptionApproval.exception_request_id == req.id))
            ).scalars().all(),
            key=lambda a: a.id,
        )
        open_steps = [a for a in approvals if a.status in OPEN_STEP]
        manager_steps = [a for a in open_steps if a.required_role == RM]
        decided_on = set(
            (
                await db.execute(
                    select(ExceptionItemDecision.exception_approval_id).where(
                        ExceptionItemDecision.exception_approval_id.in_([a.id for a in manager_steps])
                    )
                )
            ).scalars().all()
        )
        active = next((a for a in open_steps if a.status == ExceptionRequestStatus.PENDING.value), None)
        # A step with decisions on record (sent back, then resubmitted) is handed over, never
        # deleted — that would take its history with it. So is the last step left.
        keep = [a for a in manager_steps if a.id in decided_on]
        if len(manager_steps) == len(open_steps):
            keep = list(manager_steps)
        drop = [a for a in manager_steps if a not in keep]
        nxt = None
        if active in drop:
            nxt = next((a for a in open_steps if a.id > active.id and a not in drop), None)
            if nxt is None:
                drop.remove(active)
                keep.append(active)

        for step in keep:
            step.required_role = HRBP
        for step in drop:
            await db.delete(step)

        async def notify(role: str, note: str, req=req, claim=claim, travel=travel):
            if claim is not None:
                await ws._notify_exception_approver(claim, req, role, db, note)
            else:
                await ws._notify_travel_exception_approver(travel, req, role, db, note)

        if nxt is not None:
            await ws.start_exception_step(nxt, req, cfg, db)
            await notify(nxt.required_role, PASSED_ON_NOTE)
            outcome = "passed_on"
        elif active is not None and active in keep:
            await ws.start_exception_step(active, req, cfg, db)
            await notify(HRBP, FALLBACK_NOTE)
            outcome = "hrbp"
        else:
            outcome = "dropped"  # not reached yet (dropped, or handed to HRBP for later)
        await _log("exception_request", req.id, outcome, db)
        moved += outcome != "dropped"
    return moved


async def release_steps_without_manager(db: AsyncSession) -> int:
    """Move every request waiting (or due to wait) on a Manager step for someone with no
    manager — see the module docstring. Commits. Returns how many requests that were waiting on
    a Manager step moved on (to the next step or to HRBP)."""
    moved = await _claims(db)
    moved += await _travel(db)
    moved += await _travel_changes(db)
    moved += await _relocation(db)
    moved += await _exceptions(db)
    await db.commit()
    return moved
