import enum
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ClaimApprovalStageStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    SENT_BACK = "SENT_BACK"
    REJECTED = "REJECTED"


class AdvanceRequestStatus(str, enum.Enum):
    IN_APPROVAL = "IN_APPROVAL"
    APPROVED = "APPROVED"
    DISBURSED = "DISBURSED"
    SETTLED = "SETTLED"
    REJECTED = "REJECTED"
    SENT_BACK = "SENT_BACK"


class ExceptionRequestStatus(str, enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    # Closed without a decision — its claim was sent back, rejected, or another exception on it
    # was rejected (which rejects the whole claim), so there's nothing left to approve.
    CANCELLED = "CANCELLED"
    # A claim's exception request whose approver sent some of its exceptions back to the
    # employee: it waits with them, and picks up again at that same step when they resubmit.
    SENT_BACK = "SENT_BACK"


class ExceptionItemDecisionValue(str, enum.Enum):
    """What one approver decided for one exception on a claim (see ExceptionItemDecision)."""

    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    SENT_BACK = "SENT_BACK"


class NotificationCategory(str, enum.Enum):
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    CLAIM_UPDATE = "CLAIM_UPDATE"
    PAYMENT = "PAYMENT"
    SLA_BREACH = "SLA_BREACH"
    ADVANCE = "ADVANCE"
    EXCEPTION = "EXCEPTION"
    SYSTEM = "SYSTEM"


class ClaimApprovalStage(Base):
    __tablename__ = "claim_approval_stages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claim_drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    stage_number: Mapped[int] = mapped_column(Integer, nullable=False)
    stage_label: Mapped[str] = mapped_column(String(128), nullable=False)
    required_role: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ClaimApprovalStageStatus.PENDING.value)
    sla_deadline_at: Mapped[datetime | None] = mapped_column(DateTime)
    # SLA bookkeeping (see app.workers.sla_monitor): when the approver was last emailed about
    # this stage (assignment or daily 10 am reminder), and when its SLA ran out.
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    sla_breached_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)


class AdvanceConfig(Base):
    """Single-row org-wide switch for advances (same pattern as DelegationConfig), set on Admin ->
    Company Profile. While it's off nothing about advances shows anywhere — the Advances page,
    the advance on My profile, taking an advance off a payment, the reminders — and the Advances
    API refuses; the advances themselves are kept, so turning it back on brings them back. No
    row means on (advance_service.is_advances_enabled)."""

    __tablename__ = "advance_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class AdvanceRequest(Base):
    """A cash advance Finance grants directly to an employee — no approval chain (Finance is
    both the grantor and the only role that can ever see or manage these). An employee has at
    most one *active* grant at a time (see workflow_service.create_advance_grant) — a new grant
    while one is still active tops it up instead of creating a second row, so a fully-drawn
    grant can never look active again just because the employee gets a new one later."""

    __tablename__ = "advance_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    # `amount` is the current remaining allocation on THIS grant — both a claim payment and a
    # Settle Up draw it down directly (see workflow_service._draw_down_advance), crediting
    # `consumed_via_claims`/`consumed_via_settlement` respectively, so it's always the real
    # remaining figure. `granted_amount` is frozen at grant time (only an explicit Edit, or a
    # top-up merge, changes it) so the archive view can always show what was actually granted.
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    granted_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    consumed_via_claims: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    consumed_via_settlement: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    purpose: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=AdvanceRequestStatus.APPROVED.value)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ExceptionRequest(Base):
    __tablename__ = "exception_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int | None] = mapped_column(ForeignKey("claim_drafts.id"), nullable=True, index=True)
    travel_request_id: Mapped[int | None] = mapped_column(ForeignKey("travel_requests.id"), nullable=True, index=True)
    # Raised by a change to the trip (travel_change_service), not by the trip itself: deciding it
    # decides the change and never touches the trip. travel_request_id is the trip's either way.
    travel_change_id: Mapped[int | None] = mapped_column(
        ForeignKey("travel_request_changes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    # Primary/first type — kept for backward-compat filtering and display where a single
    # label is enough. `exception_types` is the source of truth for what this request covers.
    exception_type: Mapped[str] = mapped_column(String(128), nullable=False)
    # A travel request that trips multiple distinct policy checks at once (e.g. both
    # short-notice flight booking AND air-travel-locked-for-level) still gets exactly one
    # ExceptionRequest — this holds every type it covers, and the approval chain built for
    # it is the union of each type's required-approver roles (see _merge_exception_chains).
    exception_types: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    description: Mapped[str | None] = mapped_column(Text)
    # Claim-sourced requests only: which expense this was raised for and its amount at submit.
    # An approved request is reused on resubmission (after a send-back) only while that
    # expense's amount is unchanged — otherwise the employee is asked for a fresh reason.
    expense_category_name: Mapped[str | None] = mapped_column(String(128))
    claimed_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ExceptionRequestStatus.PENDING.value, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decision_comment: Mapped[str | None] = mapped_column(Text)
    # Which shared exception route (Approval Matrix -> Exception flows) this request follows:
    # CLAIM_EXCEPTIONS or TRAVEL_EXCEPTIONS. NULL on requests raised before the shared routes,
    # which finish on the per-type chain they were created with.
    route_key: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class ExceptionRequestItem(Base):
    """One exception on a claim's exception request — a claim with several flagged expenses gets
    one request listing each of them, and every approver on the route decides each one."""

    __tablename__ = "exception_request_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_request_id: Mapped[int] = mapped_column(
        ForeignKey("exception_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    exception_type: Mapped[str] = mapped_column(String(128), nullable=False)
    expense_category_name: Mapped[str | None] = mapped_column(String(128))
    claimed_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    cap_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    reason: Mapped[str | None] = mapped_column(Text)
    # PENDING (still on the route), SENT_BACK (with the employee), APPROVED (accepted by every
    # step), REJECTED, CANCELLED (the request closed another way), or DROPPED (no longer flagged
    # after the employee changed the claim).
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ExceptionRequestStatus.PENDING.value)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class ExceptionItemDecision(Base):
    """One approver's decision on one exception at one step. Append-only: a step that sent an
    exception back and decides it again after the resubmission gets a second row."""

    __tablename__ = "exception_item_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(
        ForeignKey("exception_request_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    exception_approval_id: Mapped[int] = mapped_column(
        ForeignKey("exception_approvals.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class ExceptionApproval(Base):
    __tablename__ = "exception_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exception_request_id: Mapped[int] = mapped_column(
        ForeignKey("exception_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    required_role: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ExceptionRequestStatus.PENDING.value)
    # Same SLA bookkeeping as ClaimApprovalStage — set when this step becomes the active one.
    sla_deadline_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    sla_breached_at: Mapped[datetime | None] = mapped_column(DateTime)
    acted_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    acted_at: Mapped[datetime | None] = mapped_column(DateTime)
    comment: Mapped[str | None] = mapped_column(Text)


class WorkflowConfigRow(Base):
    __tablename__ = "workflow_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    config_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class NotificationTemplate(Base):
    __tablename__ = "notification_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    template_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="EMAIL")
    subject: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Notification(Base):
    __tablename__ = "notifications"
    # The bell: one person's unread notifications.
    __table_args__ = (Index("ix_notifications_user_read", "user_id", "is_read"),)

    sqlid: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(512))
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    is_read: Mapped[bool] = mapped_column(nullable=False, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)
