from collections import defaultdict
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Triggering reload to see if it fixes the hang
from app.core.database import get_db
from app.core.rbac import (
    get_current_claims,
    is_direct_report,
    require_any_permission,
    require_permission,
)
from app.core.timing import log_if_slow
from app.models.auth import Role
from app.models.reimbursement import ClaimDraft, ClaimExpense, ClaimInvoice, ClaimTrip
from app.schemas.reimbursement import (
    ClaimDraftIn,
    ClaimDraftOut,
    ClaimSubmitIn,
    PolicyCheckOut,
    VehicleRatesOut,
)
from app.services.reimbursement_service import (
    budget_check_after_submit,
    create_or_update_claim_draft,
    delete_claim_draft,
    get_claim_bundle,
    list_claims,
    list_claims_all,
    submit_claim,
    vehicle_rates,
)

router = APIRouter(prefix="/claims", tags=["claims"])


def _claim_response(claim: ClaimDraft, expenses: list, invoice_ids: list[int], trip_ids: list[int]) -> dict:
    from app.schemas.reimbursement import ClaimExpenseOut
    return {
        **ClaimDraftOut.model_validate(claim).model_dump(exclude={"expenses", "invoice_ids"}),
        "expenses": [ClaimExpenseOut.model_validate(e).model_dump() for e in expenses],
        "invoice_ids": invoice_ids,
        "trip_ids": trip_ids,
    }


async def _bulk_claim_responses(rows: list[ClaimDraft], db: AsyncSession) -> list[dict]:
    """_claim_response for many claims at once: every claim's expenses, bills and trips in three
    queries in all, not three per claim. Returned in the same order as `rows`."""
    claim_ids = [claim.id for claim in rows]
    expenses_by_claim: dict[int, list] = defaultdict(list)
    invoices_by_claim: dict[int, list[int]] = defaultdict(list)
    trips_by_claim: dict[int, list[int]] = defaultdict(list)
    if claim_ids:
        for expense in (await db.execute(select(ClaimExpense).where(ClaimExpense.claim_id.in_(claim_ids)))).scalars():
            expenses_by_claim[expense.claim_id].append(expense)
        for claim_id, invoice_id in (
            await db.execute(
                select(ClaimInvoice.claim_id, ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id.in_(claim_ids))
            )
        ).all():
            invoices_by_claim[claim_id].append(invoice_id)
        for claim_id, trip_id in (
            await db.execute(select(ClaimTrip.claim_id, ClaimTrip.trip_id).where(ClaimTrip.claim_id.in_(claim_ids)))
        ).all():
            trips_by_claim[claim_id].append(trip_id)
    return [
        _claim_response(claim, expenses_by_claim[claim.id], invoices_by_claim[claim.id], trips_by_claim[claim.id])
        for claim in rows
    ]


@router.post("/draft", response_model=ClaimDraftOut, dependencies=[Depends(require_permission("submit_claim"))])
async def save_claim_draft(
    payload: ClaimDraftIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim, expenses, invoice_ids, trip_ids = await create_or_update_claim_draft(
        payload, int(claims["sub"]), db
    )
    return _claim_response(claim, expenses, invoice_ids, trip_ids)


@router.get(
    "/vehicle-rates",
    response_model=VehicleRatesOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def own_vehicle_rates(
    travel_date: date,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """What the signed-in employee is paid per km in their own car / on a two-wheeler on that day
    (the bills step previews own vehicle trips without a bill with it, at the trip's start date;
    the server works them out again on save)."""
    return await vehicle_rates(int(claims["sub"]), travel_date, db)


@router.get(
    "",
    response_model=list[ClaimDraftOut],
    dependencies=[Depends(require_any_permission("submit_claim", "view_reports", "process_payments"))],
)
async def employee_claims(
    employee_user_id: int | None = None,
    all_claims: bool = False,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    current_user_id = int(claims["sub"])
    try:
        role = Role(claims.get("role"))
    except ValueError:
        role = Role.EMPLOYEE

    if all_claims:
        from app.services.permission_config_service import get_effective_permission_matrix

        matrix = await get_effective_permission_matrix(db)
        allowed = matrix.get(role, set())
        # Whoever can delete, override or edit claims has to be able to find them (All Requests).
        if not (allowed & {"view_reports", "process_payments", "delete_claims", "override_approvals", "edit_requests"}):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        rows = await list_claims_all(db, viewer_user_id=current_user_id)
        employee_ids = {claim.employee_id for claim in rows if claim.employee_id}
        from app.models.employee import Employee

        names = {}
        if employee_ids:
            name_rows = await db.execute(
                select(Employee.employee_id, Employee.full_name).where(Employee.employee_id.in_(employee_ids))
            )
            names = dict(name_rows.all())
        # This lists every claim there has ever been, so their expenses, bills and trips are
        # loaded together (_bulk_claim_responses), not three queries per claim.
        return [
            {**row, "employee_name": names.get(claim.employee_id)}
            for claim, row in zip(rows, await _bulk_claim_responses(rows, db), strict=True)
        ]

    requested_user_id = employee_user_id
    if requested_user_id and requested_user_id != current_user_id:
        # IT_ADMIN/FINANCE/HRBP_HR/PAYROLL/CEO/GROUP_HEAD_HR already hold view_reports or
        # process_payments org-wide (see PERMISSION_MATRIX) — cross-user access for them is
        # by design. Anyone else (a Reporting Manager, or any role that manages people) is
        # scoped to literal direct reports only, same as /claims/team — otherwise their own claims.
        broad_view_roles = {Role.IT_ADMIN, Role.FINANCE, Role.HRBP_HR, Role.PAYROLL, Role.CEO, Role.GROUP_HEAD_HR}
        if role not in broad_view_roles and not await is_direct_report(
            manager_user_id=current_user_id, target_user_id=requested_user_id, db=db
        ):
            requested_user_id = current_user_id
    rows = await list_claims(current_user_id, db, employee_user_id=requested_user_id)
    response = []
    for claim in rows:
        if claim.employee_user_id == current_user_id:
            _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, current_user_id, db)
            response.append(_claim_response(_claim, expenses, invoice_ids, trip_ids))
            continue
        expenses = (
            await db.execute(
                select(ClaimExpense).where(ClaimExpense.claim_id == claim.id)
            )
        ).scalars().all()
        invoice_ids = (
            await db.execute(
                select(ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id == claim.id)
            )
        ).scalars().all()
        trip_ids = (
            await db.execute(
                select(ClaimTrip.trip_id).where(ClaimTrip.claim_id == claim.id)
            )
        ).scalars().all()
        response.append(_claim_response(claim, expenses, list(invoice_ids), list(trip_ids)))
    return response


@router.get(
    "/{claim_id}/policy-check",
    response_model=PolicyCheckOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def policy_check(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    claim, expenses, _invoice_ids, _trip_ids = await get_claim_bundle(claim_id, int(claims["sub"]), db)
    report = claim.compliance_report or {}
    total_claimed = Decimal(str(report.get("total_claimed", "0")))
    return {
        "id": claim.id,
        "city_group": claim.destination_city_group,
        "total_claimed": total_claimed,
        "advance_received": claim.advance_received,
        "net_payable": Decimal(str(report.get("net_payable", total_claimed - claim.advance_received))),
        "exceptions": report.get("exceptions", []),
        "gst_summary": report.get("gst_summary", {}),
        "expenses": expenses,
        "claim_window": getattr(claim, "claim_window", None),
        "late_claim": getattr(claim, "late_claim", None),
    }


@router.get(
    "/team",
    dependencies=[Depends(require_permission("view_team_claims"))],
)
async def team_claims(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    from app.models.auth import User
    from app.models.employee import Employee

    current_user_id = int(claims["sub"])
    mgr = await db.get(User, current_user_id)
    if not mgr or not mgr.employee_id:
        return []
        
    # Find subordinates
    sub_stmt = select(Employee.employee_id).where(Employee.reporting_manager_id == mgr.employee_id)
    sub_emp_ids = (await db.execute(sub_stmt)).scalars().all()
    if not sub_emp_ids:
        return []
        
    user_stmt = select(User.id).where(User.employee_id.in_(sub_emp_ids))
    sub_user_ids = (await db.execute(user_stmt)).scalars().all()
    if not sub_user_ids:
        return []
        
    # Fetch claims for subordinates
    from app.models.reimbursement import ClaimStatus
    stmt = select(ClaimDraft).where(
        ClaimDraft.employee_user_id.in_(sub_user_ids),
        ClaimDraft.status != ClaimStatus.DRAFT.value,
        ClaimDraft.is_exception_shell.is_(False),
    )
    rows = (await db.execute(stmt)).scalars().all()
    # The team member's name for each claim (the list shows who it belongs to).
    names = {
        u.id: (u.full_name or u.email)
        for u in (await db.execute(select(User).where(User.id.in_(sub_user_ids)))).scalars().all()
    }

    return [
        {**row, "employee_name": names.get(claim.employee_user_id)}
        for claim, row in zip(rows, await _bulk_claim_responses(rows, db), strict=True)
    ]


@router.get(
    "/team/spend",
    dependencies=[Depends(require_permission("view_team_claims"))],
)
async def team_spend(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    from app.models.auth import User
    from app.models.employee import Employee

    current_user_id = int(claims["sub"])
    mgr = await db.get(User, current_user_id)
    if not mgr or not mgr.employee_id:
        return {"total_spend": 0, "by_category": {}}
        
    # Find subordinates
    sub_stmt = select(Employee.employee_id).where(Employee.reporting_manager_id == mgr.employee_id)
    sub_emp_ids = (await db.execute(sub_stmt)).scalars().all()
    if not sub_emp_ids:
        return {"total_spend": 0, "by_category": {}}
        
    user_stmt = select(User.id).where(User.employee_id.in_(sub_emp_ids))
    sub_user_ids = (await db.execute(user_stmt)).scalars().all()
    if not sub_user_ids:
        return {"total_spend": 0, "by_category": {}}
        
    # Fetch claims for subordinates (only fully approved ones)
    from app.models.reimbursement import ClaimStatus
    stmt = select(ClaimDraft).where(
        ClaimDraft.employee_user_id.in_(sub_user_ids),
        ClaimDraft.status.in_([ClaimStatus.READY_FOR_PAYMENT.value, ClaimStatus.PAID.value])
    )
    rows = (await db.execute(stmt)).scalars().all()
    
    total_spend = Decimal("0")
    by_category = {}
    
    for claim in rows:
        report = claim.compliance_report or {}
        total_claimed = Decimal(str(report.get("total_claimed", "0")))
        total_spend += total_claimed
        
        # Breakdown by category
        expenses = (
            await db.execute(
                select(ClaimExpense).where(ClaimExpense.claim_id == claim.id)
            )
        ).scalars().all()
        
        for exp in expenses:
            cat = exp.category_name or "Other"
            amt = exp.amount or Decimal("0")
            by_category[cat] = by_category.get(cat, Decimal("0")) + amt
            
    return {
        "total_spend": total_spend,
        "by_category": by_category,
    }


@router.get(
    "/organisation/spend",
    dependencies=[Depends(require_permission("view_reports"))],
)
async def organisation_spend(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """Every sent claim in the company, slimmed to what the Team Spend page's "Whole organisation"
    view needs: who, department, status, type, when and each expense's category and amount. Only
    for roles that already see every claim (view_reports); three queries however many claims."""
    from app.models.auth import User
    from app.models.employee import Employee
    from app.models.reimbursement import ClaimStatus

    rows = (
        await db.execute(
            select(
                ClaimDraft.id,
                ClaimDraft.claim_reference,
                ClaimDraft.employee_user_id,
                ClaimDraft.status,
                ClaimDraft.reimbursement_category,
                ClaimDraft.submitted_at,
                ClaimDraft.office_location,
                ClaimDraft.from_city,
                ClaimDraft.destination_city,
            ).where(
                ClaimDraft.status != ClaimStatus.DRAFT.value,
                ClaimDraft.is_exception_shell.is_(False),
            )
        )
    ).all()
    if not rows:
        return []

    expenses: dict[int, list[dict]] = defaultdict(list)
    for claim_id, category, amount in (
        await db.execute(
            select(ClaimExpense.claim_id, ClaimExpense.category_name, ClaimExpense.amount).where(
                ClaimExpense.claim_id.in_([r.id for r in rows])
            )
        )
    ).all():
        expenses[claim_id].append({"category_name": category, "amount": amount})

    people = {
        uid: (name, dept)
        for uid, name, dept in (
            await db.execute(
                select(User.id, User.full_name, Employee.department)
                .outerjoin(Employee, Employee.employee_id == User.employee_id)
                .where(User.id.in_({r.employee_user_id for r in rows}))
            )
        ).all()
    }

    out = []
    for r in rows:
        name, dept = people.get(r.employee_user_id, (None, None))
        out.append(
            {
                "id": r.id,
                "claim_reference": r.claim_reference,
                "employee_name": name,
                "department": (dept or "").strip() or None,
                "status": getattr(r.status, "value", r.status),
                "reimbursement_category": getattr(r.reimbursement_category, "value", r.reimbursement_category),
                "submitted_at": r.submitted_at,
                "office_location": r.office_location,
                "from_city": r.from_city,
                "destination_city": r.destination_city,
                "expenses": expenses[r.id],
            }
        )
    return out


@router.post(
    "/{claim_id}/submit",
    response_model=ClaimDraftOut,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def submit_employee_claim(
    claim_id: int,
    background_tasks: BackgroundTasks,
    payload: ClaimSubmitIn | None = None,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    exception_reasons = [item.model_dump() for item in payload.exceptions] if payload else []
    async with log_if_slow(f"claim {claim_id} submission"):
        claim = await submit_claim(
            claim_id,
            int(claims["sub"]),
            db,
            exception_reasons=exception_reasons,
            undertaking_accepted=bool(payload and payload.undertaking_accepted),
            description=payload.description if payload else None,
            remarks=payload.remarks if payload else None,
        )
        # Reloaded after submitting: its exceptions and statuses have just changed.
        _claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim.id, int(claims["sub"]), db)
    # After the response has gone: the employee doesn't wait on their manager's budget alert.
    background_tasks.add_task(budget_check_after_submit, claim.employee_user_id, claim.id)
    return _claim_response(_claim, expenses, invoice_ids, trip_ids)


@router.delete(
    "/{claim_id}",
    status_code=204,
    dependencies=[Depends(require_permission("submit_claim"))],
)
async def delete_claim(
    claim_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> None:
    await delete_claim_draft(claim_id, int(claims["sub"]), db)
