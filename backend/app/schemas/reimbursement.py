from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.reimbursement import ClaimStatus, GstinValidationStatus, InvoiceStatus, ReimbursementCategory


class InvoiceFieldOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    field_key: str
    original_value: str | None = None
    confidence: Decimal
    final_value: str | None = None
    confirmed_at: datetime | None = None


class InvoiceLineItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    description: str
    quantity: Decimal | None = None
    unit: str | None = None
    unit_price: Decimal | None = None
    taxable_value: Decimal
    tax_rate: Decimal | None = None
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    other_tax: Decimal = Decimal("0")
    total_amount: Decimal
    category_id: int | None = None
    category_name: str | None = None
    is_blacklisted: bool


class InvoiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    original_filename: str
    content_type: str
    file_size_bytes: int
    status: InvoiceStatus
    duplicate_invoice_id: int | None = None
    duplicate_acknowledged: bool
    gstin_validation_status: GstinValidationStatus | None = None
    extraction_error: str | None = None
    created_at: datetime
    total_amount: Decimal | None = None
    # What the bill is, at a glance (from its read fields): shown instead of the file name.
    vendor_name: str | None = None
    invoice_date: date | None = None
    reimbursement_category: ReimbursementCategory = ReimbursementCategory.TRAVEL
    linked_claim_id: int | None = None
    linked_claim_reference: str | None = None
    linked_claim_status: str | None = None
    is_archived: bool = False
    is_locked: bool = False
    can_delete: bool = True
    # The employee's note on the bill (review); approvers and Finance see it.
    remarks: str | None = None


class InvoiceCategoryOption(BaseModel):
    """One choice in review's Expense category list: a category of the policy in effect on the
    bill's date (a ride's mode carries its parent, Local Conveyance), plus — on a general or
    relocation bill — the categories outside the travel policy. `note` is what the uploader's level
    allows for it (only shown to the uploader): tone 'ok', 'warn' (needs an exception) or 'info'.
    `asks_nights`: a travel bill in it (hotel room rent, limited per night) needs its nights.
    `needs_remarks`: Others — the bill's remarks must say what it was for."""

    name: str
    parent: str | None = None
    note: str | None = None
    note_tone: str | None = None
    asks_nights: bool = False
    needs_remarks: bool = False


class InvoiceExtractionOut(InvoiceOut):
    fields: list[InvoiceFieldOut] = Field(default_factory=list)
    line_items: list[InvoiceLineItemOut] = Field(default_factory=list)
    # Only for the bill's uploader (review); empty for anyone else viewing it.
    category_options: list[InvoiceCategoryOption] = Field(default_factory=list)


class InvoiceFieldUpdate(BaseModel):
    field_key: str
    final_value: str
    confirmed: bool = True


class InvoiceLineCategoryUpdate(BaseModel):
    """A bill line moved to another expense category on review (one of category_options)."""

    line_item_id: int
    category_name: str = Field(min_length=1, max_length=128)


INVOICE_REMARKS_MAX = 1000


class InvoiceFieldsUpdateRequest(BaseModel):
    fields: list[InvoiceFieldUpdate]
    duplicate_acknowledged: bool = False
    # Left out: the bill keeps its remarks / categories as they are.
    remarks: str | None = Field(default=None, max_length=INVOICE_REMARKS_MAX)
    line_categories: list[InvoiceLineCategoryUpdate] = Field(default_factory=list)


class GstinValidationRequest(BaseModel):
    gstin: str


class GstinValidationOut(BaseModel):
    gstin: str
    status: GstinValidationStatus
    legal_name: str | None = None
    checked_at: datetime
    source: str
    pending: bool = False


class DuplicateCheckOut(BaseModel):
    duplicate_invoice_id: int | None = None
    is_duplicate: bool


class ClaimDraftIn(BaseModel):
    claim_id: int | None = None
    # Relocation claims (Relocation Claim form): the approved relocation this claim is raised against.
    relocation_request_id: int | None = None
    # Which "New Claim" entry point created this draft — TRAVEL (default) or GENERAL. The
    # claim's *effective* routing category can still end up RELOCATION if any linked
    # invoice is tagged that way (see reimbursement_service._resolve_claim_reimbursement_category);
    # this field is just what the wizard itself was opened as.
    reimbursement_category: ReimbursementCategory = ReimbursementCategory.TRAVEL
    invoice_ids: list[int] = Field(default_factory=list)
    trip_ids: list[int] = Field(default_factory=list)
    trip_purpose: str | None = None
    # Same admin-managed options the Travel Request form uses (GET /travel-requests/options) —
    # only validated when reimbursement_category == TRAVEL; General Reimbursement never sends
    # these so travel_type just stays at its default.
    travel_type: str = "NON_PROJECT"
    project_code: str | None = None
    departure_date: date | None = None
    return_date: date | None = None
    office_location: str | None = None
    from_city: str | None = None
    destination_city: str | None = None
    # Trips without a bill (travel claims only): own car / two-wheeler by the km, or an auto, cab
    # or public transport paid in cash. The whole list, replacing what the claim had. Left out
    # (None), the claim keeps its trips as they are.
    vehicle_trips: list["VehicleTripIn"] | None = Field(default=None, max_length=50)


class VehicleTripIn(BaseModel):
    """One trip without a bill as typed in on a travel claim's bills step: in the employee's own
    car or two-wheeler, by the km (the rate and amount are the server's, see
    reimbursement_service._save_vehicle_trips), or an auto, cab or public transport paid in cash,
    for the amount paid. Whichever of km / amount the mode doesn't use is ignored."""

    from_place: str = Field(min_length=1, max_length=255)
    to_place: str = Field(min_length=1, max_length=255)
    vehicle_type: Literal["FOUR_WHEELER", "TWO_WHEELER", "AUTO", "CAB", "PUBLIC_TRANSPORT"]
    distance_km: Decimal | None = Field(default=None, gt=0, le=5000)
    amount: Decimal | None = Field(default=None, gt=0, le=1000000)


class VehicleTripOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    from_place: str
    to_place: str
    vehicle_type: str
    # Own car / two-wheeler only; None for a ride paid in cash.
    distance_km: Decimal | None = None
    rate_per_km: Decimal | None = None
    amount: Decimal


class VehicleRatesOut(BaseModel):
    """What the employee is paid per km on a day: their level's rates in the policy version in
    effect then (None when the policy has none). `allowed` False: own vehicle isn't one of their
    level's conveyance modes, so a claim with it needs an exception."""

    travel_date: date
    four_wheeler: Decimal | None = None
    two_wheeler: Decimal | None = None
    allowed: bool = True
    # A cab without a bill needs an exception (CAB_WITHOUT_BILL switched on, and not the CEO).
    cab_needs_exception: bool = True


ClaimDraftIn.model_rebuild()  # its vehicle_trips refer to VehicleTripIn, defined after it


class ClaimExpenseLineItemOut(BaseModel):
    description: str
    amount: Decimal


class ClaimExpenseInvoiceOut(BaseModel):
    invoice_id: int
    vendor_name: str | None = None
    original_filename: str = ""
    place_of_supply: str | None = None
    amount: Decimal
    # The specific line(s) on this invoice that fall under the expense category this entry is
    # nested under — lets the exception modal point out exactly which charge to look for on the
    # invoice preview, since there's no bounding-box data to highlight it directly on the image.
    line_items: list[ClaimExpenseLineItemOut] = Field(default_factory=list)


class ClaimExpenseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    expense_category_id: int | None = None
    category_name: str
    amount: Decimal
    taxable_value: Decimal = Decimal("0")
    cap_amount: Decimal | None = None
    policy_status: str
    exception_requested: bool
    # Which invoice(s) this category's total was aggregated from — see
    # reimbursement_service._claim_invoice_breakdown.
    invoice_breakdown: list[ClaimExpenseInvoiceOut] = Field(default_factory=list)
    # Which exception type this flagged expense needs (None if policy_status is OK) — decided
    # once in reimbursement_service._build_claim_expenses and stored on the expense.
    exception_type: str | None = None
    # ALLOW (submittable with a reason) or BLOCK, per the Approval Matrix's "When flagged".
    exception_mode: str | None = None
    # Latest exception request's status for this expense (PENDING/APPROVED/REJECTED), if any — or,
    # on the claim's one exception request, this expense's own exception there (also SENT_BACK).
    exception_status: str | None = None
    # The submit modal must collect a reason for this expense (see annotate_expense_exceptions).
    exception_reason_required: bool = False
    # On the claim's one exception request: this expense's exception, the reason given (prefilled
    # after a send-back), why it was sent back or rejected, and each approver's decision on it.
    exception_item_id: int | None = None
    exception_reason: str | None = None
    exception_comment: str | None = None
    exception_decisions: list[dict] = Field(default_factory=list)


class LateClaimOut(BaseModel):
    """A travel claim raised more than the late window (default 15 days) after its trip's to date:
    a late-claim exception for the whole claim, with the same exception fields as a flagged
    expense (see reimbursement_service.late_claim_item)."""

    model_config = ConfigDict(from_attributes=True)

    exception_type: str
    category_name: str
    amount: Decimal
    days_since_trip: int
    trip_end: date | None = None
    exception_mode: str | None = None
    exception_status: str | None = None
    exception_reason_required: bool = False
    exception_item_id: int | None = None
    exception_reason: str | None = None
    exception_comment: str | None = None
    exception_decisions: list[dict] = Field(default_factory=list)


class ClaimSubmitExceptionIn(BaseModel):
    exception_type: str = Field(..., min_length=1, max_length=128)
    category_name: str = Field(..., min_length=1, max_length=128)
    reason: str = Field(..., max_length=2000)


class ClaimSubmitIn(BaseModel):
    """One reason per flagged expense that still needs an exception — collected by the
    wizard's submit modal. Empty when nothing on the claim is flagged."""

    exceptions: list[ClaimSubmitExceptionIn] = Field(default_factory=list)
    # Relocation claims only: the employee ticked "I accept" on the relocation undertaking.
    undertaking_accepted: bool = False
    # General Reimbursement claims only: what it's for (required) and remarks (optional). Left
    # out, a resubmitted claim keeps what it had (reimbursement_service.clean_general_details).
    description: str | None = Field(None, max_length=2000)
    remarks: str | None = Field(None, max_length=4000)


class ClaimDraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    employee_user_id: int
    employee_id: str | None = None
    # Only filled in on the company-wide list (GET /claims?all_claims=true) for Finance/reports.
    employee_name: str | None = None
    trip_purpose: str | None = None
    travel_type: str = "NON_PROJECT"
    project_code: str | None = None
    departure_date: date | None = None
    return_date: date | None = None
    office_location: str | None = None
    from_city: str | None = None
    destination_city: str | None = None
    destination_city_group: str | None = None
    reimbursement_category: ReimbursementCategory = ReimbursementCategory.TRAVEL
    advance_received: Decimal
    status: ClaimStatus
    claim_reference: str | None = None
    current_approval_stage: int | None = None
    relocation_request_id: int | None = None
    undertaking_accepted_at: datetime | None = None
    undertaking_text: str | None = None
    description: str | None = None
    remarks: str | None = None
    approved_amount: Decimal | None = None
    payment_utr: str | None = None
    payment_amount: Decimal | None = None
    tds_deduction: Decimal = Decimal("0")
    payment_recorded_at: datetime | None = None
    reject_reason: str | None = None
    submitted_at: datetime | None = None
    compliance_report: dict | None = None
    created_at: datetime
    # When it was last saved — the Travel claim form reopens the most recently saved draft.
    updated_at: datetime | None = None
    expenses: list[ClaimExpenseOut] = Field(default_factory=list)
    invoice_ids: list[int] = Field(default_factory=list)
    trip_ids: list[int] = Field(default_factory=list)
    # Trips without a bill on it (filled in where the claim is read with get_claim_bundle).
    vehicle_trips: list[VehicleTripOut] = Field(default_factory=list)
    # Travel claims, while editable: where the claim stands against its trip's claim window
    # ({status: ON_TIME/LATE/ARCHIVED, days_since_trip, trip_end, late_after_days,
    # archive_after_days}) and, when late, its late-claim exception.
    claim_window: dict | None = None
    late_claim: LateClaimOut | None = None


class PolicyCheckOut(BaseModel):
    id: int
    city_group: str | None = None
    total_claimed: Decimal
    advance_received: Decimal
    net_payable: Decimal
    exceptions: list[dict] = Field(default_factory=list)
    gst_summary: dict
    expenses: list[ClaimExpenseOut] = Field(default_factory=list)
    claim_window: dict | None = None
    late_claim: LateClaimOut | None = None
