from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import now_ist
from app.models.claim_workflow import AdvanceConfig, AdvanceRequest, AdvanceRequestStatus

ADVANCES_OFF_DETAIL = "Advances are turned off (Admin → Company Profile)"


async def is_advances_enabled(db: AsyncSession) -> bool:
    """Whether advances are on (AdvanceConfig) — on until an admin turns them off."""
    row = await db.get(AdvanceConfig, 1)
    return True if row is None else bool(row.enabled)


async def set_advances_enabled(enabled: bool, user_id: int | None, db: AsyncSession) -> bool:
    """Turns advances on or off for everyone, audited. Commits."""
    from app.services.audit_service import log_event

    row = await db.get(AdvanceConfig, 1)
    before = True if row is None else bool(row.enabled)
    if row is None:
        row = AdvanceConfig(id=1, enabled=enabled)
        db.add(row)
    row.enabled = enabled
    row.updated_by_user_id = user_id
    if before != enabled:
        await log_event(
            entity_type="advance_config",
            entity_id="1",
            action="advances_turned_on" if enabled else "advances_turned_off",
            actor_id=user_id,
            old={"enabled": before},
            new={"enabled": enabled},
            db=db,
        )
    await db.commit()
    return enabled


async def require_advances_enabled(db: AsyncSession) -> None:
    """Refuses (404, as if there were no such page) anything about advances while they're off."""
    if not await is_advances_enabled(db):
        raise HTTPException(status_code=404, detail=ADVANCES_OFF_DETAIL)


async def get_outstanding_advance(user_id: int, db: AsyncSession) -> Decimal:
    """Total outstanding advance for a user — each grant's own `amount` is now the real
    remaining figure (claim payments and settlements both draw it down directly, see
    workflow_service._draw_down_advance), so this is just a straight sum, not a derived
    approved-minus-deducted calculation."""
    result = await db.execute(
        select(func.sum(AdvanceRequest.amount)).where(
            AdvanceRequest.employee_user_id == user_id,
            AdvanceRequest.status == AdvanceRequestStatus.APPROVED.value,
        )
    )
    total = result.scalar() or Decimal("0")
    return max(total, Decimal("0"))

async def get_advance_aging(user_id: int, db: AsyncSession) -> int:
    """
    Calculate the days outstanding for the oldest approved advance that hasn't been fully covered.
    For simplicity, if there is any outstanding advance, we return the age of the oldest approved advance.
    """
    outstanding = await get_outstanding_advance(user_id, db)
    if outstanding <= 0:
        return 0

    # Get the oldest approved advance
    result = await db.execute(
        select(AdvanceRequest.created_at)
        .where(
            AdvanceRequest.employee_user_id == user_id,
            AdvanceRequest.status == AdvanceRequestStatus.APPROVED.value
        )
        .order_by(AdvanceRequest.created_at.asc())
        .limit(1)
    )
    oldest_created_at = result.scalar()
    if not oldest_created_at:
        return 0

    now = now_ist()
    return (now - oldest_created_at).days
