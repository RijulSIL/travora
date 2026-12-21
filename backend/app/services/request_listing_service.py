"""Every travel request (and change to one) and relocation request, as rows for All Requests — the one list of claims
and requests that replaced Stuck items (IT Admin, "override_approvals"). Claims come from the claims
list itself (GET /claims?all_claims=true); which items are waiting on an approver, from the override
service's list (GET /admin/overrides). The page puts the three together."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import travel_ref
from app.core.timezone import format_date, today_ist
from app.models.auth import User
from app.models.relocation import RelocationRequest
from app.models.travel_request import TravelRequest, TravelRequestLeg
from app.services.relocation_service import relocation_ref


def trip_summary(req: TravelRequest, legs: list[TravelRequestLeg]) -> str:
    """'Delhi → Mumbai · 18/12/2026'; a multi-city trip's whole route, whose own from/to are empty
    (same as Stuck items showed it — override_service._trip_summary)."""
    if req.to_city:
        return " · ".join(p for p in (f"{req.from_city} → {req.to_city}", format_date(req.travel_date)) if p)
    if not legs:
        return "Travel request"
    cities = [legs[0].from_city] + [leg.to_city for leg in legs]
    return f"{' → '.join(cities)} · {format_date(legs[0].travel_date)}"


async def travel_and_relocation_rows(db: AsyncSession) -> list[dict]:
    """Newest first within each kind. A handful of queries whatever the count — not one per row."""
    travel = (await db.execute(select(TravelRequest).order_by(TravelRequest.id.desc()))).scalars().all()
    moves = (await db.execute(select(RelocationRequest).order_by(RelocationRequest.id.desc()))).scalars().all()

    user_ids = {r.employee_user_id for r in travel} | {r.employee_user_id for r in moves}
    users: dict[int, User] = {}
    if user_ids:
        users = {u.id: u for u in (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars()}

    # Every trip's legs, in one query: a multi-city trip's route, and each trip's last travel date
    # (how long IT admin can still edit it — admin_edit_service.travel_edit_blocked).
    legs: dict[int, list[TravelRequestLeg]] = defaultdict(list)
    if travel:
        rows = await db.execute(
            select(TravelRequestLeg)
            .where(TravelRequestLeg.travel_request_id.in_([r.id for r in travel]))
            .order_by(TravelRequestLeg.travel_request_id, TravelRequestLeg.leg_sequence)
        )
        for leg in rows.scalars():
            legs[leg.travel_request_id].append(leg)

    def person(user_id: int) -> dict:
        user = users.get(user_id)
        return {
            "employee_user_id": user_id,
            "employee_name": (user.full_name or user.email) if user else None,
            "employee_id": user.employee_id if user else None,
        }

    from app.services.admin_edit_service import travel_edit_blocked
    from app.services.trip_issue_service import issue_brief, latest_issues_for

    today = today_ist()
    # Each trip's newest reported issue (trip_issue_service): IT Admin reopens or closes it here.
    issues = await latest_issues_for([r.id for r in travel], db)
    out = [
        {
            "kind": "travel",
            "item_id": req.id,
            "reference": travel_ref(req),
            **person(req.employee_user_id),
            "summary": trip_summary(req, legs[req.id]),
            "status": req.status,
            "submitted_at": req.requested_at,
            "amount": None,
            # Why IT admin can't edit it (None: they can) — the same rule the edit itself checks.
            "admin_edit_blocked": travel_edit_blocked(req, legs[req.id], today),
            "issue": issue_brief(issues.get(req.id)),
        }
        for req in travel
    ]
    # Changes to trips (travel_change_service): each its own row, under its trip's reference.
    from app.models.travel_change import TravelRequestChange
    from app.services.travel_change_service import diff_lines

    changes = (await db.execute(select(TravelRequestChange).order_by(TravelRequestChange.id.desc()))).scalars().all()
    missing = {c.employee_user_id for c in changes} - set(users)
    if missing:
        users.update({u.id: u for u in (await db.execute(select(User).where(User.id.in_(missing)))).scalars()})
    out += [
        {
            "kind": "travel_change",
            "item_id": change.id,
            "reference": change.reference,
            "travel_request_id": change.travel_request_id,
            **person(change.employee_user_id),
            "summary": "; ".join(diff_lines(change.diff or [])[:3]) or "Change to the trip",
            "status": change.status,
            "submitted_at": change.created_at,
            "amount": None,
        }
        for change in changes
    ]
    out += [
        {
            "kind": "relocation",
            "item_id": row.id,
            "reference": relocation_ref(row),
            **person(row.employee_user_id),
            "summary": f"{row.origin_city} → {row.destination_city}",
            "status": row.status,
            "submitted_at": row.created_at,
            "amount": row.estimated_amount,
        }
        for row in moves
    ]
    return out
