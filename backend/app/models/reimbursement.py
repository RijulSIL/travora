import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class InvoiceStatus(str, enum.Enum):
    PROCESSING = "PROCESSING"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    REVIEWED = "REVIEWED"
    ERROR = "ERROR"


class GstinValidationStatus(str, enum.Enum):
    VALID = "VALID"
    INVALID = "INVALID"
    PENDING = "PENDING"


class ClaimStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    PENDING_EXCEPTION = "PENDING_EXCEPTION"
    SUBMITTED = "SUBMITTED"
    IN_APPROVAL = "IN_APPROVAL"
    READY_FOR_PAYMENT = "READY_FOR_PAYMENT"
    SENT_BACK = "SENT_BACK"
    REJECTED = "REJECTED"
    ON_HOLD = "ON_HOLD"
    PAID = "PAID"


class ReimbursementCategory(str, enum.Enum):
    """What an invoice/claim is for — drives which approval route applies (see
    workflow_service.get_workflow_config's category param) and, for claims, which wizard
    steps are shown. TRAVEL is the default for every pre-existing row so historical
    invoices/claims keep their original meaning after this column was added."""

    TRAVEL = "TRAVEL"
    GENERAL = "GENERAL"
    RELOCATION = "RELOCATION"


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (UniqueConstraint("uploader_user_id", "file_sha256", name="uq_invoices_uploader_file_sha"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uploader_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    image_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(InvoiceStatus), nullable=False, default=InvoiceStatus.PROCESSING, index=True
    )
    extraction_error: Mapped[str | None] = mapped_column(Text)
    duplicate_invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"), index=True)
    duplicate_acknowledged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    gstin_validation_status: Mapped[GstinValidationStatus | None] = mapped_column(
        Enum(GstinValidationStatus)
    )
    gstin_validation_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    reimbursement_category: Mapped[ReimbursementCategory] = mapped_column(
        Enum(ReimbursementCategory, native_enum=False, length=32),
        nullable=False,
        default=ReimbursementCategory.TRAVEL,
        index=True,
    )
    # The employee's note on this bill, written on review — approvers and Finance see it (10/12/2026).
    remarks: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class InvoiceField(Base):
    __tablename__ = "invoice_fields"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)
    field_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    original_value: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, default=0)
    final_value: Mapped[str | None] = mapped_column(Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class InvoiceLineItem(Base):
    __tablename__ = "invoice_line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    unit: Mapped[str | None] = mapped_column(String(32))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    taxable_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    tax_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    cgst: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    sgst: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    igst: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    # Non-Indian-GST tax (VAT, sales tax, service tax, etc.) on a foreign invoice — kept
    # separate from cgst/sgst/igst so it never counts toward Input Tax Credit eligibility or
    # the Finance GST Dashboard's GST total (it isn't Indian GST and was never charged by a
    # GST-registered vendor), while still counting toward the invoice's own grand total.
    other_tax: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("expense_categories.id"), index=True)
    category_name: Mapped[str | None] = mapped_column(String(128))
    is_blacklisted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class GstinValidationCache(Base):
    __tablename__ = "gstin_validation_cache"

    gstin: Mapped[str] = mapped_column(String(15), primary_key=True)
    status: Mapped[GstinValidationStatus] = mapped_column(Enum(GstinValidationStatus), nullable=False)
    legal_name: Mapped[str | None] = mapped_column(String(255))
    raw_response: Mapped[dict | None] = mapped_column(JSON)
    checked_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class ClaimDraft(Base):
    __tablename__ = "claim_drafts"
    # Approval queues and the sidebar counts look claims up by status and current step.
    __table_args__ = (Index("ix_claim_drafts_status_stage", "status", "current_approval_stage"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    employee_id: Mapped[str | None] = mapped_column(ForeignKey("employees.employee_id"), index=True)
    # Same admin-managed TRIP_PURPOSE option values TravelRequest.purpose uses (validated in
    # reimbursement_service against TravelRequestOption, same as _validate_request_details does
    # for travel requests) — General Reimbursement claims leave this unvalidated free text since
    # they never send travel_type/go through the Travel Claim wizard.
    trip_purpose: Mapped[str | None] = mapped_column(String(255))
    travel_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="NON_PROJECT", server_default="NON_PROJECT"
    )
    # Value of the selected PROJECT_CODE option; only set when travel_type == PROJECT — mirrors
    # TravelRequest.project_code exactly.
    project_code: Mapped[str | None] = mapped_column(String(128))
    departure_date: Mapped[date | None] = mapped_column(Date)
    return_date: Mapped[date | None] = mapped_column(Date)
    office_location: Mapped[str | None] = mapped_column(String(255))
    from_city: Mapped[str | None] = mapped_column(String(128))
    destination_city: Mapped[str | None] = mapped_column(String(128), index=True)
    # A CityGroupTier's `code`, stored as a plain string — see CityGroupTier's docstring
    # (app/models/policy.py) for why this isn't a foreign key.
    destination_city_group: Mapped[str | None] = mapped_column(String(32))
    # General Reimbursement claims have no trip, so this drives which wizard steps show and
    # which approval-matrix category applies — see workflow_service.get_workflow_config.
    # Derived from linked invoices when any is tagged RELOCATION (see reimbursement_service
    # ._resolve_claim_reimbursement_category) — it isn't just whatever the wizard entry point set.
    reimbursement_category: Mapped[ReimbursementCategory] = mapped_column(
        Enum(ReimbursementCategory, native_enum=False, length=32),
        nullable=False,
        default=ReimbursementCategory.TRAVEL,
        index=True,
    )
    advance_received: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    status: Mapped[ClaimStatus] = mapped_column(Enum(ClaimStatus), nullable=False, default=ClaimStatus.DRAFT)
    # True for the placeholder claim auto-created by POST /exceptions/request when a policy
    # exception is raised with no real claim behind it yet. It carries no expenses and is
    # never itself reviewed or paid — exclude it from every claim listing / approval queue.
    is_exception_shell: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # RELOCATION claims only: the approved relocation (request or uploaded prior approval) this
    # claim is raised against, and the relocation undertaking the employee accepted at submit —
    # the exact text they accepted, with their origin/destination/amount filled in.
    relocation_request_id: Mapped[int | None] = mapped_column(ForeignKey("relocation_requests.id"), index=True)
    undertaking_accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    undertaking_text: Mapped[str | None] = mapped_column(Text)
    # General Reimbursement claims: given on the Submit step — what it's for (required to submit)
    # and anything else the approvers should know (optional). Shown to the approvers.
    description: Mapped[str | None] = mapped_column(Text)
    remarks: Mapped[str | None] = mapped_column(Text)
    claim_reference: Mapped[str | None] = mapped_column(String(32), index=True)
    current_approval_stage: Mapped[int | None] = mapped_column(Integer)
    # "CEO_REQUESTS" on the CEO's own claims (they follow the Approval Matrix's CEO's requests
    # route, then Finance); NULL = the claim category's route. Set when the route is set up.
    approval_route: Mapped[str | None] = mapped_column(String(32))
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    payment_utr: Mapped[str | None] = mapped_column(String(128))
    payment_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Withheld from the approved amount at payment time — payment_amount + tds_deduction ==
    # the approved/net-payable total (see workflow_service._authoritative_payable_amount).
    tds_deduction: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    payment_recorded_at: Mapped[datetime | None] = mapped_column(DateTime)
    payment_recorded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reject_reason: Mapped[str | None] = mapped_column(Text)
    compliance_report: Mapped[dict | None] = mapped_column(JSON)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ClaimInvoice(Base):
    __tablename__ = "claim_invoices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claim_drafts.id"), nullable=False, index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), nullable=False, index=True)


class ClaimTrip(Base):
    __tablename__ = "claim_trips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claim_drafts.id"), nullable=False, index=True)
    trip_id: Mapped[int] = mapped_column(ForeignKey("travel_trips.id"), nullable=False, index=True)


# Trips without a bill (10/12/2026). Own car / two-wheeler: paid per km at the level's
# vehicle_rate_4w / vehicle_rate_2w in the policy version in effect when the trip started.
# How a trip without a bill was made (ClaimVehicleTrip.vehicle_type). In the employee's own car or
# on their own two-wheeler it's paid by the km; an auto, cab or public transport paid in cash, the
# amount they type in.
VEHICLE_FOUR_WHEELER = "FOUR_WHEELER"
VEHICLE_TWO_WHEELER = "TWO_WHEELER"
VEHICLE_AUTO = "AUTO"
VEHICLE_CAB = "CAB"
VEHICLE_PUBLIC_TRANSPORT = "PUBLIC_TRANSPORT"
OWN_VEHICLES = (VEHICLE_FOUR_WHEELER, VEHICLE_TWO_WHEELER)
CASH_RIDES = (VEHICLE_AUTO, VEHICLE_CAB, VEHICLE_PUBLIC_TRANSPORT)


class ClaimVehicleTrip(Base):
    """A trip with no bill on a travel claim, added on its bills step: in the employee's own car or
    on their two-wheeler, claimed by the km (policy Note 2) — its rate and amount worked out by the
    server when the claim is saved (reimbursement_service._save_vehicle_trips) and kept as they
    were then — or an auto, cab or public transport paid in cash, for the amount typed in (no km,
    no rate). Each counts toward its mode's expense; a cab's needs an exception."""

    __tablename__ = "claim_vehicle_trips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(
        ForeignKey("claim_drafts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_place: Mapped[str] = mapped_column(String(255), nullable=False)
    to_place: Mapped[str] = mapped_column(String(255), nullable=False)
    distance_km: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    vehicle_type: Mapped[str] = mapped_column(String(16), nullable=False)
    rate_per_km: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class ClaimExpense(Base):
    __tablename__ = "claim_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claim_drafts.id"), nullable=False, index=True)
    expense_category_id: Mapped[int | None] = mapped_column(ForeignKey("expense_categories.id"))
    category_name: Mapped[str] = mapped_column(String(128), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    # Pre-tax portion of `amount` — lets the review UI break "Total Base Amount" down by
    # category instead of only showing tax-inclusive totals per category.
    taxable_value: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    cap_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    policy_status: Mapped[str] = mapped_column(String(32), nullable=False, default="OK")
    exception_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The exception type this flagged expense needs (None when it's within policy) — computed
    # once in _build_claim_expenses, where the invoice/level checks that decide it live, and
    # stored so submit and every later read agree on it instead of re-deriving a guess.
    exception_type: Mapped[str | None] = mapped_column(String(128))
