from app.models.admin_edit import RequestAdminEdit
from app.models.auth import RefreshToken, Role, User
from app.models.budget import BudgetConfig, DepartmentBudget, ManagerBudget
from app.models.claim_workflow import (
    AdvanceRequest,
    ClaimApprovalStage,
    ExceptionApproval,
    ExceptionItemDecision,
    ExceptionRequest,
    ExceptionRequestItem,
    Notification,
    NotificationCategory,
    NotificationTemplate,
    WorkflowConfigRow,
)
from app.models.employee import AuditChainHead, AuditLog, Employee
from app.models.expense_category import CompanyProfile, ExpenseCategory
from app.models.finance import (
    ERPLedgerEntry,
    ERPPostStatus,
    ReportFormat,
    ScheduledReport,
    ScheduleFrequency,
)
from app.models.holiday import CompanyHoliday
from app.models.mfa import LoginOTP, TrustedDevice
from app.models.policy import (
    AirClass,
    AirEligibility,
    CityGroup,
    CityGroupTier,
    ExpenseLimit,
    ImpactLevel,
    PolicyStatus,
    PolicyVersion,
)
from app.models.reimbursement import (
    ClaimDraft,
    ClaimExpense,
    ClaimInvoice,
    ClaimStatus,
    ClaimTrip,
    GstinValidationCache,
    GstinValidationStatus,
    Invoice,
    InvoiceField,
    InvoiceLineItem,
    InvoiceStatus,
)
from app.models.travel_booking import (
    LocalConveyanceClaim,
    LocalConveyanceStatus,
    TravelMode,
    TravelTrip,
    TripStatus,
)
from app.models.reference_counter import ReferenceCounter
from app.models.relocation import RelocationApprovalStage, RelocationRequest
from app.models.travel_change import TravelChangeApprovalStage, TravelRequestChange, TravelTicketTask, TripIssue
from app.models.travel_request import (
    NearbyStations,
    ProjectNotificationRecipient,
    TravelOptionSearch,
    TravelRequest,
    TravelRequestApprovalStage,
    TravelRequestOption,
    TravelRequestSupportingDocument,
    TravelRequestTicket,
)

__all__ = [
    "RequestAdminEdit",
    "TravelChangeApprovalStage",
    "TravelRequestChange",
    "TravelTicketTask",
    "TripIssue",
    "RelocationApprovalStage",
    "RelocationRequest",
    "AdvanceRequest",
    "AirEligibility",
    "AirClass",
    "AuditChainHead",
    "AuditLog",
    "BudgetConfig",
    "ClaimApprovalStage",
    "ClaimDraft",
    "ClaimExpense",
    "ClaimInvoice",
    "ClaimTrip",
    "ExceptionApproval",
    "ClaimStatus",
    "CityGroup",
    "CityGroupTier",
    "CompanyHoliday",
    "CompanyProfile",
    "DepartmentBudget",
    "Employee",
    "ExceptionRequest",
    "ExceptionRequestItem",
    "ExceptionItemDecision",
    "ExpenseCategory",
    "ERPPostStatus",
    "ERPLedgerEntry",
    "ExpenseLimit",
    "GstinValidationCache",
    "GstinValidationStatus",
    "ImpactLevel",
    "Invoice",
    "ManagerBudget",
    "Notification",
    "NotificationCategory",
    "NotificationTemplate",
    "ProjectNotificationRecipient",
    "InvoiceField",
    "InvoiceLineItem",
    "InvoiceStatus",
    "ReportFormat",
    "PolicyStatus",
    "PolicyVersion",
    "RefreshToken",
    "ScheduleFrequency",
    "ScheduledReport",
    "WorkflowConfigRow",
    "Role",
    "LocalConveyanceClaim",
    "LocalConveyanceStatus",
    "TravelMode",
    "TravelRequest",
    "TravelRequestOption",
    "TravelRequestSupportingDocument",
    "TravelRequestTicket",
    "TravelOptionSearch",
    "NearbyStations",
    "TravelTrip",
    "TripStatus",
    "User",
    "LoginOTP",
    "ReferenceCounter",
    "TrustedDevice",
]


def _trip_number_columns() -> None:
    """The trip's saved number (SIL-TR-102-007, app/core/references.py) read along with anything
    that points at a trip by id, so its number can be shown without loading the trip:
    TravelTrip / ExceptionRequest.travel_request_reference and TravelRequestChange.trip_reference.
    Empty for trips raised before numbers were saved (they show TR-0011 from the id).

    Read-only, and kept as loaded through a flush (expire_on_flush=False) so it never needs a
    lazy load: a row made in this session has none (blank) unless the code making it sets it from
    the trip, as it does, until the row is read again."""
    from sqlalchemy import event, select
    from sqlalchemy.orm import column_property

    def number_of(trip_id_column):
        return column_property(
            select(TravelRequest.reference)
            .where(TravelRequest.id == trip_id_column)
            .correlate_except(TravelRequest)
            .scalar_subquery(),
            expire_on_flush=False,
        )

    for model, key, trip_id in (
        (TravelTrip, "travel_request_reference", TravelTrip.travel_request_id),
        (ExceptionRequest, "travel_request_reference", ExceptionRequest.travel_request_id),
        (TravelRequestChange, "trip_reference", TravelRequestChange.travel_request_id),
    ):
        setattr(model, key, number_of(trip_id))

        # A row made in this session starts with it blank (or as the code making it sets it):
        # left unset, reading it would load it lazily, which async sessions can't do.
        @event.listens_for(model, "init")
        def _start_blank(target, args, kwargs, key=key):
            kwargs.setdefault(key, None)


_trip_number_columns()
