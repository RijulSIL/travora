import calendar
import io
import json
import logging
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import xlsxwriter
from fastapi import HTTPException
from fpdf import FPDF
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csv_safe import SafeDictWriter
from app.core.references import trip_ref
from app.core.timezone import (
    EXCEL_DATE_FORMAT,
    EXCEL_DATETIME_FORMAT,
    format_date,
    format_datetime,
    now_ist,
)
from app.models.auth import Role, User
from app.models.claim_workflow import ClaimApprovalStage, ExceptionApproval, ExceptionRequest
from app.models.employee import AuditLog, Employee
from app.models.finance import ERPLedgerEntry, ERPPostStatus, ScheduledReport, ScheduleFrequency
from app.models.policy import ImpactLevel
from app.models.reimbursement import (
    VEHICLE_CAB,
    ClaimDraft,
    ClaimExpense,
    ClaimInvoice,
    ClaimStatus,
    ClaimVehicleTrip,
    Invoice,
    InvoiceLineItem,
)
from app.models.travel_booking import TravelTrip
from app.models.travel_request import TravelRequest, TravelRequestLeg
from app.schemas.finance_reporting import FinanceFilterParams, ReportScheduleIn
from app.services.audit_service import check_audit_chain, log_event
from app.services.notification_service import send_group_email

logger = logging.getLogger(__name__)


def _date_bounds(from_date: date | None, to_date: date | None) -> tuple[datetime | None, datetime | None]:
    start = datetime.combine(from_date, datetime.min.time()) if from_date else None
    end = datetime.combine(to_date, datetime.max.time()) if to_date else None
    return start, end


def _zero_decimal() -> Decimal:
    return Decimal("0.00")


async def get_gst_summary(filters: FinanceFilterParams, db: AsyncSession) -> dict:
    employee_level = await _resolve_employee_level(filters.employee_level or filters.impact_level, db)
    start, end = _date_bounds(filters.from_date, filters.to_date)
    conditions = [
        ClaimDraft.status.in_([ClaimStatus.READY_FOR_PAYMENT.value, ClaimStatus.PAID.value])
    ]
    if start:
        conditions.append(ClaimDraft.created_at >= start)
    if end:
        conditions.append(ClaimDraft.created_at <= end)
    if filters.department:
        conditions.append(Employee.department == filters.department)
    if filters.office_location:
        conditions.append(Employee.office_location == filters.office_location)
    if employee_level:
        conditions.append(ImpactLevel.level_code == employee_level)
    if filters.expense_category:
        conditions.append(func.lower(func.coalesce(InvoiceLineItem.category_name, "")) == filters.expense_category.lower())

    query = (
        select(
            func.coalesce(func.sum(InvoiceLineItem.taxable_value), 0),
            func.coalesce(func.sum(InvoiceLineItem.cgst), 0),
            func.coalesce(func.sum(InvoiceLineItem.sgst), 0),
            func.coalesce(func.sum(InvoiceLineItem.igst), 0),
        )
        .select_from(ClaimDraft)
        .outerjoin(Employee, Employee.employee_id == ClaimDraft.employee_id)
        .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
        .outerjoin(ClaimInvoice, ClaimInvoice.claim_id == ClaimDraft.id)
        .outerjoin(Invoice, Invoice.id == ClaimInvoice.invoice_id)
        .outerjoin(InvoiceLineItem, InvoiceLineItem.invoice_id == Invoice.id)
    )
    if conditions:
        query = query.where(and_(*conditions))
    taxable_value, cgst, sgst, igst = (await db.execute(query)).one()

    eligible_query = (
        select(
            func.coalesce(
                func.sum(InvoiceLineItem.cgst + InvoiceLineItem.sgst + InvoiceLineItem.igst),
                0,
            )
        )
        .select_from(ClaimDraft)
        .join(Employee, Employee.employee_id == ClaimDraft.employee_id, isouter=True)
        .join(ImpactLevel, ImpactLevel.id == Employee.impact_level_id, isouter=True)
        .join(ClaimInvoice, ClaimInvoice.claim_id == ClaimDraft.id)
        .join(Invoice, Invoice.id == ClaimInvoice.invoice_id)
        .join(InvoiceLineItem, InvoiceLineItem.invoice_id == Invoice.id)
        .where(
            func.lower(func.coalesce(InvoiceLineItem.category_name, "")).notin_(
                ["commute", "personal items", "personal_item", "personal"]
            )
        )
    )
    if conditions:
        eligible_query = eligible_query.where(and_(*conditions))
    itc_eligible = (await db.execute(eligible_query)).scalar_one_or_none() or 0

    cgst_d = Decimal(str(cgst or 0))
    sgst_d = Decimal(str(sgst or 0))
    igst_d = Decimal(str(igst or 0))
    return {
        "taxable_value": Decimal(str(taxable_value or 0)),
        "cgst": cgst_d,
        "sgst": sgst_d,
        "igst": igst_d,
        "total_tax": cgst_d + sgst_d + igst_d,
        "itc_eligible_amount": Decimal(str(itc_eligible or 0)),
    }


async def get_spend_by_category(filters: FinanceFilterParams, db: AsyncSession) -> list[dict]:
    """What money is actually being spent on (Hotel, Software, Local Conveyance, ...) — driven
    by InvoiceLineItem.category_name, which is now set from Gemini's content-based
    expense_category classification when available (see reimbursement_service.
    _persist_parsed_extraction), not just a filename guess. Same claim-status/date/department
    filter convention as get_gst_summary, so the two stay consistent when sliced the same way."""
    employee_level = await _resolve_employee_level(filters.employee_level or filters.impact_level, db)
    start, end = _date_bounds(filters.from_date, filters.to_date)
    conditions = [
        ClaimDraft.status.in_([ClaimStatus.READY_FOR_PAYMENT.value, ClaimStatus.PAID.value])
    ]
    if start:
        conditions.append(ClaimDraft.created_at >= start)
    if end:
        conditions.append(ClaimDraft.created_at <= end)
    if filters.department:
        conditions.append(Employee.department == filters.department)
    if filters.office_location:
        conditions.append(Employee.office_location == filters.office_location)
    if employee_level:
        conditions.append(ImpactLevel.level_code == employee_level)
    # Trips without a bill have no invoice lines: they're added below, under their mode's category.
    trip_conditions = list(conditions)
    wanted = filters.expense_category.lower() if filters.expense_category else None
    if wanted:
        conditions.append(func.lower(func.coalesce(InvoiceLineItem.category_name, "")) == wanted)

    query = (
        select(
            func.coalesce(InvoiceLineItem.category_name, "Uncategorised"),
            func.coalesce(func.sum(InvoiceLineItem.total_amount), 0),
        )
        .select_from(ClaimDraft)
        .outerjoin(Employee, Employee.employee_id == ClaimDraft.employee_id)
        .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
        .outerjoin(ClaimInvoice, ClaimInvoice.claim_id == ClaimDraft.id)
        .outerjoin(Invoice, Invoice.id == ClaimInvoice.invoice_id)
        .outerjoin(InvoiceLineItem, InvoiceLineItem.invoice_id == Invoice.id)
        .where(InvoiceLineItem.id.is_not(None))
        .group_by(func.coalesce(InvoiceLineItem.category_name, "Uncategorised"))
        .order_by(func.sum(InvoiceLineItem.total_amount).desc())
    )
    if conditions:
        query = query.where(and_(*conditions))
    totals: dict[str, Decimal] = {}
    for name, amount in (await db.execute(query)).all():
        totals[name] = totals.get(name, Decimal("0")) + Decimal(str(amount or 0))

    from app.services.reimbursement_service import _TRIP_CATEGORY_NAMES, CAB_WITHOUT_BILL_NAME

    trip_query = (
        select(ClaimVehicleTrip.vehicle_type, func.coalesce(func.sum(ClaimVehicleTrip.amount), 0))
        .select_from(ClaimDraft)
        .join(ClaimVehicleTrip, ClaimVehicleTrip.claim_id == ClaimDraft.id)
        .outerjoin(Employee, Employee.employee_id == ClaimDraft.employee_id)
        .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
        .where(and_(*trip_conditions))
        .group_by(ClaimVehicleTrip.vehicle_type)
    )
    for vehicle_type, amount in (await db.execute(trip_query)).all():
        name = CAB_WITHOUT_BILL_NAME if vehicle_type == VEHICLE_CAB else _TRIP_CATEGORY_NAMES[vehicle_type][0]
        if wanted and name.lower() != wanted:
            continue
        totals[name] = totals.get(name, Decimal("0")) + Decimal(str(amount or 0))
    ordered = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    return [{"category": name, "amount": amount} for name, amount in ordered]


async def post_ledger_entry_to_erp(
    claim_id: int, posted_by_user_id: int, erp_system: str | None, db: AsyncSession
) -> ERPLedgerEntry:
    # Same rule as recording the payment it posts (workflow_service.record_claim_payment):
    # process_payments alone also covers Payroll.
    poster = await db.get(User, posted_by_user_id)
    if poster is None or poster.role != Role.FINANCE:
        raise HTTPException(status_code=403, detail="Only finance can post to the ERP ledger")
    claim = await db.get(ClaimDraft, claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    if claim.status != ClaimStatus.PAID:
        raise HTTPException(status_code=409, detail="Only paid claims can be posted to ERP")
    if not claim.payment_utr or not claim.payment_recorded_at:
        raise HTTPException(status_code=422, detail="Claim payment reference is missing")

    existing = await db.execute(select(ERPLedgerEntry).where(ERPLedgerEntry.claim_id == claim_id))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="ERP ledger entry already exists for this claim")

    expense_rows = await db.execute(
        select(ClaimExpense.category_name, func.coalesce(func.sum(ClaimExpense.amount), 0))
        .where(ClaimExpense.claim_id == claim_id)
        .group_by(ClaimExpense.category_name)
    )
    breakdown = {str(name): str(amount) for name, amount in expense_rows.all()}
    employee = await db.get(Employee, claim.employee_id) if claim.employee_id else None

    gst = claim.compliance_report.get("gst_summary", {}) if claim.compliance_report else {}
    taxable_value = gst.get("taxable_value", gst.get("total_taxable_value", "0"))
    entry = ERPLedgerEntry(
        claim_id=claim_id,
        employee_id=claim.employee_id,
        cost_centre=employee.cost_centre if employee else None,
        expense_category_breakdown=breakdown,
        taxable_value=Decimal(str(taxable_value)),
        cgst=Decimal(str(gst.get("cgst", "0"))),
        sgst=Decimal(str(gst.get("sgst", "0"))),
        igst=Decimal(str(gst.get("igst", "0"))),
        payment_reference=claim.payment_utr,
        payment_date=claim.payment_recorded_at,
        erp_system=erp_system,
        erp_entry_id=f"{(erp_system or 'ERP').upper()}-{claim.id}-{uuid4().hex[:8]}",
        status=ERPPostStatus.POSTED,
        posted_by_user_id=posted_by_user_id,
    )
    db.add(entry)
    await log_event(
        entity_type="erp_ledger_entry",
        entity_id=str(claim_id),
        action="erp_posted",
        actor_id=posted_by_user_id,
        old=None,
        new={
            "erp_system": erp_system,
            "erp_entry_id": entry.erp_entry_id,
            "payment_reference": claim.payment_utr,
            "taxable_value": str(entry.taxable_value),
        },
        db=db,
    )
    await db.commit()
    await db.refresh(entry)
    return entry


# TR-0064, REL-7, CLM-59 or CLM-2026-0059 (claims carry their year).
_AUDIT_REFERENCE = re.compile(r"^(TR|CLM|REL)-?(?:\d{4}-)?(\d+)$", re.IGNORECASE)
# The numbers given since 15/12/2026 (app/core/references.py): SIL-102-007 or SIL-TR-102-007.
_AUDIT_SIL_REFERENCE = re.compile(r"^SIL-(TR-)?[0-9A-Z]+-\d{3,}$", re.IGNORECASE)
_AUDIT_REFERENCE_TYPES = {"TR": "travel_request", "CLM": "claim_draft", "REL": "relocation_request"}


def _person_matches(needle: str):
    """A person whose name or email contains the text (ignoring capitals). Both are searched: a
    person with a name can still be found by their email."""
    needle = needle.lower()
    return or_(
        func.lower(func.coalesce(User.full_name, "")).contains(needle),
        func.lower(func.coalesce(User.email, "")).contains(needle),
    )


async def _audit_query(
    *,
    claim_id: str | None = None,
    employee_id: str | None = None,
    action: str | None = None,
    actor: str | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    entity_type: str | None = None,
    search: str | None = None,
    db: AsyncSession,
):
    query = select(AuditLog)
    conditions = []
    if claim_id:
        conditions.append(AuditLog.entity_id == claim_id)
    if employee_id:
        conditions.append(AuditLog.entity_id == employee_id)
    if action:
        conditions.append(AuditLog.action == action)
    if entity_type:
        conditions.append(AuditLog.entity_type == entity_type)
    if actor or search:
        query = query.outerjoin(User, User.id == AuditLog.actor_id)
    if actor:
        needle = actor.strip()
        if needle.isdigit():
            conditions.append(AuditLog.actor_id == int(needle))
        else:
            conditions.append(_person_matches(needle))
    if search and search.strip():
        needle = search.strip()
        reference = _AUDIT_REFERENCE.match(needle)
        sil = _AUDIT_SIL_REFERENCE.match(needle)
        if sil:
            # "SIL-102-007" / "SIL-TR-102-007": that one claim or travel request.
            if sil.group(1):
                found = await db.scalar(select(TravelRequest.id).where(TravelRequest.reference == needle.upper()))
                kind = "travel_request"
            else:
                found = await db.scalar(select(ClaimDraft.id).where(ClaimDraft.claim_reference == needle.upper()))
                kind = "claim_draft"
            conditions.append(AuditLog.entity_type == kind)
            conditions.append(AuditLog.entity_id == (str(found) if found is not None else "-"))
        elif reference:
            # "TR-0064" / "CLM-59" / "REL-7": that one record.
            conditions.append(AuditLog.entity_type == _AUDIT_REFERENCE_TYPES[reference.group(1).upper()])
            conditions.append(AuditLog.entity_id == str(int(reference.group(2))))
        else:
            # A name or email, or a number: an entry (#402), a record id or a person's id.
            number = needle.lstrip("#")
            # Entries about a matching person too (e.g. "Added a user · Aarav Mehta").
            about_people = (
                await db.execute(
                    select(User.id).where(_person_matches(needle))
                )
            ).scalars().all()
            either = [_person_matches(needle), AuditLog.entity_id == needle]
            if about_people:
                either.append(
                    and_(AuditLog.entity_type == "user", AuditLog.entity_id.in_([str(i) for i in about_people]))
                )
            if number.isdigit():
                either += [
                    AuditLog.entity_id == str(int(number)),
                    AuditLog.actor_id == int(number),
                    AuditLog.id == int(number),
                ]
            conditions.append(or_(*either))
    start, end = _date_bounds(from_date, to_date)
    if start:
        conditions.append(AuditLog.timestamp >= start)
    if end:
        conditions.append(AuditLog.timestamp <= end)
    if conditions:
        query = query.where(and_(*conditions))
    return query


async def list_audit_logs(
    *,
    claim_id: str | None,
    employee_id: str | None,
    action: str | None,
    actor: str | None,
    from_date: date | None,
    to_date: date | None,
    db: AsyncSession,
    entity_type: str | None = None,
    search: str | None = None,
    limit: int | None = 1000,
) -> list[AuditLog]:
    query = await _audit_query(
        claim_id=claim_id,
        employee_id=employee_id,
        action=action,
        actor=actor,
        from_date=from_date,
        to_date=to_date,
        entity_type=entity_type,
        search=search,
        db=db,
    )
    query = query.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
    if limit:
        query = query.limit(limit)
    return list((await db.execute(query)).scalars().all())


async def audit_actor_names(actor_ids, db: AsyncSession) -> dict[int, str]:
    ids = {actor_id for actor_id in actor_ids if actor_id}
    if not ids:
        return {}
    rows = (await db.execute(select(User.id, User.full_name, User.email).where(User.id.in_(ids)))).all()
    return {row.id: row.full_name or row.email for row in rows}


async def _audit_entity_labels(rows, db: AsyncSession) -> dict[tuple[str, str], str]:
    """Readable names for what an entry is about: the person for user entries, the claim's
    reference for claims, a travel request's saved number. Anything else is labelled by the page
    from its type and id."""

    def ids(entity_type: str) -> set[int]:
        return {int(r.entity_id) for r in rows if r.entity_type == entity_type and str(r.entity_id).isdigit()}

    labels: dict[tuple[str, str], str] = {}
    for user_id, name in (await audit_actor_names(ids("user"), db)).items():
        labels[("user", str(user_id))] = name
    claim_ids = ids("claim_draft")
    if claim_ids:
        claims = await db.execute(
            select(ClaimDraft.id, ClaimDraft.claim_reference).where(ClaimDraft.id.in_(claim_ids))
        )
        for claim_id, reference in claims.all():
            if reference:
                labels[("claim_draft", str(claim_id))] = reference
    trip_ids = ids("travel_request")
    if trip_ids:
        trips = await db.execute(
            select(TravelRequest.id, TravelRequest.reference).where(TravelRequest.id.in_(trip_ids))
        )
        for trip_id, reference in trips.all():
            if reference:  # SIL-TR-102-007; older trips are labelled TR-0011 by the page
                labels[("travel_request", str(trip_id))] = reference
    return labels


async def page_audit_logs(
    *,
    page: int,
    page_size: int,
    entity_type: str | None,
    action: str | None,
    search: str | None,
    from_date: date | None,
    to_date: date | None,
    db: AsyncSession,
) -> dict:
    query = await _audit_query(
        entity_type=entity_type, action=action, search=search, from_date=from_date, to_date=to_date, db=db
    )
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    newest_first = query.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc())
    rows = (await db.execute(newest_first.offset((page - 1) * page_size).limit(page_size))).scalars().all()
    names = await audit_actor_names((row.actor_id for row in rows), db)
    labels = await _audit_entity_labels(rows, db)
    items = []
    for row in rows:
        items.append(
            {
                "id": row.id,
                "entity_type": row.entity_type,
                "entity_id": row.entity_id,
                "entity_label": labels.get((row.entity_type, row.entity_id)),
                "action": row.action,
                "actor_id": row.actor_id,
                "actor_name": names.get(row.actor_id),
                "old_value": row.old_value,
                "new_value": row.new_value,
                "previous_event_hash": row.previous_event_hash,
                "event_hash": row.event_hash,
                "timestamp": row.timestamp,
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


async def audit_overview(db: AsyncSession) -> dict:
    by_entity = (
        await db.execute(
            select(AuditLog.entity_type, func.count()).group_by(AuditLog.entity_type).order_by(func.count().desc())
        )
    ).all()
    by_action = (
        await db.execute(select(AuditLog.action, func.count()).group_by(AuditLog.action).order_by(func.count().desc()))
    ).all()
    first_at = (await db.execute(select(func.min(AuditLog.timestamp)))).scalar_one_or_none()
    people = (await db.execute(select(func.count(func.distinct(AuditLog.actor_id))))).scalar_one()
    return {
        "total": sum(count for _, count in by_entity),
        "first_at": first_at,
        "people": people or 0,
        "entity_counts": [{"key": key, "count": count} for key, count in by_entity],
        "action_counts": [{"key": key, "count": count} for key, count in by_action],
        "integrity": await check_audit_chain(db),
    }


# The reports generate_report can build — the only ones a schedule can be set up for.
SCHEDULABLE_REPORT_TYPES = ("claim-aging", "approval-tat", "travel-spend-summary", "travel-requests-summary")


async def schedule_report(payload: ReportScheduleIn, user_id: int, db: AsyncSession) -> ScheduledReport:
    if payload.report_format.value != "CSV":
        raise HTTPException(status_code=422, detail="Only CSV report_format is currently supported")
    # Checked now, the same way each run is, so a schedule can't be saved with a filter its report
    # can't apply (or a level that doesn't exist) and then email the wrong figures.
    filters = stored_report_filters(payload.filters)
    check_report_filters(payload.report_type, filters)
    await _resolve_employee_level(filters.employee_level or filters.impact_level, db)
    row = ScheduledReport(
        report_type=payload.report_type,
        report_format=payload.report_format,
        frequency=payload.frequency,
        recipients=payload.recipients,
        filters=payload.filters,
        created_by_user_id=user_id,
        # Due immediately so the first run happens on the next scheduler tick (see
        # run_scheduled_reports) rather than waiting a full cycle for the first email.
        next_run_at=now_ist(),
    )
    db.add(row)
    await db.flush()
    await log_event(
        entity_type="scheduled_report",
        entity_id=str(row.id),
        action="report_schedule_created",
        actor_id=user_id,
        old=None,
        new={
            "report_type": payload.report_type,
            "report_format": payload.report_format.value,
            "frequency": payload.frequency.value,
            "recipients": payload.recipients,
        },
        db=db,
    )
    await db.commit()
    await db.refresh(row)
    return row


async def list_scheduled_reports(db: AsyncSession, created_by_user_id: int | None = None) -> list[ScheduledReport]:
    """Every schedule, or (with created_by_user_id) only the ones that person set up."""
    query = select(ScheduledReport).order_by(ScheduledReport.created_at.desc())
    if created_by_user_id is not None:
        query = query.where(ScheduledReport.created_by_user_id == created_by_user_id)
    return list((await db.execute(query)).scalars().all())


async def _own_schedule(schedule_id: int, user_id: int, sees_all: bool, db: AsyncSession) -> ScheduledReport:
    row = await db.get(ScheduledReport, schedule_id)
    # Someone else's schedule reads as not found, the same as the list not showing it.
    if row is None or (not sees_all and row.created_by_user_id != user_id):
        raise HTTPException(status_code=404, detail="Scheduled report not found")
    return row


async def set_report_schedule_active(
    schedule_id: int, is_active: bool, user_id: int, sees_all: bool, db: AsyncSession
) -> ScheduledReport:
    """Pause (stop emailing) or resume a schedule. Resuming makes it due on the next tick."""
    row = await _own_schedule(schedule_id, user_id, sees_all, db)
    if row.is_active != is_active:
        row.is_active = is_active
        if is_active:
            row.next_run_at = now_ist()
        await log_event(
            entity_type="scheduled_report",
            entity_id=str(row.id),
            action="report_schedule_resumed" if is_active else "report_schedule_paused",
            actor_id=user_id,
            old={"is_active": not is_active},
            new={"is_active": is_active},
            db=db,
        )
        await db.commit()
        await db.refresh(row)
    return row


async def delete_report_schedule(schedule_id: int, user_id: int, sees_all: bool, db: AsyncSession) -> None:
    row = await _own_schedule(schedule_id, user_id, sees_all, db)
    await log_event(
        entity_type="scheduled_report",
        entity_id=str(row.id),
        action="report_schedule_deleted",
        actor_id=user_id,
        old={
            "report_type": row.report_type,
            "frequency": row.frequency.value,
            "recipients": row.recipients,
            "created_by_user_id": row.created_by_user_id,
        },
        new=None,
        db=db,
    )
    await db.delete(row)
    await db.commit()


def _cell_text(value) -> str:
    """A report value as people read it in an export: dates as DD/MM/YYYY (with the time for a
    timestamp), anything else as its plain text."""
    if isinstance(value, datetime):
        return format_datetime(value)
    if isinstance(value, date):
        return format_date(value)
    return str(value)


def readable_report_rows(rows: list[dict]) -> list[dict]:
    """Report rows for a CSV download: date values written DD/MM/YYYY, the rest untouched."""
    return [{k: _cell_text(v) if isinstance(v, date) else v for k, v in row.items()} for row in rows]


def _rows_to_csv_bytes(rows: list[dict]) -> bytes:
    """Same shape as the CSV branch of the /reports/{type}/export endpoint, factored out so
    the scheduler can build an identical attachment without going through the HTTP layer."""
    output = io.StringIO()
    if rows:
        writer = SafeDictWriter(output, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(readable_report_rows(rows))
    return output.getvalue().encode("utf-8")


def _advance_next_run(frequency: ScheduleFrequency, from_dt: datetime) -> datetime:
    if frequency == ScheduleFrequency.DAILY:
        return from_dt + timedelta(days=1)
    if frequency == ScheduleFrequency.WEEKLY:
        return from_dt + timedelta(days=7)
    # MONTHLY: advance one calendar month, clamping the day to that month's length (e.g. Jan
    # 31 -> Feb 28/29) rather than overflowing into the following month.
    month = from_dt.month + 1
    year = from_dt.year + (month - 1) // 12
    month = ((month - 1) % 12) + 1
    day = min(from_dt.day, calendar.monthrange(year, month)[1])
    return from_dt.replace(year=year, month=month, day=day)


async def run_scheduled_reports(db: AsyncSession) -> int:
    """Finds every active schedule whose next_run_at is due, generates that report as CSV,
    emails it to each recipient, and reschedules it for its next occurrence. Called
    periodically by the background loop started in main.py's _run_monitors."""
    now = now_ist()
    due = (
        await db.execute(
            select(ScheduledReport).where(
                ScheduledReport.is_active.is_(True),
                or_(ScheduledReport.next_run_at.is_(None), ScheduledReport.next_run_at <= now),
            )
        )
    ).scalars().all()
    for schedule in due:
        try:
            # Filters are stored as raw JSON from the Reports page, which may include empty
            # strings for unset dates — stored_report_filters drops those.
            filters = stored_report_filters(schedule.filters)
            report = await generate_report(schedule.report_type, filters, db)
            csv_bytes = _rows_to_csv_bytes(report.get("rows") or [])
            subject = f"Scheduled report: {schedule.report_type} ({schedule.frequency.value.title()})"
            body = f"Attached is your {schedule.frequency.value.lower()} '{schedule.report_type}' report from Travora."
            # One email with every recipient of the schedule in To.
            await send_group_email(
                list(schedule.recipients or []),
                subject,
                body,
                attachments=[{"filename": f"{schedule.report_type}.csv", "content": csv_bytes}],
            )
            schedule.last_run_at = now
        except Exception:
            logger.exception("Failed to run scheduled report %s", schedule.id)
        finally:
            # Reschedule even on failure so one bad run doesn't wedge the schedule forever.
            schedule.next_run_at = _advance_next_run(schedule.frequency, now)
    await db.commit()
    return len(due)


async def list_erp_ledger_entries(
    *,
    from_date: date | None,
    to_date: date | None,
    employee: str | None,
    cost_centre: str | None,
    status_value: str | None,
    db: AsyncSession,
) -> list[dict]:
    # Left-joined so a ledger entry never vanishes just because the claim (or the employee
    # master record, or the finance user who posted it) can't be resolved for some reason —
    # the extra columns just come back blank rather than dropping the row.
    query = (
        select(ERPLedgerEntry, ClaimDraft, Employee, User)
        .outerjoin(ClaimDraft, ClaimDraft.id == ERPLedgerEntry.claim_id)
        .outerjoin(Employee, Employee.employee_id == ERPLedgerEntry.employee_id)
        .outerjoin(User, User.id == ERPLedgerEntry.posted_by_user_id)
    )
    start, end = _date_bounds(from_date, to_date)
    if start:
        query = query.where(ERPLedgerEntry.payment_date >= start)
    if end:
        query = query.where(ERPLedgerEntry.payment_date <= end)
    if employee:
        query = query.where(func.lower(func.coalesce(ERPLedgerEntry.employee_id, "")).contains(employee.lower()))
    if cost_centre:
        query = query.where(func.lower(func.coalesce(ERPLedgerEntry.cost_centre, "")).contains(cost_centre.lower()))
    if status_value:
        normalized = status_value.upper().strip()
        if normalized not in {item.value for item in ERPPostStatus}:
            raise HTTPException(status_code=422, detail="Invalid ERP status filter")
        query = query.where(ERPLedgerEntry.status == ERPPostStatus(normalized))
    query = query.order_by(ERPLedgerEntry.payment_date.desc(), ERPLedgerEntry.id.desc())

    rows = (await db.execute(query)).all()
    out: list[dict] = []
    for entry, claim, employee_row, posted_by in rows:
        report = (claim.compliance_report or {}) if claim else {}
        out.append(
            {
                "id": entry.id,
                "claim_id": entry.claim_id,
                "claim_reference": claim.claim_reference if claim else None,
                "employee_id": entry.employee_id,
                "employee_name": employee_row.full_name if employee_row else None,
                "cost_centre": entry.cost_centre,
                "expense_category_breakdown": entry.expense_category_breakdown,
                "taxable_value": entry.taxable_value,
                "cgst": entry.cgst,
                "sgst": entry.sgst,
                "igst": entry.igst,
                "total_claimed": report.get("total_claimed"),
                "payment_amount": claim.payment_amount if claim else None,
                "tds_deduction": claim.tds_deduction if claim else None,
                "advance_deducted": claim.advance_received if claim else None,
                "payment_reference": entry.payment_reference,
                "payment_date": entry.payment_date,
                "erp_system": entry.erp_system,
                "erp_entry_id": entry.erp_entry_id,
                "status": entry.status.value,
                "failure_reason": entry.failure_reason,
                "posted_by_name": posted_by.full_name if posted_by else None,
                "created_at": entry.created_at,
            }
        )
    return out


# The filters each report generate_report builds can apply. Department, office and level are the
# employee's; each report has its own date (see generate_report). A filter a report can't apply
# is refused rather than ignored — e.g. a schedule must not email unfiltered figures under a
# filter it was saved with.
_EMPLOYEE_REPORT_FILTERS = frozenset(
    {"from_date", "to_date", "department", "office_location", "employee_level", "impact_level"}
)
REPORT_FILTERS = {report_type: _EMPLOYEE_REPORT_FILTERS for report_type in SCHEDULABLE_REPORT_TYPES}
_FILTER_NAMES = {
    "from_date": "From date",
    "to_date": "To date",
    "department": "Department",
    "expense_category": "Expense category",
    "office_location": "Office location",
    "employee_level": "Employee level",
    "impact_level": "Impact level",
}


def check_report_filters(report_type: str, filters: FinanceFilterParams) -> None:
    """404 for a report generate_report can't build; 422 for a filter that report can't apply."""
    supported = REPORT_FILTERS.get(report_type)
    if supported is None:
        raise HTTPException(status_code=404, detail="Unsupported report_type")
    for name, value in filters.model_dump().items():
        if value not in (None, "") and name not in supported:
            label = _FILTER_NAMES.get(name, name)
            raise HTTPException(status_code=422, detail=f"{label} isn't available for this report")


def stored_report_filters(raw: dict | None) -> FinanceFilterParams:
    """A schedule's saved filters as report filters. Blank values are dropped (the Reports page
    may send "" for an unset date); anything that isn't a report filter is refused."""
    clean = {key: value for key, value in (raw or {}).items() if value not in (None, "")}
    for key in clean:
        if key not in FinanceFilterParams.model_fields:
            raise HTTPException(status_code=422, detail=f"{key} isn't a report filter")
    try:
        return FinanceFilterParams(**clean)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail="Check the report filters — one of the dates isn't a real date"
        ) from exc


def _employee_filter_conditions(filters: FinanceFilterParams, employee_level: str | None) -> list:
    """Department / office / level conditions on the joined Employee (and ImpactLevel) rows."""
    conditions = []
    if filters.department and filters.department.strip():
        wanted = filters.department.strip().lower()
        conditions.append(func.lower(func.trim(func.coalesce(Employee.department, ""))) == wanted)
    if filters.office_location and filters.office_location.strip():
        wanted = filters.office_location.strip().lower()
        conditions.append(func.lower(func.trim(func.coalesce(Employee.office_location, ""))) == wanted)
    if employee_level:
        conditions.append(ImpactLevel.level_code == employee_level)
    return conditions


async def generate_report(report_type: str, filters: FinanceFilterParams, db: AsyncSession) -> dict:
    check_report_filters(report_type, filters)
    employee_level = await _resolve_employee_level(filters.employee_level or filters.impact_level, db)
    start, end = _date_bounds(filters.from_date, filters.to_date)
    employee_conditions = _employee_filter_conditions(filters, employee_level)
    if report_type == "claim-aging":
        # Submitted claims only: a draft hasn't entered the pipeline yet.
        q = (
            select(ClaimDraft.status, func.count(ClaimDraft.id))
            .select_from(ClaimDraft)
            .outerjoin(Employee, Employee.employee_id == ClaimDraft.employee_id)
            .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
            .where(ClaimDraft.is_exception_shell.is_(False), ClaimDraft.status != ClaimStatus.DRAFT)
            .group_by(ClaimDraft.status)
        )
        if start:
            q = q.where(ClaimDraft.created_at >= start)
        if end:
            q = q.where(ClaimDraft.created_at <= end)
        if employee_conditions:
            q = q.where(and_(*employee_conditions))
        rows = (await db.execute(q)).all()
        return {"report_type": report_type, "rows": [{"stage": s.value, "count": c} for s, c in rows]}

    if report_type == "approval-tat":
        # Claim approval speed, per stage. A stage starts when the claim was submitted (first
        # stage) or when the stage before it was decided or passed on; its SLA is the time from
        # that start to its deadline. Only real approve / reject decisions count as decisions —
        # a stage passed on after a missed SLA (SLA_SKIPPED) is counted separately.
        q = (
            select(
                ClaimApprovalStage.claim_id,
                ClaimApprovalStage.stage_number,
                ClaimApprovalStage.stage_label,
                ClaimApprovalStage.status,
                ClaimApprovalStage.sla_deadline_at,
                ClaimApprovalStage.decided_at,
                ClaimDraft.submitted_at,
            )
            .select_from(ClaimApprovalStage)
            .join(ClaimDraft, ClaimDraft.id == ClaimApprovalStage.claim_id)
            .outerjoin(Employee, Employee.employee_id == ClaimDraft.employee_id)
            .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
            .where(ClaimDraft.is_exception_shell.is_(False))
            .order_by(ClaimApprovalStage.claim_id, ClaimApprovalStage.stage_number)
        )
        # By when the claim was submitted.
        if start:
            q = q.where(ClaimDraft.submitted_at >= start)
        if end:
            q = q.where(ClaimDraft.submitted_at <= end)
        if employee_conditions:
            q = q.where(and_(*employee_conditions))
        rows = (await db.execute(q)).all()

        stats: dict[str, dict] = {}
        order: list[str] = []
        last_handoff: dict[int, datetime] = {}
        for claim_id, stage_number, label, status, deadline, decided, submitted in rows:
            started = last_handoff.get(claim_id, submitted)
            if decided is not None:
                last_handoff[claim_id] = decided
            if decided is None or deadline is None:
                continue
            if label not in stats:
                stats[label] = {"number": stage_number, "decided": [], "skipped": 0}
                order.append(label)
            if str(status) == "SLA_SKIPPED":
                stats[label]["skipped"] += 1
                continue
            stats[label]["decided"].append(
                {
                    "taken": (decided - started).total_seconds() if started else None,
                    "sla": (deadline - started).total_seconds() if started else None,
                    "margin": (decided - deadline).total_seconds(),
                }
            )

        def _avg(values: list[float]) -> int | None:
            return int(sum(values) / len(values)) if values else None

        out_rows = []
        for label in sorted(order, key=lambda name: stats[name]["number"]):
            decided_rows = stats[label]["decided"]
            out_rows.append(
                {
                    "stage": label,
                    "decisions": len(decided_rows),
                    "average_taken_seconds": _avg([d["taken"] for d in decided_rows if d["taken"] is not None]),
                    "sla_seconds": _avg([d["sla"] for d in decided_rows if d["sla"] is not None]),
                    "within_sla": sum(1 for d in decided_rows if d["margin"] <= 0),
                    "passed_on_after_sla": stats[label]["skipped"],
                    "average_delta_seconds": _avg([d["margin"] for d in decided_rows]) or 0,
                }
            )
        return {"report_type": report_type, "rows": out_rows}

    if report_type == "travel-spend-summary":
        from sqlalchemy import case

        from app.models.travel_booking import TripStatus

        # A ticket a trip change cancelled counts only its cancellation charges once they're entered
        # (until then, and for a trip the desk cancelled, its fare as before); a rescheduled one its
        # new fare plus the charges.
        spend = case(
            (
                and_(TravelTrip.status == TripStatus.CANCELLED, TravelTrip.cancellation_charges.is_not(None)),
                TravelTrip.cancellation_charges,
            ),
            else_=TravelTrip.amount + func.coalesce(TravelTrip.cancellation_charges, 0),
        )
        q = (
            select(TravelTrip.mode, func.coalesce(func.sum(spend), 0))
            .select_from(TravelTrip)
            .outerjoin(User, User.id == TravelTrip.employee_user_id)
            .outerjoin(Employee, Employee.employee_id == User.employee_id)
            .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
            .group_by(TravelTrip.mode)
            .order_by(func.sum(spend).desc())
        )
        # By the trip's travel date.
        if filters.from_date:
            q = q.where(TravelTrip.travel_date >= filters.from_date)
        if filters.to_date:
            q = q.where(TravelTrip.travel_date <= filters.to_date)
        if employee_conditions:
            q = q.where(and_(*employee_conditions))
        rows = (await db.execute(q)).all()
        return {"report_type": report_type, "rows": [{"travel_mode": d.value, "spend": str(v)} for d, v in rows]}

    if report_type == "travel-requests-summary":
        q = (
            select(TravelRequest.status, func.count(TravelRequest.id))
            .select_from(TravelRequest)
            .outerjoin(User, User.id == TravelRequest.employee_user_id)
            .outerjoin(Employee, Employee.employee_id == User.employee_id)
            .outerjoin(ImpactLevel, ImpactLevel.id == Employee.impact_level_id)
            .group_by(TravelRequest.status)
        )
        if start:
            q = q.where(TravelRequest.requested_at >= start)
        if end:
            q = q.where(TravelRequest.requested_at <= end)
        if employee_conditions:
            q = q.where(and_(*employee_conditions))
        rows = (await db.execute(q)).all()
        return {
            "report_type": report_type,
            "rows": [{"status": str(status), "count": int(count)} for status, count in rows],
        }

    raise HTTPException(status_code=404, detail="Unsupported report_type")


def generate_excel_report(report_type: str, data: list[dict]) -> bytes:
    output = io.BytesIO()
    # Text that starts with "=" (a vendor name, a remark) stays text, never a live formula.
    workbook = xlsxwriter.Workbook(output, {"strings_to_formulas": False})
    worksheet = workbook.add_worksheet(report_type[:31])
    
    if not data:
        workbook.close()
        return output.getvalue()
        
    header_fmt = workbook.add_format({"bold": True, "bg_color": "#F1F5F9", "border": 1})
    date_fmt = workbook.add_format({"num_format": EXCEL_DATE_FORMAT})
    datetime_fmt = workbook.add_format({"num_format": EXCEL_DATETIME_FORMAT})
    headers = list(data[0].keys())

    for col, h in enumerate(headers):
        worksheet.write(0, col, h.replace("_", " ").title(), header_fmt)
        worksheet.set_column(col, col, 20)

    for row_idx, row_data in enumerate(data, start=1):
        for col_idx, key in enumerate(headers):
            value = row_data.get(key, "")
            # Dates go in as real date cells (sortable / filterable), shown DD/MM/YYYY.
            if isinstance(value, datetime) and value.tzinfo is None:
                worksheet.write_datetime(row_idx, col_idx, value, datetime_fmt)
            elif isinstance(value, date) and not isinstance(value, datetime):
                worksheet.write_datetime(row_idx, col_idx, value, date_fmt)
            else:
                worksheet.write(row_idx, col_idx, _cell_text(value))
            
    workbook.close()
    return output.getvalue()


def generate_pdf_report(report_type: str, data: list[dict]) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", "B", 16)
    pdf.cell(0, 10, f"SIL - {report_type.replace('-', ' ').title()}", ln=True, align="C")
    pdf.set_font("helvetica", "", 10)
    pdf.cell(0, 10, f"Generated on: {format_datetime(now_ist())} IST", ln=True, align="C")
    pdf.ln(10)
    
    if not data:
        pdf.cell(0, 10, "No data available for this criteria.", ln=True)
        return pdf.output()
        
    headers = list(data[0].keys())
    pdf.set_font("helvetica", "B", 10)
    col_width = (pdf.w - 20) / len(headers)
    
    for h in headers:
        pdf.cell(col_width, 10, h.replace("_", " ").title()[:15], border=1)
    pdf.ln()
    
    pdf.set_font("helvetica", "", 9)
    for row in data:
        for key in headers:
            pdf.cell(col_width, 10, _cell_text(row.get(key, ""))[:20], border=1)
        pdf.ln()
        
    return pdf.output()


async def get_policy_violations(
    *,
    from_date: date | None,
    to_date: date | None,
    department: str | None,
    db: AsyncSession,
) -> dict:
    start, end = _date_bounds(from_date, to_date)
    query = (
        select(
            ClaimDraft.id,
            ClaimDraft.employee_id,
            Employee.department,
            ClaimExpense.category_name,
            ClaimExpense.amount,
            ClaimExpense.cap_amount,
        )
        .select_from(ClaimExpense)
        .join(ClaimDraft, ClaimDraft.id == ClaimExpense.claim_id)
        .outerjoin(Employee, Employee.employee_id == ClaimDraft.employee_id)
        .where(
            ClaimExpense.cap_amount.is_not(None),
            ClaimExpense.amount > ClaimExpense.cap_amount,
            # An unsubmitted draft isn't a violation yet — it may still be fixed before submitting.
            ClaimDraft.status != ClaimStatus.DRAFT,
        )
    )
    if start:
        query = query.where(ClaimDraft.created_at >= start)
    if end:
        query = query.where(ClaimDraft.created_at <= end)
    if department:
        query = query.where(func.lower(func.coalesce(Employee.department, "")) == department.lower())
    query = query.order_by(ClaimDraft.id.desc())

    rows = (await db.execute(query)).all()
    dept_set: set[str] = set()
    category_set: set[str] = set()
    matrix: dict[str, dict[str, int]] = {}
    violations: list[dict] = []

    for claim_id, employee_id, dept, category, claimed, cap in rows:
        dept_key = dept or "Unknown"
        cat_key = category or "Uncategorised"
        claimed_d = Decimal(str(claimed or 0))
        cap_d = Decimal(str(cap or 0))
        excess_d = max(claimed_d - cap_d, Decimal("0.00"))

        dept_set.add(dept_key)
        category_set.add(cat_key)
        matrix.setdefault(dept_key, {})
        matrix[dept_key][cat_key] = matrix[dept_key].get(cat_key, 0) + 1
        violations.append(
            {
                "claim_id": int(claim_id),
                "employee_id": employee_id,
                "department": dept,
                "category": cat_key,
                "claimed": claimed_d,
                "cap": cap_d,
                "excess": excess_d,
            }
        )

    departments = sorted(dept_set)
    categories = sorted(category_set)
    dense_matrix = {
        dept_name: {category_name: matrix.get(dept_name, {}).get(category_name, 0) for category_name in categories}
        for dept_name in departments
    }
    return {
        "departments": departments,
        "categories": categories,
        "matrix": dense_matrix,
        "violations": violations,
    }


async def list_exception_requests_log(
    *,
    status_value: str | None,
    exception_type: str | None,
    from_date: date | None,
    to_date: date | None,
    db: AsyncSession,
    current_user_id: int | None = None,
) -> list[dict]:
    current_user = await db.get(User, current_user_id) if current_user_id else None
    query = (
        select(
            ExceptionRequest,
            ClaimDraft.claim_reference,
            User.full_name,
            User.employee_id,
            User.email,
            User.id,
            User.email,
            User.full_name,
            TravelRequest,
        )
        .outerjoin(ClaimDraft, ClaimDraft.id == ExceptionRequest.claim_id)
        .outerjoin(User, User.id == ExceptionRequest.requested_by_user_id)
        .outerjoin(TravelRequest, TravelRequest.id == ExceptionRequest.travel_request_id)
    )
    start, end = _date_bounds(from_date, to_date)
    if start:
        query = query.where(ExceptionRequest.created_at >= start)
    if end:
        query = query.where(ExceptionRequest.created_at <= end)
    if status_value:
        query = query.where(func.lower(ExceptionRequest.status) == status_value.lower())
    if exception_type:
        # A request covering several types (a claim's one request, a travel request's combined
        # one) matches on any of them.
        query = query.where(
            or_(
                func.lower(ExceptionRequest.exception_type).contains(exception_type.lower()),
                func.json_contains(ExceptionRequest.exception_types, json.dumps(exception_type.upper())) == 1,
            )
        )
    query = query.order_by(ExceptionRequest.created_at.desc())
    result = (await db.execute(query)).all()

    exc_ids = [row[0].id for row in result]
    approvals_map: dict[int, list[ExceptionApproval]] = {}
    if exc_ids:
        appr_rows = (
            await db.execute(
                select(ExceptionApproval)
                .where(ExceptionApproval.exception_request_id.in_(exc_ids))
                .order_by(ExceptionApproval.id)
            )
        ).scalars().all()
        for appr in appr_rows:
            approvals_map.setdefault(appr.exception_request_id, []).append(appr)

    decided_by_ids = {row[0].decided_by_user_id for row in result if row[0].decided_by_user_id is not None}
    # Each step's approver too, for the approval route timeline.
    decided_by_ids |= {
        appr.acted_by_user_id for approvals in approvals_map.values() for appr in approvals if appr.acted_by_user_id
    }
    decided_users: dict[int, str] = {}
    if decided_by_ids:
        users = (await db.execute(select(User).where(User.id.in_(decided_by_ids)))).scalars().all()
        decided_users = {user.id: (user.full_name or user.email) for user in users}

    travel_request_ids = [row[0].travel_request_id for row in result if row[0].travel_request_id is not None]
    legs_map: dict[int, list[TravelRequestLeg]] = {}
    if travel_request_ids:
        leg_rows = (
            await db.execute(
                select(TravelRequestLeg)
                .where(TravelRequestLeg.travel_request_id.in_(travel_request_ids))
                .order_by(TravelRequestLeg.leg_sequence)
            )
        ).scalars().all()
        for leg in leg_rows:
            legs_map.setdefault(leg.travel_request_id, []).append(leg)
    # "Edited by IT Admin with permission" on a trip, as its approvers see it (admin_edit_service).
    from app.services.admin_edit_service import TRAVEL, edits_for_many, public_note

    edits_map = await edits_for_many(TRAVEL, travel_request_ids, db)

    # A change to a trip that needs a flight approved (travel_change_service): the change itself.
    from app.models.travel_change import TravelRequestChange
    from app.services.travel_change_service import diff_lines

    change_ids = {row[0].travel_change_id for row in result if getattr(row[0], "travel_change_id", None)}
    changes_map = {}
    if change_ids:
        changes_map = {
            c.id: c
            for c in (
                await db.execute(select(TravelRequestChange).where(TravelRequestChange.id.in_(change_ids)))
            ).scalars()
        }

    # Someone without a company-wide view (HR, Finance, Payroll, CEO, admins have one) only sees
    # exceptions from people who report to them, ones they raised or acted on, and ones waiting on
    # them — a manager (by role or by having reports) shouldn't browse the whole company's history.
    narrow_viewer = False
    my_report_ids: set[str] = set()
    if current_user is not None:
        from app.services.permission_config_service import get_effective_permission_matrix

        matrix = await get_effective_permission_matrix(db)
        company_wide = {"view_reports", "configure_policy", "process_payments"}
        narrow_viewer = not (matrix.get(current_user.role, set()) & company_wide)
        if narrow_viewer and current_user.employee_id:
            my_report_ids = set(
                (
                    await db.execute(
                        select(Employee.employee_id).where(Employee.reporting_manager_id == current_user.employee_id)
                    )
                ).scalars().all()
            )

    from app.services.workflow_service import describe_exception_items, is_itemized_claim_request

    response: list[dict] = []
    for exc, claim_ref, full_name, employee_id, email, _uid, _email2, _full_name2, travel_request in result:
        approvals = approvals_map.get(exc.id, [])
        if status_value and status_value.upper() == "PENDING" and current_user:
            from app.services.workflow_service import _can_user_act_on_exception
            if not await _can_user_act_on_exception(current_user, exc, approvals, db):
                continue
        elif narrow_viewer:
            from app.services.workflow_service import _can_user_act_on_exception

            involved = (
                (employee_id and employee_id in my_report_ids)
                or exc.requested_by_user_id == current_user.id
                or exc.decided_by_user_id == current_user.id
                or any(a.acted_by_user_id == current_user.id for a in approvals)
            )
            if not involved and not (
                exc.status == "PENDING" and await _can_user_act_on_exception(current_user, exc, approvals, db)
            ):
                continue
        # Every reference in this log follows the same "PREFIX-0000" shape (matching the
        # persisted CLM-YYYY-NNNN claim_reference) instead of mixing a bare id, a padded
        # code, and a spelled-out "Travel Request #N" string across the three id types.
        if claim_ref:
            resolved_ref = claim_ref
        elif exc.claim_id:
            resolved_ref = f"CLM-{exc.claim_id:04d}"
        elif exc.travel_request_id:
            resolved_ref = trip_ref(exc.travel_request_id, getattr(exc, "travel_request_reference", None))
        else:
            resolved_ref = None
        change = changes_map.get(getattr(exc, "travel_change_id", None))
        if change is not None:
            resolved_ref = change.reference

        # A claim's one request listing every exception on it, each decided at every step.
        itemized = is_itemized_claim_request(exc)
        items = await describe_exception_items(exc, approvals, db) if itemized else []
        response.append(
            {
                "exception_id": exc.id,
                "exception_ref": f"EXC-{exc.id:04d}",
                "route_key": exc.route_key,
                "itemized": itemized,
                "items": [i for i in items if i["status"] != "DROPPED"],
                "claim_id": exc.claim_id,
                "claim_ref": resolved_ref,
                "employee": full_name or email,
                "employee_id": employee_id,
                "exception_type": exc.exception_type,
                "exception_types": exc.exception_types or [exc.exception_type],
                "status": exc.status,
                "requested_on": exc.created_at,
                "decided_by": decided_users.get(exc.decided_by_user_id) if exc.decided_by_user_id else None,
                "description": exc.description,
                "expense_category_name": exc.expense_category_name,
                "claimed_amount": exc.claimed_amount,
                "decision_comment": exc.decision_comment,
                "required_approvers": [a.required_role for a in approvals],
                "decisions": [
                    {
                        "id": a.id,
                        "required_role": a.required_role,
                        "status": a.status,
                        "acted_by_user_id": a.acted_by_user_id,
                        "acted_at": a.acted_at,
                        "acted_by_name": decided_users.get(a.acted_by_user_id) if a.acted_by_user_id else None,
                        "sla_deadline_at": a.sla_deadline_at,
                        "comment": a.comment,
                    }
                    for a in approvals
                ],
                "travel_request": (
                    {
                        "id": travel_request.id,
                        "reference": getattr(travel_request, "reference", None),
                        "trip_type": travel_request.trip_type,
                        "travel_mode": travel_request.travel_mode,
                        "from_city": travel_request.from_city,
                        "to_city": travel_request.to_city,
                        "travel_date": travel_request.travel_date,
                        "return_date": travel_request.return_date,
                        "travel_type": travel_request.travel_type,
                        "project_code": travel_request.project_code,
                        "purpose": travel_request.purpose,
                        "notes": travel_request.notes,
                        "leg_picks": travel_request.leg_picks or [],
                        "id_name": travel_request.id_name,
                        "id_type": travel_request.id_type,
                        "has_id_proof": travel_request.has_id_proof,
                        "requested_at": travel_request.requested_at,
                        "admin_edits": [public_note(edit) for edit in edits_map.get(travel_request.id, [])],
                        # Who books: the trip's summary (COMPANY / SELF / MIXED) and each leg's own, so
                        # the route can say who books once it's approved (agent, desk or employee).
                        "booked_by": travel_request.booked_by or "COMPANY",
                        "legs": [
                            {
                                "from_city": leg.from_city,
                                "to_city": leg.to_city,
                                "travel_date": leg.travel_date,
                                "travel_mode": leg.travel_mode,
                                "booked_by": getattr(leg, "booked_by", None),
                            }
                            for leg in legs_map.get(travel_request.id, [])
                        ],
                    }
                    if travel_request
                    else None
                ),
                "travel_change": (
                    {
                        "id": change.id,
                        "reference": change.reference,
                        "change_number": change.change_number,
                        "status": change.status,
                        "reason": change.reason,
                        "summary": diff_lines(change.diff or []),
                        "diff": change.diff or [],
                    }
                    if change is not None
                    else None
                ),
            }
        )
    return response


async def _resolve_employee_level(employee_level: str | None, db: AsyncSession) -> str | None:
    if employee_level is None:
        return None
    normalized = employee_level.strip()
    if not normalized:
        return None
    # Every policy version has its own copy of each level (same code), so a code matches several
    # rows — only the code itself is needed, so the first match is enough.
    row = (
        await db.execute(
            select(ImpactLevel.level_code).where(
                func.lower(ImpactLevel.level_code) == normalized.lower()
            ).limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        row = (
            await db.execute(
                select(ImpactLevel.level_code).where(
                    func.lower(ImpactLevel.level_name) == normalized.lower()
                ).limit(1)
            )
        ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=422, detail="Invalid employee_level filter value")
    return str(row)


async def get_report_filter_options(db: AsyncSession) -> dict:
    """The choices for the report filters (departments, invoice categories, levels), for anyone
    who can view reports. Read-only names and codes only; levels come from the policy version in
    effect today (every version repeats the same codes), or every code if none is in effect."""
    from app.core.timezone import today_ist
    from app.services.policy_engine import get_active_policy_version

    departments = (
        await db.execute(
            select(Employee.department)
            .where(Employee.department.is_not(None), Employee.department != "", Employee.is_active.is_(True))
            .distinct()
            .order_by(Employee.department)
        )
    ).scalars().all()
    categories = (
        await db.execute(
            select(InvoiceLineItem.category_name)
            .where(InvoiceLineItem.category_name.is_not(None), InvoiceLineItem.category_name != "")
            .distinct()
            .order_by(InvoiceLineItem.category_name)
        )
    ).scalars().all()
    level_query = select(ImpactLevel.level_code, ImpactLevel.level_name).where(ImpactLevel.is_deprecated.is_(False))
    try:
        version = await get_active_policy_version(today_ist(), db)
        level_query = level_query.where(ImpactLevel.policy_version_id == version.id)
    except HTTPException:
        pass
    levels = {code: name for code, name in (await db.execute(level_query)).all()}
    return {
        "departments": list(departments),
        "expense_categories": list(categories),
        "impact_levels": [{"code": code, "name": levels[code]} for code in sorted(levels, key=_level_sort_key)],
    }


def _level_sort_key(code: str) -> tuple:
    """L1, L2, L3A, L3B, … L10 in that order (numbers compared as numbers)."""
    import re

    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", code or ""))
