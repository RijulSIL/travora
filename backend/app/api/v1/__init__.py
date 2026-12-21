from fastapi import APIRouter

from app.api.v1 import (
    advances_api,
    auth,
    claim_workflow,
    claims,
    exceptions_api,
    finance_reporting,
    health,
    holiday_calendar,
    invoices,
    manager_analytics,
    me,
    notifications_admin,
    permission_matrix_admin,
    public_agent_messages,
    public_travel_booking,
    relocation,
    travel_booking,
    travel_changes,
    travel_requests,
    traveller_messages,
    trip_issues,
    workflow_admin,
)
from app.api.v1.admin import (
    budgets,
    claim_delete,
    company_profile,
    expense_categories,
    overrides,
    policy,
    request_edits,
    requests,
    travel_options,
    travel_request_delete,
    users,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(me.router)
api_router.include_router(manager_analytics.router)
api_router.include_router(invoices.router)
api_router.include_router(claims.router)
api_router.include_router(claim_workflow.router)
api_router.include_router(exceptions_api.router)
api_router.include_router(finance_reporting.router)
api_router.include_router(advances_api.router)
api_router.include_router(workflow_admin.router)
api_router.include_router(holiday_calendar.router)
api_router.include_router(notifications_admin.router)
api_router.include_router(travel_booking.router)
api_router.include_router(public_travel_booking.router)
api_router.include_router(public_agent_messages.router)
api_router.include_router(traveller_messages.router)
api_router.include_router(travel_changes.router)  # before travel_requests: /changes/...
api_router.include_router(travel_requests.router)
api_router.include_router(trip_issues.router)
api_router.include_router(trip_issues.admin_router)
api_router.include_router(policy.router)
api_router.include_router(users.router)
api_router.include_router(expense_categories.router)
api_router.include_router(company_profile.router)
api_router.include_router(travel_options.router)
api_router.include_router(budgets.router)
api_router.include_router(permission_matrix_admin.router)
api_router.include_router(relocation.router)
api_router.include_router(overrides.router)
api_router.include_router(claim_delete.router)
api_router.include_router(travel_request_delete.router)
api_router.include_router(requests.router)
api_router.include_router(request_edits.router)
