"""Hands out claim and travel request numbers (the format is in app/core/references.py).

Each person has their own running count per kind, kept in reference_counters and taken under a
row lock, so two claims submitted at the same moment can't get the same number. The number is
taken inside the caller's transaction: if that's rolled back, so is the count.
"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import claim_reference, employee_digits, travel_reference
from app.models.auth import User
from app.models.reference_counter import ReferenceCounter

CLAIM = "CLAIM"
TRAVEL_REQUEST = "TRAVEL_REQUEST"


async def next_number(kind: str, owner: str, db: AsyncSession) -> int:
    """The next number of this kind for this employee ID (1 for their first)."""
    for _ in range(3):
        row = (
            await db.execute(
                select(ReferenceCounter)
                .where(ReferenceCounter.kind == kind, ReferenceCounter.owner == owner)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is not None:
            row.last_number = int(row.last_number or 0) + 1
            await db.flush()
            return row.last_number
        try:
            # Their first: a savepoint, so losing a race to the same first insert only retries.
            async with db.begin_nested():
                db.add(ReferenceCounter(kind=kind, owner=owner, last_number=1))
            return 1
        except IntegrityError:
            continue
    raise RuntimeError(f"Couldn't number a new {kind.lower()} for {owner}")


async def _digits_for_user(user_id: int, db: AsyncSession, employee_code: str | None = None) -> str:
    code = employee_code
    if not code:
        code = (await db.execute(select(User.employee_id).where(User.id == user_id))).scalar_one_or_none()
    return employee_digits(code, fallback=user_id)


async def new_claim_reference(claim, db: AsyncSession) -> str:
    """SIL-102-007 for a claim being submitted for the first time."""
    digits = await _digits_for_user(claim.employee_user_id, db, claim.employee_id)
    return claim_reference(digits, await next_number(CLAIM, digits, db))


async def ensure_claim_reference(claim, db: AsyncSession) -> None:
    """Numbers a claim the first time it's submitted; a claim that has one keeps it (a resubmitted
    claim, and every claim numbered CLM-2026-0044 before 15/12/2026)."""
    if not claim.claim_reference:
        claim.claim_reference = await new_claim_reference(claim, db)


async def new_travel_reference(user_id: int, db: AsyncSession) -> str:
    """SIL-TR-102-007 for a travel request being raised by (or for) this person."""
    digits = await _digits_for_user(user_id, db)
    return travel_reference(digits, await next_number(TRAVEL_REQUEST, digits, db))
