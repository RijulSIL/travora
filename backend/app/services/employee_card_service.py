"""Who is asking, for the approvals inbox and its review window (requested 15/12/2026).

Every item waiting on an approver — a claim, a travel request, a change to a trip, a relocation
request or an exception — carries the same card about the employee behind it: name, employee code,
designation, department, office, impact level, reporting manager, and how many claims they have
raised and been paid this financial year (from 1 April). Built in one batch for a whole list.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timezone import today_ist
from app.models.auth import User
from app.models.employee import Employee
from app.models.policy import ImpactLevel
from app.models.reimbursement import ClaimDraft, ClaimStatus


def financial_year_start(today: date | None = None) -> date:
    """1 April of the financial year `today` falls in (India: April to March)."""
    today = today or today_ist()
    return date(today.year if today.month >= 4 else today.year - 1, 4, 1)


def _money(value) -> str:
    return str((Decimal(value or 0)).quantize(Decimal("0.01")))


async def _cards(codes: set[str], db: AsyncSession) -> dict[str, dict]:
    if not codes:
        return {}
    rows = (
        await db.execute(
            select(Employee, ImpactLevel)
            .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
            .where(Employee.employee_id.in_(codes))
        )
    ).all()
    manager_codes = {emp.reporting_manager_id for emp, _ in rows if emp.reporting_manager_id}
    managers: dict[str, str] = {}
    if manager_codes:
        managers = {
            code: name
            for code, name in (
                await db.execute(
                    select(Employee.employee_id, Employee.full_name).where(Employee.employee_id.in_(manager_codes))
                )
            ).all()
        }

    since = financial_year_start()
    start = datetime(since.year, since.month, since.day)
    paid = ClaimStatus.PAID
    history = {
        code: (raised, paid_count, paid_amount, rejected)
        for code, raised, paid_count, paid_amount, rejected in (
            await db.execute(
                select(
                    ClaimDraft.employee_id,
                    func.count(ClaimDraft.id),
                    func.sum(case((ClaimDraft.status == paid, 1), else_=0)),
                    func.sum(case((ClaimDraft.status == paid, ClaimDraft.payment_amount), else_=0)),
                    func.sum(case((ClaimDraft.status == ClaimStatus.REJECTED, 1), else_=0)),
                )
                .where(
                    ClaimDraft.employee_id.in_(codes),
                    ClaimDraft.submitted_at.is_not(None),
                    ClaimDraft.submitted_at >= start,
                )
                .group_by(ClaimDraft.employee_id)
            )
        ).all()
    }

    out: dict[str, dict] = {}
    for emp, level in rows:
        raised, paid_count, paid_amount, rejected = history.get(emp.employee_id, (0, 0, 0, 0))
        out[emp.employee_id] = {
            "name": emp.full_name,
            "employee_code": emp.employee_id,
            "designation": emp.designation,
            "department": emp.department,
            "office_location": emp.office_location,
            "impact_level_code": level.level_code if level else None,
            "impact_level_name": level.level_name if level else None,
            "manager_name": managers.get(emp.reporting_manager_id) if emp.reporting_manager_id else None,
            "this_year": {
                "since": since.isoformat(),
                "claims": int(raised or 0),
                "paid": int(paid_count or 0),
                "paid_amount": _money(paid_amount),
                "rejected": int(rejected or 0),
            },
        }
    return out


async def cards_for_codes(codes: Iterable[str | None], db: AsyncSession) -> dict[str, dict]:
    """Employee code → card, for the codes that have an employee record."""
    return await _cards({c for c in codes if c}, db)


async def cards_for_users(user_ids: Iterable[int | None], db: AsyncSession) -> dict[int, dict]:
    """User id → card, for users linked to an employee record."""
    ids = {int(u) for u in user_ids if u}
    if not ids:
        return {}
    links = (await db.execute(select(User.id, User.employee_id).where(User.id.in_(ids)))).all()
    cards = await _cards({code for _, code in links if code}, db)
    return {uid: cards[code] for uid, code in links if code in cards}


async def attach_cards(rows: list[dict], db: AsyncSession, *, user_key: str = "employee_user_id") -> list[dict]:
    """Adds `employee_card` to each row, from its `user_key` user id. Returns the rows."""
    cards = await cards_for_users((r.get(user_key) for r in rows), db)
    for r in rows:
        r["employee_card"] = cards.get(r.get(user_key))
    return rows
