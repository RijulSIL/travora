from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.claim_workflow import ExceptionRequest, ExceptionRequestStatus
from app.models.employee import Employee
from app.models.policy import AirEligibility
from app.models.reimbursement import ClaimDraft, ClaimExpense
from app.services.policy_engine import policy_level
from app.services.workflow_service import get_workflow_config, is_exception_enabled


async def detect_claim_exceptions(claim: ClaimDraft, expenses: list[ClaimExpense], db: AsyncSession) -> list[dict]:
    exceptions = []
    cfg = await get_workflow_config(db)

    # 1. Room Rent Deviation
    for exp in expenses:
        if "hotel" in exp.category_name.lower() or "accommodation" in exp.category_name.lower():
            if exp.policy_status in ("HARD_BLOCK", "SOFT_FLAG") and is_exception_enabled(cfg, "ROOM_RENT_DEVIATION"):
                exceptions.append({
                    "type": "ROOM_RENT_DEVIATION",
                    "description": f"Hotel expense of {exp.amount} exceeds policy cap of {exp.cap_amount}."
                })

    # 1b. Day Visit External Meeting Expenses exceeding policy cap
    for exp in expenses:
        if (
            "day" in exp.category_name.lower()
            and exp.policy_status in ("HARD_BLOCK", "SOFT_FLAG")
            and is_exception_enabled(cfg, "DAY_VISIT_EXTERNAL_MEETING")
        ):
            exceptions.append({
                "type": "DAY_VISIT_EXTERNAL_MEETING",
                "description": f"Day visit expense of {exp.amount} exceeds policy cap of {exp.cap_amount}."
            })

    # 2. Air Travel for Level 5/6 (or conditional/no eligibility)
    user = await db.get(User, claim.employee_user_id)
    if user and user.employee_id:
        emp = await db.get(Employee, user.employee_id)
        if emp and emp.impact_level_id:
            # As the policy version governing the trip has the level.
            impact = await policy_level(emp.impact_level_id, claim.departure_date, db)
            if impact:
                # Check for air travel in expenses or linked trips
                has_air = any("air" in exp.category_name.lower() or "flight" in exp.category_name.lower() for exp in expenses)
                if (
                    has_air
                    and impact.air_eligibility in (AirEligibility.NO, AirEligibility.CONDITIONAL)
                    and is_exception_enabled(cfg, "AIR_TRAVEL_L5_L6")
                ):
                    exceptions.append({
                        "type": "AIR_TRAVEL_L5_L6",
                        "description": f"Air travel claimed by employee at {impact.level_code} level ({impact.air_eligibility.value})."
                    })

                # 3. Hired Taxi for Level 4+ (not eligible for hired taxi)
                # Local conveyance mode check
                # PRD says Hired Taxi for Level 4+ is an exception
                has_hired_taxi = any("hired taxi" in exp.category_name.lower() or "taxi" in exp.category_name.lower() for exp in expenses)
                if (
                    has_hired_taxi
                    and impact.level_code.startswith(("L4", "L5", "L6"))
                    and is_exception_enabled(cfg, "HIRED_TAXI_UNAUTHORIZED")
                ):
                    # Check if 'Hired Taxi' is in local_conveyance_modes
                    modes = impact.local_conveyance_modes or []
                    if "Hired Taxi" not in modes:
                        exceptions.append({
                            "type": "HIRED_TAXI_UNAUTHORIZED",
                            "description": f"Hired Taxi claimed by {impact.level_code} employee (not in eligible modes)."
                        })

    # 4. Tatkal Train Booking
    if is_exception_enabled(cfg, "TRAIN_TATKAL"):
        from app.models.reimbursement import ClaimInvoice, InvoiceField

        tatkal_query = select(InvoiceField).join(
            ClaimInvoice, ClaimInvoice.invoice_id == InvoiceField.invoice_id
        ).where(
            ClaimInvoice.claim_id == claim.id,
            InvoiceField.field_key == "is_tatkal",
            InvoiceField.final_value == "true"
        )
        tatkal_fields = (await db.execute(tatkal_query)).scalars().all()

        if len(tatkal_fields) > 0:
            exceptions.append({
                "type": "TRAIN_TATKAL",
                "description": "Tatkal train booking explicitly flagged on invoice. Requires Function Head approval."
            })

    return exceptions

async def trigger_exceptions_if_needed(claim: ClaimDraft, expenses: list[ClaimExpense], db: AsyncSession) -> bool:
    """Detects and creates exception requests. Returns True if exceptions were created."""
    exception_defs = await detect_claim_exceptions(claim, expenses, db)
    if not exception_defs:
        return False
        
    for edef in exception_defs:
        # Check if already exists for this claim. No DB constraint enforces one row per
        # (claim, type) — a duplicate can and did occur here (two exception requests of the
        # same type submitted close together) — so this must tolerate more than one match
        # rather than crash the whole submission on scalar_one_or_none().
        existing = await db.execute(
            select(ExceptionRequest).where(
                ExceptionRequest.claim_id == claim.id,
                ExceptionRequest.exception_type == edef["type"]
            )
        )
        if existing.scalars().first():
            continue
            
        req = ExceptionRequest(
            claim_id=claim.id,
            requested_by_user_id=claim.employee_user_id,
            exception_type=edef["type"],
            exception_types=[edef["type"]],
            description=edef["description"],
            status=ExceptionRequestStatus.PENDING.value
        )
        db.add(req)
        
    await db.flush()
    return True
