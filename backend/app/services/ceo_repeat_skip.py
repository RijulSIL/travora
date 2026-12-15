"""Requests waiting on the CEO's step after the CEO already approved an earlier one.

Since 07/12/2026 the CEO isn't asked twice for the same item: when the CEO's step comes up and the
CEO already approved an earlier step — typically as the employee's Reporting Manager — the step is
skipped (workflow_service.ceo_approved_earlier_stage / skip_ceo_repeat_steps) and it moves on: to
the next step, or after the last it's approved. Only the CEO, as asked.

That happens as each step opens. This catches the rest, with the hourly monitors (first run at
startup): requests already waiting on the CEO's step from before the change, and an exception step
opened some other way (an SLA pass-on, an override). Each moves on just as if it had happened when
the step opened.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import travel_ref
from app.models.auth import Role
from app.models.claim_workflow import (
    ClaimApprovalStage,
    ClaimApprovalStageStatus,
    ExceptionApproval,
    ExceptionRequest,
    ExceptionRequestStatus,
    NotificationCategory,
)
from app.models.reimbursement import ClaimDraft, ClaimStatus
from app.models.relocation import RelocationApprovalStage, RelocationRequest, RelocationRequestStatus
from app.models.travel_request import TravelRequest, TravelRequestApprovalStage, TravelRequestStatus
from app.services import workflow_service as ws
from app.services.audit_service import log_event

CEO = Role.CEO.value
PENDING = ClaimApprovalStageStatus.PENDING.value


async def _claims(db: AsyncSession, ceo_ids: set[int]) -> int:
    ids = (
        await db.execute(
            select(ClaimApprovalStage.claim_id)
            .join(ClaimDraft, ClaimDraft.id == ClaimApprovalStage.claim_id)
            .where(
                ClaimApprovalStage.required_role == CEO,
                ClaimApprovalStage.status == PENDING,
                ClaimDraft.status == ClaimStatus.IN_APPROVAL,
            )
        )
    ).scalars().all()
    moved = 0
    for claim_id in sorted(set(ids)):
        claim = await db.get(ClaimDraft, claim_id)
        number = claim.current_approval_stage
        stages = await ws._load_stages(claim.id, db)
        rows = [s for s in stages if s.stage_number == number and s.status == PENDING]
        # The skip never touches a claim's last step (Finance's); nothing to do when it would be.
        if not rows or not any(s.stage_number > number for s in stages):
            continue
        if not ws.ceo_approved_earlier_stage(stages, number, ceo_ids):
            continue
        cfg = await ws.get_workflow_config(db, category=claim.reimbursement_category.value)
        stage_defs = await ws.claim_stage_defs(claim, cfg, db)
        row_defs = [d for d in stage_defs if int(d["number"]) == number]
        # Opening the CEO's stage again takes the skip: it's marked skipped and the next one opens.
        await ws._activate_stage_rows(claim, rows, row_defs, stage_defs, number, ws._now(), db)
        moved += 1
    return moved


async def _travel(db: AsyncSession, ceo_ids: set[int]) -> int:
    ids = (
        await db.execute(
            select(TravelRequestApprovalStage.travel_request_id)
            .join(TravelRequest, TravelRequest.id == TravelRequestApprovalStage.travel_request_id)
            .where(
                TravelRequestApprovalStage.required_role == CEO,
                TravelRequestApprovalStage.status == PENDING,
                TravelRequest.status == TravelRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    cfg = await ws.get_workflow_config(db)
    for request_id in sorted(set(ids)):
        req = await db.get(TravelRequest, request_id)
        number = req.current_approval_stage
        stages = await ws._load_travel_stages(req.id, db)
        if not any(s.stage_number == number and s.status == PENDING for s in stages):
            continue
        if not ws.ceo_approved_earlier_stage(stages, number, ceo_ids):
            continue
        stage_defs = await ws.travel_stage_defs(req, cfg, db)
        # Skipped, then the next stage opens — or, after the last, it's approved and sent for booking.
        await ws._activate_travel_stage_rows(req, stages, stage_defs, number, ws._now(), db)
        moved += 1
    return moved


async def _travel_changes(db: AsyncSession, ceo_ids: set[int]) -> int:
    """Changes to approved trips (travel_change_service): the CEO is asked once per change."""
    from app.models.travel_change import TravelChangeApprovalStage, TravelChangeStatus, TravelRequestChange
    from app.services import travel_change_service as changes

    ids = (
        await db.execute(
            select(TravelChangeApprovalStage.change_id)
            .join(TravelRequestChange, TravelRequestChange.id == TravelChangeApprovalStage.change_id)
            .where(
                TravelChangeApprovalStage.required_role == CEO,
                TravelChangeApprovalStage.status == PENDING,
                TravelRequestChange.status == TravelChangeStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    cfg = await ws.get_workflow_config(db)
    for change_id in sorted(set(ids)):
        change = await db.get(TravelRequestChange, change_id)
        number = change.current_approval_stage
        stages = await changes.change_stages(change.id, db)
        if not any(s.stage_number == number and s.status == PENDING for s in stages):
            continue
        if not ws.ceo_approved_earlier_stage(stages, number, ceo_ids):
            continue
        stage_defs = await ws.travel_stage_defs(change, cfg, db)
        # Skipped, then the next step opens — or, after the last, the change is approved and made.
        await changes.activate_stage(change, stages, stage_defs, number, ws._now(), db)
        moved += 1
    return moved


async def _relocation(db: AsyncSession, ceo_ids: set[int]) -> int:
    from app.services import relocation_service

    ids = (
        await db.execute(
            select(RelocationApprovalStage.relocation_request_id)
            .join(RelocationRequest, RelocationRequest.id == RelocationApprovalStage.relocation_request_id)
            .where(
                RelocationApprovalStage.required_role == CEO,
                RelocationApprovalStage.status == PENDING,
                RelocationRequest.status == RelocationRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    stage_defs = ws.relocation_request_stage_defs(await ws.get_workflow_config(db))
    for request_id in sorted(set(ids)):
        row = await db.get(RelocationRequest, request_id)
        number = row.current_approval_stage
        stages = await relocation_service._stages(row.id, db)
        if not any(s.stage_number == number and s.status == PENDING for s in stages):
            continue
        if not ws.ceo_approved_earlier_stage(stages, number, ceo_ids):
            continue
        await relocation_service.activate_stage(row, stages, stage_defs, number, db)
        moved += 1
    return moved


async def _exceptions(db: AsyncSession, ceo_ids: set[int]) -> int:
    ids = (
        await db.execute(
            select(ExceptionApproval.exception_request_id)
            .join(ExceptionRequest, ExceptionRequest.id == ExceptionApproval.exception_request_id)
            .where(
                ExceptionApproval.required_role == CEO,
                ExceptionApproval.status == ExceptionRequestStatus.PENDING.value,
                ExceptionRequest.status == ExceptionRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    moved = 0
    cfg = await ws.get_workflow_config(db)
    for request_id in sorted(set(ids)):
        req = await db.get(ExceptionRequest, request_id)
        approvals = sorted(
            (
                await db.execute(select(ExceptionApproval).where(ExceptionApproval.exception_request_id == req.id))
            ).scalars().all(),
            key=lambda a: a.id,
        )
        step = next((a for a in approvals if a.status == ExceptionRequestStatus.PENDING.value), None)
        if step is None or step.required_role != CEO:
            continue
        earlier = ws.ceo_approved_earlier_step(approvals, step, ceo_ids)
        if not earlier:
            continue
        claim = await db.get(ClaimDraft, req.claim_id) if req.claim_id else None
        travel = await db.get(TravelRequest, req.travel_request_id) if req.travel_request_id else None
        if claim is None and travel is None:
            continue
        ceo_id = next(a.acted_by_user_id for a in approvals if a.id < step.id and a.acted_by_user_id in ceo_ids)
        now = ws._now()
        step.status = ws.STAGE_STATUS_SKIPPED_ALREADY_APPROVED
        step.acted_at = now
        step.comment = ws.ceo_skip_note(earlier)
        step.sla_deadline_at = None
        await log_event(
            entity_type="exception_request",
            entity_id=str(req.id),
            action="step_skipped_ceo_already_approved",
            actor_id=None,
            old={"step_role": CEO},
            new={"comment": step.comment},
            db=db,
        )
        if ws.is_itemized_claim_request(req) and claim is not None:
            outcome = await ws._advance_claim_exception_route(req, approvals, step, claim, cfg, db)
            approved = outcome == "approved"
            ref, link = claim.claim_reference or f"CLM-{claim.id:04d}", f"/claims/{claim.id}"
        else:
            await ws.advance_exception_route(req, approvals, step, claim, travel, ceo_id, now, db)
            approved = req.status == ExceptionRequestStatus.APPROVED.value
            ref = (claim.claim_reference or f"CLM-{claim.id:04d}") if claim else travel_ref(travel)
            link = f"/claims/{claim.id}" if claim else "/travel-requests"
        if approved:
            # As when the last approver approves it (decide_exception_request).
            await ws.create_notification(
                user_id=req.requested_by_user_id,
                title=f"Exception Request Approved: {ref}",
                body=f"Your exception request for {ws._exception_label(req)} has been fully approved!",
                link=link,
                category=NotificationCategory.EXCEPTION.value,
                db=db,
            )
        moved += 1
    return moved


async def skip_repeat_ceo_steps(db: AsyncSession) -> int:
    """Move on every request waiting on the CEO's step though the CEO already approved an earlier
    one — see the module docstring. Commits. Returns how many moved on."""
    ceo_ids = await ws.ceo_user_ids(db)
    if not ceo_ids:
        return 0
    moved = await _claims(db, ceo_ids)
    moved += await _travel(db, ceo_ids)
    moved += await _travel_changes(db, ceo_ids)
    moved += await _relocation(db, ceo_ids)
    moved += await _exceptions(db, ceo_ids)
    await db.commit()
    return moved
