"""Changes to an approved or booked trip, asked for by its traveller (since 14/12/2026).

A traveller can remove a leg, add one or change one (its date, cities or mode, or who books it).
The change goes through the travel requests' approval route (or, when it adds a flight that their
level needs air travel approved for, the travel exception route); the trip stays as it is until the
change is approved, and is untouched when it's rejected or withdrawn. One change at a time per trip.
See services/travel_change_service.
"""

import enum
from datetime import datetime

from decimal import Decimal

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class TravelChangeStatus(str, enum.Enum):
    PENDING = "PENDING"  # on the approval route
    PENDING_EXCEPTION = "PENDING_EXCEPTION"  # on the travel exception route
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"  # by the traveller, before it was decided
    CANCELLED = "CANCELLED"  # the trip was cancelled while the change waited


OPEN_CHANGE_STATUSES = (TravelChangeStatus.PENDING.value, TravelChangeStatus.PENDING_EXCEPTION.value)


class TravelRequestChange(Base):
    """One change asked for on a trip. `legs`: the trip as the traveller wants it, in travel order
    — each {seq, mode, from_city, to_city, travel_date, booked_by, pick}; `seq` is the leg's
    number on the trip (a new leg's is the number it will get). `diff`: what that does to each of
    the trip's legs, worked out when they asked and kept as it was — {kind: KEEP / CHANGE /
    REMOVE / ADD, seq, old, new, ...}, the old leg with its ticket (see
    travel_change_service.plan_change)."""

    __tablename__ = "travel_request_changes"
    __table_args__ = (UniqueConstraint("travel_request_id", "change_number", name="uq_travel_request_changes_number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(
        ForeignKey("travel_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    change_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # The trip's traveller: whose route the change follows (as the trip's own does).
    employee_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=TravelChangeStatus.PENDING.value, index=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    legs: Mapped[list] = mapped_column(JSON, nullable=False)
    diff: Mapped[list] = mapped_column(JSON, nullable=False)
    # Days from when it was asked to the first leg it touches (0 = that leg is today).
    days_before_travel: Mapped[int | None] = mapped_column(Integer)
    current_approval_stage: Mapped[int | None] = mapped_column(Integer)
    # As on a trip (workflow_service.set_approval_route): the CEO's route for the CEO's own.
    approval_route: Mapped[str | None] = mapped_column(String(32))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # When the approved change was made to the trip.
    applied_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    @property
    def reference(self) -> str:
        # trip_reference: the trip's saved number, read with the change (app/models/__init__.py).
        return change_reference(self.travel_request_id, self.change_number, getattr(self, "trip_reference", None))


def change_reference(travel_request_id: int, change_number: int, trip_reference: str | None = None) -> str:
    """'SIL-TR-102-007 · Change 1' ('TR-0020 · Change 1' on a trip raised before those numbers)."""
    from app.core.references import trip_ref

    return f"{trip_ref(travel_request_id, trip_reference)} · Change {change_number}"


class TravelChangeApprovalStage(Base):
    """One step of a change's approval route — the same shape and SLA bookkeeping as
    TravelRequestApprovalStage (statuses PENDING / APPROVED / REJECTED / NOT_STARTED /
    SLA_SKIPPED / ..., and WITHDRAWN once the change is withdrawn or cancelled)."""

    __tablename__ = "travel_change_approval_stages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    change_id: Mapped[int] = mapped_column(
        ForeignKey("travel_request_changes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage_number: Mapped[int] = mapped_column(Integer, nullable=False)
    stage_label: Mapped[str] = mapped_column(String(128), nullable=False)
    required_role: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="NOT_STARTED")
    sla_deadline_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    sla_breached_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)

class TicketTaskStatus(str, enum.Enum):
    OPEN = "OPEN"  # waiting for its booker
    DONE = "DONE"  # cancelled / rescheduled, with the charges
    VOID = "VOID"  # no longer needed (the trip was cancelled or deleted first)


TASK_CANCEL = "CANCEL"
TASK_RESCHEDULE = "RESCHEDULE"
# How a ticket was dealt with: cancelled (charges), rescheduled with the same airline / railway /
# operator, or cancelled and booked with another (both: a new ticket and the charges).
OUTCOME_CANCELLED = "CANCELLED"
OUTCOME_RESCHEDULED = "RESCHEDULED"
OUTCOME_REBOOKED = "REBOOKED"


class TravelTicketTask(Base):
    """A ticket an approved change needs dealt with (travel_change_apply): one per old ticket — a
    removed leg's (or one whose mode or booker changed) to CANCEL, a changed leg's to RESCHEDULE.
    Whose it is: `booker` COMPANY — `mode`'s agent (FLIGHT / TRAIN), the Travel Desk for a bus or
    an agent with no email — or SELF, the traveller. Done with the charges (₹0 allowed) and, for a
    reschedule, the new ticket, which takes the old one's place on the leg (the same ticket row and
    trip, so claims stay linked): `old_leg` keeps the leg and its ticket as they were."""

    __tablename__ = "travel_ticket_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(
        ForeignKey("travel_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    change_id: Mapped[int] = mapped_column(
        ForeignKey("travel_request_changes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The leg's number: a removed leg's old one; a rescheduled leg keeps its number.
    leg_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    booker: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=TicketTaskStatus.OPEN.value, index=True)
    ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("travel_request_tickets.id", ondelete="SET NULL"), nullable=True
    )
    travel_trip_id: Mapped[int | None] = mapped_column(ForeignKey("travel_trips.id", ondelete="SET NULL"), nullable=True)
    # The leg and its ticket as they were: {from_city, to_city, travel_date, mode, label, ticket:
    # {pnr, provider, amount, travel_class, filename, storage_path, content_type}}.
    old_leg: Mapped[dict] = mapped_column(JSON, nullable=False)
    # RESCHEDULE: the leg as changed ({from_city, to_city, travel_date, mode, label, pick}).
    new_leg: Mapped[dict | None] = mapped_column(JSON)
    outcome: Mapped[str | None] = mapped_column(String(16))
    charges: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # The traveller's receipt for their charges (needed when they're more than ₹0) and the bill it
    # was made into, ready to claim.
    receipt_path: Mapped[str | None] = mapped_column(String(512))
    receipt_filename: Mapped[str | None] = mapped_column(String(255))
    receipt_content_type: Mapped[str | None] = mapped_column(String(128))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime)
    done_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # An agent has no account: the email their link went to.
    done_by_agent_email: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TripIssueStatus(str, enum.Enum):
    OPEN = "OPEN"  # waiting on IT Admin
    REOPENED = "REOPENED"  # IT Admin opened the trip for one change
    CHANGE_REQUESTED = "CHANGE_REQUESTED"  # the traveller sent that change (change_id)
    CLOSED = "CLOSED"  # IT Admin closed it with a reply


# Still with IT Admin or the traveller: a trip has one at a time.
LIVE_ISSUE_STATUSES = (TripIssueStatus.OPEN.value, TripIssueStatus.REOPENED.value)


class TripIssue(Base):
    """A problem the traveller reported on a trip that's under way or over, which can't be changed
    directly any more (asked for on 21/12/2026): what went wrong, in their words. IT Admin either
    reopens the trip for one change (which then goes through the usual approval route, legs already
    travelled included) or closes the issue with a reply. See services/trip_issue_service."""

    __tablename__ = "trip_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(
        ForeignKey("travel_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    raised_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=TripIssueStatus.OPEN.value, index=True)
    # IT Admin's note when reopening (optional) or reply when closing (required).
    admin_note: Mapped[str | None] = mapped_column(Text)
    handled_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    handled_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The change the traveller sent once it was reopened.
    change_id: Mapped[int | None] = mapped_column(
        ForeignKey("travel_request_changes.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
