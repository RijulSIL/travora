from datetime import date, datetime, time
from decimal import Decimal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rbac import get_current_claims, is_manager
from app.models.auth import Delegation, Role, User
from app.schemas.me import (
    AutoApproveThresholdIn,
    BankDetailsIn,
    DelegationIn,
    DelegationOut,
    MeCountsOut,
    MeOut,
    MyPolicyLimitsOut,
    TourOutcomeIn,
    TourStateOut,
    TravellerProfileIn,
)
from app.services.audit_service import log_event
from app.services.claim_submission_rules import parse_auto_approve_threshold
from app.services.me_service import build_me_counts, build_me_profile, build_my_policy_limits
from app.services.workflow_service import get_workflow_config

router = APIRouter(tags=["me"])

# A delegation's last moment: the end of its Until day (whole seconds — the column rounds
# fractions, and 23:59:59.999999 would round into the next day).
DELEGATION_DAY_END = time(23, 59, 59)


@router.get("/me", response_model=MeOut)
async def read_me(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> MeOut:
    try:
        return await build_me_profile(int(claims["sub"]), db)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found") from None


@router.get("/me/counts", response_model=MeCountsOut)
async def read_my_counts(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> MeCountsOut:
    """Just the sidebar's counts — what the app re-checks after every action and every 30
    seconds, so they go down as soon as something's decided (and up when something new arrives)."""
    user = await db.get(User, int(claims["sub"]))
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return MeCountsOut(**await build_me_counts(user, db))


@router.post("/me/id-proof")
async def upload_my_id_proof(
    file: UploadFile = File(...),
    claims: dict = Depends(get_current_claims),
) -> dict:
    """Upload a copy of your ID for your traveller profile; PUT /me/traveller-profile then refers
    to it by `ref`. Stored like a travel request's ID, so requests can reuse the same file."""
    from app.services.travel_id_proof_service import store_id_proof

    return await store_id_proof(int(claims["sub"]), file)


@router.get("/me/id-proof")
async def download_my_id_proof(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The ID copy saved on your own profile."""
    from app.core import storage as file_storage
    from app.services.travel_id_proof_service import read_id_proof

    user = await db.get(User, int(claims["sub"]))
    content = await read_id_proof(user.id, user.id_proof_ref) if user else None
    if content is None:
        raise HTTPException(status_code=404, detail="No ID is saved on your profile")
    return file_storage.file_response(
        content,
        media_type=user.id_proof_content_type or "application/octet-stream",
        filename=user.id_proof_filename or user.id_proof_ref,
        inline=True,
    )


@router.put("/me/traveller-profile", response_model=MeOut)
async def save_traveller_profile(
    payload: TravellerProfileIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> MeOut:
    """Your meal preference and ID: asked for once after your first sign-in (the app waits for
    them), and changeable on My profile. New travel requests are filled in from them."""
    from app.services.travel_id_proof_service import (
        clean_meal_preference,
        clean_traveller_id,
        save_traveller_id_to_profile,
    )

    user_id = int(claims["sub"])
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    meal = clean_meal_preference(payload.meal_preference)
    ident = await clean_traveller_id(
        user_id, payload.id_name, payload.id_type, payload.id_proof_ref, payload.id_proof_filename
    )
    old = {"meal_preference": user.meal_preference, "id_name": user.id_name, "id_type": user.id_type}
    user.meal_preference = meal
    save_traveller_id_to_profile(user, ident)
    await log_event(
        entity_type="user",
        entity_id=str(user_id),
        action="traveller_profile_saved",
        actor_id=user_id,
        old=old,
        new={"meal_preference": meal, "id_name": ident["id_name"], "id_type": ident["id_type"]},
        db=db,
    )
    await db.commit()
    try:
        return await build_me_profile(user_id, db)
    except ValueError:
        raise HTTPException(status_code=404, detail="User not found") from None


@router.get("/me/bank-details")
async def read_my_bank_details(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Your bank account for your claims' payments, as saved (None until you give it), and whether
    your account is linked to an employee record (they can't be saved without one)."""
    from app.services import bank_details_service as bank

    user = await db.get(User, int(claims["sub"]))
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    details = await bank.saved_details(user.id, db)
    return {
        "details": _mine(bank, details),
        "can_save": await bank.employee_of(user, db) is not None,
        "banks_by_ifsc": bank.BANKS_BY_IFSC,
    }


def _mine(bank, details: dict | None) -> dict | None:
    """Your own details in full, with the copy's ref — so changing them can keep the same copy."""
    shown = bank.shown(details, full=True)
    return {**shown, "proof_ref": details["proof_ref"]} if shown else None


@router.put("/me/bank-details")
async def save_my_bank_details(
    payload: BankDetailsIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Save your bank account: asked for on the Submit step of your first claim (every claim needs
    it) and changeable here. Claims not yet paid are paid to the account saved last."""
    from app.services import bank_details_service as bank

    user_id = int(claims["sub"])
    details = await bank.save_details(user_id, payload.model_dump(), db)
    await db.commit()
    return {"details": _mine(bank, details), "can_save": True, "banks_by_ifsc": bank.BANKS_BY_IFSC}


@router.post("/me/bank-details/proof")
async def upload_my_bank_proof(
    file: UploadFile = File(...),
    claims: dict = Depends(get_current_claims),
) -> dict:
    """Upload a cancelled cheque or the passbook's front page; PUT /me/bank-details refers to it."""
    from app.services.bank_details_service import store_bank_proof

    return await store_bank_proof(int(claims["sub"]), file)


@router.get("/me/bank-details/proof")
async def download_my_bank_proof(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """The cancelled cheque / passbook copy saved with your current bank details."""
    from app.core import storage as file_storage
    from app.services import bank_details_service as bank

    found = await bank.read_bank_proof(await bank.saved_details(int(claims["sub"]), db))
    if found is None:
        raise HTTPException(status_code=404, detail="No cheque or passbook copy is saved")
    content, media_type, filename = found
    return file_storage.file_response(content, media_type=media_type, filename=filename, inline=True)


@router.post("/me/traveller-profile/skip", response_model=MeOut)
async def skip_traveller_profile(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> MeOut:
    """"Skip for now" on the travel details screen after the first sign-in: it won't stop them
    again. They add their meal preference and ID on My profile when they like (until then each
    travel request asks for the ID)."""
    from app.core.timezone import now_ist

    user_id = int(claims["sub"])
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.traveller_setup_skipped_at is None:
        user.traveller_setup_skipped_at = now_ist()
        await log_event(
            entity_type="user",
            entity_id=str(user_id),
            action="traveller_profile_skipped",
            actor_id=user_id,
            old=None,
            new={"traveller_setup_skipped_at": user.traveller_setup_skipped_at.isoformat()},
            db=db,
        )
        await db.commit()
    return await build_me_profile(user_id, db)


@router.post("/me/tours/{tour}", response_model=TourStateOut)
async def record_my_tour(
    tour: str,
    payload: TourOutcomeIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> TourStateOut:
    """They finished or skipped a welcome tour, so it won't start by itself again (it can still be
    replayed from the account menu)."""
    from app.services.onboarding_tour_service import available_tours, pending_tours, record_tour

    user = await db.get(User, int(claims["sub"]))
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    record_tour(user, tour, payload.outcome)
    await db.commit()
    return TourStateOut(pending_tours=pending_tours(user), available_tours=available_tours(user))


@router.get("/me/policy-limits", response_model=MyPolicyLimitsOut)
async def read_my_policy_limits(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> MyPolicyLimitsOut:
    return await build_my_policy_limits(int(claims["sub"]), db)


@router.patch("/me/auto-approve-threshold", response_model=MeOut)
async def update_auto_approve_threshold(
    payload: AutoApproveThresholdIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
) -> MeOut:
    user_id = int(claims["sub"])
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if not is_manager(user):
        raise HTTPException(
            status_code=403,
            detail="Only managers can set a personal auto-approve threshold",
        )

    if payload.threshold is not None:
        cfg = await get_workflow_config(db)
        ceiling = parse_auto_approve_threshold(cfg)
        if payload.threshold > ceiling:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Your threshold cannot exceed the org-wide auto-approve ceiling of "
                    f"₹{ceiling.quantize(Decimal('0.01'))}, set by your administrator."
                ),
            )

    user.auto_approve_threshold = payload.threshold
    await db.commit()

    try:
        return await build_me_profile(user_id, db)
    except ValueError:
        raise HTTPException(status_code=404, detail="User not found") from None


@router.get("/me/delegations", response_model=list[DelegationOut])
async def list_delegations(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
):
    user_id = int(claims["sub"])
    result = await db.execute(
        select(Delegation)
        .where(Delegation.delegator_id == user_id)
        .order_by(Delegation.start_date.desc())
    )
    delegations = result.scalars().all()
    
    out = []
    for d in delegations:
        delegatee = await db.get(User, d.delegatee_id)
        out.append(
            DelegationOut(
                id=d.id,
                delegator_id=d.delegator_id,
                delegatee_id=d.delegatee_id,
                delegatee_name=delegatee.full_name if delegatee else None,
                delegatee_email=delegatee.email if delegatee else None,
                start_date=d.start_date.date().isoformat(),
                end_date=d.end_date.date().isoformat(),
                is_active=d.is_active,
                created_at=d.created_at.isoformat(),
            )
        )
    return out


@router.post("/me/delegations", response_model=DelegationOut)
async def create_delegation(
    payload: DelegationIn,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
):
    from app.services.delegation_service import is_delegation_enabled
    from app.services.permission_config_service import get_effective_delegatable_permissions

    if not await is_delegation_enabled(db):
        raise HTTPException(status_code=409, detail="Delegation is currently disabled by your administrator")

    user_id = int(claims["sub"])
    delegator = await db.get(User, user_id)
    if delegator is None:
        raise HTTPException(status_code=404, detail="User not found")
    delegatable = await get_effective_delegatable_permissions(db)
    # A manager (whatever the role) has a manager queue worth handing over too.
    manager_queue = is_manager(delegator) and bool(delegatable.get(Role.REPORTING_MANAGER, set()))
    if not delegatable.get(delegator.role, set()) and not manager_queue:
        raise HTTPException(status_code=403, detail="Delegation is not available for your role")

    if user_id == payload.delegatee_id:
        raise HTTPException(status_code=400, detail="Cannot delegate to yourself")

    delegatee = await db.get(User, payload.delegatee_id)
    if not delegatee:
        raise HTTPException(status_code=404, detail="Delegatee not found")
    if not delegatee.is_active:
        raise HTTPException(
            status_code=422,
            detail=f"{delegatee.full_name or delegatee.email} is deactivated, so they can't cover for you",
        )

    # Whole days: from the start of the first day to the end of the last, so From = Until covers
    # that one day. Only the date is read ("2026-10-27" or the browser's "2026-10-27T00:00:00.000Z").
    try:
        start = datetime.combine(date.fromisoformat(payload.start_date.strip()[:10]), time.min)
        end = datetime.combine(date.fromisoformat(payload.end_date.strip()[:10]), DELEGATION_DAY_END)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid date format") from exc

    if end < start:
        raise HTTPException(status_code=400, detail="End date must be after start date")

    # Deactivate existing active delegations for this delegator
    active_result = await db.execute(
        select(Delegation).where(Delegation.delegator_id == user_id, Delegation.is_active)
    )
    for existing in active_result.scalars():
        existing.is_active = False

    new_del = Delegation(
        delegator_id=user_id,
        delegatee_id=payload.delegatee_id,
        start_date=start,
        end_date=end,
        is_active=True,
    )
    db.add(new_del)
    await db.commit()
    await db.refresh(new_del)

    return DelegationOut(
        id=new_del.id,
        delegator_id=new_del.delegator_id,
        delegatee_id=new_del.delegatee_id,
        delegatee_name=delegatee.full_name,
        delegatee_email=delegatee.email,
        start_date=new_del.start_date.date().isoformat(),
        end_date=new_del.end_date.date().isoformat(),
        is_active=new_del.is_active,
        created_at=new_del.created_at.isoformat(),
    )


@router.delete("/me/delegations/{delegation_id}")
async def delete_delegation(
    delegation_id: int,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
):
    user_id = int(claims["sub"])
    delegation = await db.get(Delegation, delegation_id)
    if not delegation or delegation.delegator_id != user_id:
        raise HTTPException(status_code=404, detail="Delegation not found")
        
    await db.delete(delegation)
    await db.commit()
    return {"status": "ok"}


@router.get("/me/users-search")
async def search_users(
    q: str,
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
):
    if not q or len(q) < 2:
        return []
    
    # Exclude current user from search
    user_id = int(claims["sub"])
    
    result = await db.execute(
        select(User.id, User.email, User.full_name)
        .where(
            User.id != user_id,
            User.is_active,
            (User.full_name.ilike(f"%{q}%")) | (User.email.ilike(f"%{q}%"))
        )
        .limit(10)
    )
    users = result.all()

    return [
        {"id": u.id, "email": u.email, "full_name": u.full_name}
        for u in users
    ]


@router.get("/me/org-chart")
async def get_org_chart(
    claims: dict = Depends(get_current_claims),
    db: AsyncSession = Depends(get_db),
):
    """Just the viewer's own reporting line — their manager chain up to the top, plus
    their own subtree of reports. Not the whole company: other branches (peers' teams,
    unrelated departments) are deliberately left out. Visible to anyone above a plain
    individual contributor (managers, HR, finance, leadership, admin roles), but not to
    the EMPLOYEE role. Fields are limited to name/designation/department — nothing from
    Employee that's sensitive (bank details, cost centre, office location)."""
    from app.models.employee import Employee

    user = await db.get(User, int(claims["sub"]))
    # Employees with the Manager setting count as managers here.
    if Role(claims.get("role")) == Role.EMPLOYEE and not is_manager(user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not available for this role")

    if user is None or not user.employee_id:
        return {"roots": []}

    employees = (await db.execute(select(Employee).where(Employee.is_active.is_(True)))).scalars().all()
    by_id = {e.employee_id: e for e in employees}
    viewer = by_id.get(user.employee_id)
    if viewer is None:
        return {"roots": []}

    children_by_manager: dict[str | None, list[Employee]] = {}
    for e in employees:
        parent_id = e.reporting_manager_id if e.reporting_manager_id in by_id else None
        children_by_manager.setdefault(parent_id, []).append(e)

    def build_node(emp: Employee, ancestors: set[str], *, is_viewer: bool = False) -> dict:
        node = {
            "employee_id": emp.employee_id,
            "full_name": emp.full_name,
            "designation": emp.designation,
            "department": emp.department,
            "is_viewer": is_viewer,
            "children": [],
        }
        # Guard against a malformed reporting_manager_id cycle in the underlying HR data
        # turning this into infinite recursion.
        if emp.employee_id in ancestors:
            return node
        next_ancestors = ancestors | {emp.employee_id}
        for child in sorted(children_by_manager.get(emp.employee_id, []), key=lambda c: c.full_name):
            node["children"].append(build_node(child, next_ancestors))
        return node

    # Walk up the reporting chain (closest manager first), same cycle guard as above.
    chain: list[Employee] = []
    seen = {viewer.employee_id}
    curr = viewer
    while curr.reporting_manager_id and curr.reporting_manager_id in by_id and curr.reporting_manager_id not in seen:
        mgr = by_id[curr.reporting_manager_id]
        chain.append(mgr)
        seen.add(mgr.employee_id)
        curr = mgr

    node = build_node(viewer, set(), is_viewer=True)
    for ancestor in chain:
        node = {
            "employee_id": ancestor.employee_id,
            "full_name": ancestor.full_name,
            "designation": ancestor.designation,
            "department": ancestor.department,
            "is_viewer": False,
            "children": [node],
        }
    return {"roots": [node]}
