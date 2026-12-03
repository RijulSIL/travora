from datetime import date

from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, require_permission
from app.core.timezone import today_ist
from app.models.auth import User
from app.models.employee import Employee
from app.models.reimbursement import ClaimDraft, ClaimExpense
from app.services.budget_service import get_effective_budget, is_budgets_enabled

router = APIRouter(prefix="/reports/manager", tags=["reports"])


def _empty_response(budgets_enabled: bool) -> dict:
    return {
        "spend_by_month": [],
        "spend_by_category": [],
        "budgets_enabled": budgets_enabled,
        "team_monthly_budget": None,
        "budget_source": None,
    }


@router.get("/team-spend", dependencies=[Depends(require_permission("view_team_claims"))])
async def get_team_spend(
    db: AsyncSession = Depends(get_db),
    claims: dict = Depends(get_current_claims),
):
    current_user_id = int(claims["sub"])
    budgets_enabled = await is_budgets_enabled(db)

    mgr = await db.get(User, current_user_id)
    if not mgr or not mgr.employee_id:
        return _empty_response(budgets_enabled)

    # Find subordinates
    sub_stmt = select(Employee.employee_id).where(Employee.reporting_manager_id == mgr.employee_id)
    sub_emp_ids = (await db.execute(sub_stmt)).scalars().all()
    if not sub_emp_ids:
        return _empty_response(budgets_enabled)

    user_stmt = select(User.id).where(User.employee_id.in_(sub_emp_ids))
    team_user_ids = (await db.execute(user_stmt)).scalars().all()

    if not team_user_ids:
        return _empty_response(budgets_enabled)

    team_monthly_budget: float | None = None
    budget_source: str | None = None
    if budgets_enabled:
        effective_budget, budget_source = await get_effective_budget(current_user_id, db)
        team_monthly_budget = float(effective_budget) if effective_budget is not None else None

    # Aggregate spend by month for the last 6 months
    today = today_ist()
    six_months_ago = today - relativedelta(months=5)
    start_date = date(six_months_ago.year, six_months_ago.month, 1)

    # Same rule as the Team Spend page: only approved claims (ready for payment or paid), by the
    # month they were submitted — so Home's chart and that page always agree.
    expenses_result = await db.execute(
        select(ClaimDraft.submitted_at, ClaimExpense.amount, ClaimExpense.category_name)
        .join(ClaimExpense, ClaimExpense.claim_id == ClaimDraft.id)
        .where(
            ClaimDraft.employee_user_id.in_(team_user_ids),
            ClaimDraft.status.in_(["READY_FOR_PAYMENT", "PAID"]),
            ClaimDraft.submitted_at.is_not(None),
            func.date(ClaimDraft.submitted_at) >= start_date,
        )
    )
    expenses = expenses_result.all()

    # Process spend by month
    monthly_totals = {}
    for i in range(6):
        d = start_date + relativedelta(months=i)
        month_label = d.strftime("%b")
        monthly_totals[month_label] = {"month": month_label, "budget": team_monthly_budget, "spend": 0}

    category_totals = {}

    for submitted_at, amount, cat_name in expenses:
        month_label = submitted_at.strftime("%b")
        if month_label in monthly_totals:
            monthly_totals[month_label]["spend"] += float(amount)
        
        if cat_name not in category_totals:
            category_totals[cat_name] = 0
        category_totals[cat_name] += float(amount)

    spend_by_month = list(monthly_totals.values())
    
    # Sort categories by spend descending
    sorted_cats = sorted([{"name": k, "value": v} for k, v in category_totals.items()], key=lambda x: x["value"], reverse=True)
    
    return {
        "spend_by_month": spend_by_month,
        "spend_by_category": sorted_cats,
        "budgets_enabled": budgets_enabled,
        "team_monthly_budget": team_monthly_budget,
        "budget_source": budget_source,
    }
