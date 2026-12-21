"""Aggregate /me payload: profile, queue badges, and policy hints."""

from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.timezone import today_ist
from app.models.auth import Role, User
from app.models.claim_workflow import ExceptionApproval, ExceptionRequest, ExceptionRequestStatus
from app.models.employee import Employee
from app.models.expense_category import CompanyProfile
from app.models.policy import CityGroupTier, ExpenseLimit, ImpactLevel, PolicyVersion
from app.schemas.me import ApproverScopeOut, CityTierLimitsOut, MeOut, MyPolicyLimitsOut, PolicyCapOut, TravellerIdOut
from app.services.advance_service import get_outstanding_advance, is_advances_enabled
from app.services.claim_submission_rules import claim_windows, parse_auto_approve_threshold
from app.services.microsoft_auth_service import password_login_allowed
from app.services.onboarding_tour_service import available_tours, pending_tours
from app.services.policy_engine import get_active_policy_version, get_expense_limits
from app.services.travel_id_proof_service import needs_traveller_profile, saved_traveller_id
from app.services.workflow_service import (
    DEPARTMENT_HEAD,
    department_head_scope,
    get_approver_scope,
    get_workflow_config,
    list_pending_approvals,
)

# Exception steps decided by who the person is to the employee (their manager, function head or
# department head), not by a job role: only the full check can tell.
_PERSON_STEPS = {Role.REPORTING_MANAGER.value, "FUNCTION_HEAD", DEPARTMENT_HEAD}


def could_hold_active_exception_step(approvals: list[ExceptionApproval], my_roles: set[Role]) -> bool:
    """A quick no for the sidebar count: False when the exception's current step (the first one
    pending or waiting, as _can_user_act_on_exception finds it) isn't open, or asks for a job role
    this person neither holds nor is covering for. True means "maybe" — the full check decides."""
    open_statuses = (ExceptionRequestStatus.PENDING.value, "AWAITING")
    active = next((a for a in sorted(approvals, key=lambda a: a.id) if a.status in open_statuses), None)
    if active is None or active.status != ExceptionRequestStatus.PENDING.value:
        return False
    if active.required_role in _PERSON_STEPS:
        return True
    try:
        return Role(active.required_role) in my_roles
    except ValueError:
        return False


def _fmt_inr(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'))}"


def _fmt_optional_inr(value: Decimal | None) -> str | None:
    return _fmt_inr(value) if value is not None else None


async def _current_policy_and_level(
    own_level: ImpactLevel | None, db: AsyncSession
) -> tuple[PolicyVersion | None, ImpactLevel | None]:
    """The policy version governing today (by effective-date window, same as claims use — not
    by status) and the employee's impact level *within that version*. ImpactLevel rows are
    cloned per version with new ids, so the employee's own impact_level_id can point at an
    older version's row; matching on level_code keeps this correct across versions."""
    if own_level is None:
        return None, None
    try:
        policy = await get_active_policy_version(today_ist(), db)
    except HTTPException:
        return None, None
    level = (
        await db.execute(
            select(ImpactLevel).where(
                ImpactLevel.policy_version_id == policy.id,
                func.upper(ImpactLevel.level_code) == own_level.level_code.upper(),
            )
        )
    ).scalars().first()
    return policy, level


async def build_my_policy_limits(user_id: int, db: AsyncSession) -> MyPolicyLimitsOut:
    user = await db.get(User, user_id)
    emp = await db.get(Employee, user.employee_id) if user and user.employee_id else None
    own_level = await db.get(ImpactLevel, emp.impact_level_id) if emp and emp.impact_level_id else None
    policy, level = await _current_policy_and_level(own_level, db)
    if policy is None or level is None:
        return MyPolicyLimitsOut(
            impact_level_code=own_level.level_code if own_level else None,
            impact_level_name=own_level.level_name if own_level else None,
        )

    tiers = {t.code: t for t in (await db.execute(select(CityGroupTier).order_by(CityGroupTier.id))).scalars()}
    tier_order = list(tiers)
    rows = (
        await db.execute(
            select(ExpenseLimit).where(
                ExpenseLimit.policy_version_id == policy.id, ExpenseLimit.impact_level_id == level.id
            )
        )
    ).scalars().all()
    # Deprecated tiers no longer apply to any city, so their caps would only mislead.
    rows = [r for r in rows if not (tiers.get(r.city_group) and tiers[r.city_group].is_deprecated)]
    rows.sort(key=lambda r: tier_order.index(r.city_group) if r.city_group in tiers else len(tier_order))

    def cap(row: ExpenseLimit, field: str) -> PolicyCapOut:
        return PolicyCapOut(
            amount=_fmt_optional_inr(getattr(row, f"{field}_cap")),
            is_hard_block=bool(getattr(row, f"{field}_is_hard_block")),
        )

    return MyPolicyLimitsOut(
        has_policy=True,
        policy_version=policy.version_number,
        effective_from=policy.effective_from,
        effective_to=policy.effective_to,
        impact_level_code=level.level_code,
        impact_level_name=level.level_name,
        air_eligibility=level.air_eligibility.value if level.air_eligibility else None,
        air_class_allowed=level.air_class_allowed.value if level.air_class_allowed else None,
        air_eligibility_conditions=level.air_eligibility_conditions,
        train_classes_allowed=list(level.train_classes_allowed or []),
        local_conveyance_modes=list(level.local_conveyance_modes or []),
        vehicle_rate_4w=_fmt_optional_inr(level.vehicle_rate_4w),
        vehicle_rate_2w=_fmt_optional_inr(level.vehicle_rate_2w),
        twin_sharing_mandatory=bool(level.twin_sharing_mandatory),
        city_limits=[
            CityTierLimitsOut(
                city_group=r.city_group,
                city_group_name=tiers[r.city_group].display_name if r.city_group in tiers else r.city_group,
                is_default=bool(tiers[r.city_group].is_default) if r.city_group in tiers else False,
                hotel=cap(r, "hotel"),
                food=cap(r, "food"),
                incidental=cap(r, "incidental"),
                day_visit=cap(r, "day_visit"),
            )
            for r in rows
        ],
    )


async def build_me_counts(user: User, db: AsyncSession, *, delegated_roles: set | None = None) -> dict:
    """What's waiting on this user — the sidebar's counts. Part of /me, and on its own at
    /me/counts, which the app checks after every action and every 30 seconds so the counts stay
    current without loading the whole profile again."""
    from app.core.rbac import _active_delegator_roles
    from app.services.relocation_service import list_pending_for_approver as list_pending_relocations
    from app.services.travel_request_service import (
        count_pending_travel_requests_for_desk,
        list_pending_travel_requests_for_approver,
    )
    from app.services.workflow_service import _can_user_act_on_exception

    if delegated_roles is None:
        delegated_roles = await _active_delegator_roles(user.id, db)

    pending_rows = await list_pending_approvals(user.id, db)
    # Claims at the Finance step are waiting to be paid (Payment Queue), the rest wait on a
    # decision (Pending Approvals). Someone in Finance who is also a manager has both.
    payment_rows = [row for row in pending_rows if row.get("is_payment")]
    pending_claims_count = len(pending_rows) - len(payment_rows)
    # Stage-aware, not role-gated here — the normal-flow approval chain is admin-configurable
    # and can route a stage to any role (HRBP, Finance, CEO, ...), not just Reporting Manager,
    # so this must be checked for every user the same way pending_claims_count already is above,
    # rather than pre-filtering by role and silently returning 0 for a valid approver.
    pending_travel_requests_count = len(await list_pending_travel_requests_for_approver(user.id, db))
    # Changes to approved trips wait in the same queue (travel_change_service).
    from app.services.travel_change_service import count_pending_changes_for_approver

    pending_travel_requests_count += await count_pending_changes_for_approver(user.id, db)
    # Relocation requests waiting on this user (Relocation Approval workflow — stage roles decide,
    # e.g. any Recruiter), same stage-aware check as above.
    pending_relocation_count = len(await list_pending_relocations(user.id, db))

    travel_desk_queue_count = 0
    if user.role == Role.HRBP_HR or Role.HRBP_HR in delegated_roles:
        travel_desk_queue_count = await count_pending_travel_requests_for_desk(db)

    pq_total_str: str | None = None
    if (user.role == Role.FINANCE or Role.FINANCE in delegated_roles) and payment_rows:
        total = sum(Decimal(str(row.get("amount", "0") or "0")) for row in payment_rows)
        pq_total_str = _fmt_inr(total.quantize(Decimal("0.01")))

    all_pending_exc = (
        await db.execute(
            select(ExceptionRequest).where(ExceptionRequest.status == ExceptionRequestStatus.PENDING.value)
        )
    ).scalars().all()
    # Every pending exception's steps in one query, and a step asking for a job role this person
    # can't act as is ruled out before the full check (which loads the claim or trip): this runs
    # for everyone, every 30 seconds.
    approvals_by_exc: dict[int, list[ExceptionApproval]] = defaultdict(list)
    if all_pending_exc:
        for approval in (
            await db.execute(
                select(ExceptionApproval).where(
                    ExceptionApproval.exception_request_id.in_([exc.id for exc in all_pending_exc])
                )
            )
        ).scalars():
            approvals_by_exc[approval.exception_request_id].append(approval)
    my_roles = {user.role, *delegated_roles}
    exc_pending = 0
    for exc in all_pending_exc:
        approvals = approvals_by_exc[exc.id]
        if not could_hold_active_exception_step(approvals, my_roles):
            continue
        if await _can_user_act_on_exception(user, exc, approvals, db):
            exc_pending += 1

    # Trip issues waiting for IT Admin (trip_issue_service): whoever can edit requests.
    open_trip_issues_count = 0
    from app.services.admin_edit_service import EDIT_PERMISSION
    from app.services.permission_config_service import get_effective_permission_matrix

    if EDIT_PERMISSION in (await get_effective_permission_matrix(db)).get(user.role, set()):
        from app.services.trip_issue_service import count_open_issues

        open_trip_issues_count = await count_open_issues(db)

    return {
        # Everything in the one approvals inbox (15/12/2026), policy exceptions included.
        "pending_approvals_count": (
            pending_claims_count + pending_travel_requests_count + pending_relocation_count + exc_pending
        ),
        "pending_claims_count": pending_claims_count,
        "pending_travel_requests_count": pending_travel_requests_count,
        "pending_relocation_count": pending_relocation_count,
        "payment_queue_count": len(payment_rows),
        "payment_queue_total_inr": pq_total_str,
        "exception_requests_pending_count": exc_pending,
        "travel_desk_queue_count": travel_desk_queue_count,
        "open_trip_issues_count": open_trip_issues_count,
    }


async def build_me_profile(user_id: int, db: AsyncSession) -> MeOut:
    user = await db.get(User, user_id)
    if user is None:
        raise ValueError("User not found")

    emp = await db.get(Employee, user.employee_id) if user.employee_id else None
    reporting_manager_name: str | None = None
    if emp and emp.reporting_manager_id:
        mgr_user = (
            await db.execute(select(User).where(User.employee_id == emp.reporting_manager_id))
        ).scalars().first()
        reporting_manager_name = mgr_user.full_name if mgr_user else None

    impact: ImpactLevel | None = None
    if emp and emp.impact_level_id:
        impact = await db.get(ImpactLevel, emp.impact_level_id)

    hotel_cap_group_a: str | None = None
    policy, current_level = await _current_policy_and_level(impact, db)
    if policy and current_level:
        limit_row = await get_expense_limits(policy.id, current_level.id, "A", db)
        if limit_row and limit_row.hotel_cap is not None:
            hotel_cap_group_a = _fmt_inr(limit_row.hotel_cap)

    from app.core.rbac import _active_delegator_roles, acts_as_manager, get_extra_permissions, is_manager
    from app.services.delegation_service import is_delegation_enabled
    from app.services.permission_config_service import (
        get_effective_delegatable_permissions,
        get_effective_permission_matrix,
    )

    delegated_roles = await _active_delegator_roles(user_id, db)
    delegation_feature_enabled = await is_delegation_enabled(db)
    delegatable_matrix = await get_effective_delegatable_permissions(db)
    can_create_delegation = bool(delegatable_matrix.get(user.role, set()))

    counts = await build_me_counts(user, db, delegated_roles=delegated_roles)

    company_profile = (await db.execute(select(CompanyProfile))).scalar_one_or_none()
    company_office_locations: list[str] = list(company_profile.office_locations or []) if company_profile else []

    workflow_cfg = await get_workflow_config(db)
    late_after_days, archive_after_days = claim_windows(workflow_cfg)

    # The Manager setting, on top of whatever role they have (always on for the CEO).
    user_is_a_manager = is_manager(user)

    auto_approve_threshold_str: str | None = None
    org_auto_approve_ceiling_str: str | None = None
    if user_is_a_manager:
        org_auto_approve_ceiling_str = _fmt_inr(parse_auto_approve_threshold(workflow_cfg))
        if user.auto_approve_threshold is not None:
            auto_approve_threshold_str = _fmt_inr(user.auto_approve_threshold)

    is_acting_delegate = bool(delegated_roles)

    # Union of the user's own role and every role they're currently delegate-covering — a
    # delegate should see nav/page content for whatever the role(s) they're covering are
    # actually wired into, same as the nav injection already does for DELEGATABLE_NAV_BY_ROLE.
    own_scope = await get_approver_scope(user.role, db)
    scope_categories = set(own_scope["claim_categories"])
    # A Finance step is always the paying step (Payment Queue), never a decision, so Finance's
    # own routes don't count as claim approvals: those come from being a manager, a department
    # head, or another role's step.
    def _decides(role) -> bool:
        return getattr(role, "value", role) != Role.FINANCE.value

    claim_approvals = bool(scope_categories) and _decides(user.role)
    scope_travel_request = own_scope["travel_request"]
    scope_exceptions = set(own_scope["exceptions"])
    scope_relocation = own_scope["relocation"]
    for delegated_role in delegated_roles:
        d_scope = await get_approver_scope(delegated_role, db)
        claim_approvals = claim_approvals or (bool(d_scope["claim_categories"]) and _decides(delegated_role))
        scope_categories |= set(d_scope["claim_categories"])
        scope_travel_request = scope_travel_request or d_scope["travel_request"]
        scope_exceptions |= set(d_scope["exceptions"])
        scope_relocation = scope_relocation or d_scope["relocation"]
    # Being a manager (or covering for one) adds the manager step's routes.
    if user.role != Role.REPORTING_MANAGER and await acts_as_manager(user_id, db):
        m_scope = await get_approver_scope(Role.REPORTING_MANAGER, db)
        claim_approvals = claim_approvals or bool(m_scope["claim_categories"])
        scope_categories |= set(m_scope["claim_categories"])
        scope_travel_request = scope_travel_request or m_scope["travel_request"]
        scope_exceptions |= set(m_scope["exceptions"])
    # A department head approves their department's items whatever their own role's routes are.
    head_scope = await department_head_scope(user, db)
    claim_approvals = claim_approvals or bool(head_scope["claim_categories"])
    scope_categories |= set(head_scope["claim_categories"])
    scope_travel_request = scope_travel_request or head_scope["travel_request"]
    scope_exceptions |= set(head_scope["exceptions"])
    from app.services.policy_engine import policy_versions_awaiting

    approver_scope = ApproverScopeOut(
        claims=bool(scope_categories),
        claim_approvals=claim_approvals,
        claim_categories=sorted(scope_categories),
        travel_request=scope_travel_request,
        exceptions=sorted(scope_exceptions),
        relocation=scope_relocation,
        policy=len(await policy_versions_awaiting(user, db)),
    )

    # The single source the frontend trusts for "can I see/use this page" — replaces its own
    # previously-hardcoded copy of PERMISSION_MATRIX/DELEGATABLE_PERMISSIONS (see
    # permission_config_service.py). Already delegation-merged, same as approver_scope above.
    effective_matrix = await get_effective_permission_matrix(db)
    own_permissions = set(effective_matrix.get(user.role, set()))
    permissions = own_permissions | await get_extra_permissions(user_id, db)
    # Advances turned off (Admin -> Company Profile): nobody gets the Advances page, whatever the
    # Role Permissions say — the setting there is kept for when they're turned back on.
    advances_enabled = await is_advances_enabled(db)
    if not advances_enabled:
        permissions.discard("process_advances")
    permissions = sorted(permissions)

    saved_id = await saved_traveller_id(user)
    return MeOut(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role.value,
        employee_id=user.employee_id or None,
        impact_level_code=impact.level_code if impact else None,
        impact_level_name=impact.level_name if impact else None,
        designation=emp.designation if emp else None,
        department=emp.department if emp else None,
        office_location=emp.office_location if emp else None,
        reporting_manager_id=emp.reporting_manager_id if emp else None,
        reporting_manager_name=reporting_manager_name,
        **counts,
        hotel_cap_group_a=hotel_cap_group_a,
        company_office_locations=company_office_locations,
        workflow_claim_late_after_days=late_after_days,
        workflow_claim_archive_after_days=archive_after_days,
        is_acting_delegate=is_acting_delegate,
        delegated_roles=[r.value for r in delegated_roles],
        delegation_feature_enabled=delegation_feature_enabled,
        can_create_delegation=can_create_delegation
        or (user_is_a_manager and bool(delegatable_matrix.get(Role.REPORTING_MANAGER, set()))),
        is_manager=user_is_a_manager,
        # Not asked to set a password once passwords are off for them (Microsoft sign-in only).
        must_change_password=bool(user.must_change_password) and password_login_allowed(user.email),
        password_login=password_login_allowed(user.email),
        # The setup screen after the first sign-in, unless they chose "Skip for now" on it.
        needs_traveller_profile=user.traveller_setup_skipped_at is None
        and await needs_traveller_profile(user, saved_id),
        meal_preference=user.meal_preference,
        traveller_id=TravellerIdOut(**saved_id) if saved_id else None,
        pending_tours=pending_tours(user),
        available_tours=available_tours(user),
        auto_approve_enabled=settings.auto_approve_enabled,
        auto_approve_threshold=auto_approve_threshold_str,
        org_auto_approve_ceiling=org_auto_approve_ceiling_str,
        approver_scope=approver_scope,
        permissions=permissions,
        advances_enabled=advances_enabled,
        outstanding_advance=_fmt_inr(await get_outstanding_advance(user.id, db)) if advances_enabled else "0.00",
    )
