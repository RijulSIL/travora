"""Travel request API schemas."""

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.travel_request import TravelRequestMode, TravelRequestTravelType
from app.schemas.common import check_email_address


class TravelRequestTicketAttachmentOut(BaseModel):
    """Ticket artifact metadata (no filesystem path exposed)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    leg_sequence: int = 1
    original_filename: str
    content_type: str
    file_size_bytes: int
    pnr_or_booking_ref: str | None = None
    notes_for_employee: str | None = None
    # The fare and who it's with (the airline / railway / operator a self-booked ticket names).
    ticket_amount: Decimal | None = None
    external_booking_source: str | None = None
    # The file's content hash: legs whose tickets share it are on one ticket (shared_ticket).
    file_sha256: str | None = None


class TravelRequestSupportingDocumentOut(BaseModel):
    """Travel Desk-uploaded supporting document metadata (no filesystem path exposed)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    original_filename: str
    content_type: str
    file_size_bytes: int
    description: str | None = None
    uploaded_at: datetime


class SupportingDocumentUploadOut(TravelRequestSupportingDocumentOut):
    # The request's status after the upload (additional documents don't change it).
    request_status: str


class TravelRequestSegmentOut(BaseModel):
    """One independently-ticketable leg of a request: the whole trip for ONE_WAY, onward/return
    for ROUND_TRIP, or one row per TravelRequestLeg for MULTI_CITY."""

    seq: int
    label: str
    mode: str
    from_city: str | None = None
    to_city: str | None = None
    travel_date: date | None = None
    # Who books this leg: COMPANY (the travel agent / Travel Desk) or SELF (the traveller).
    booked_by: str = "COMPANY"
    ticket: TravelRequestTicketAttachmentOut | None = None


class LegBookingIn(BaseModel):
    """Who books one leg of a new trip whose booked_by is MIXED (legs numbered 1..N as on the form)."""

    seq: int = Field(..., ge=1, le=50)
    booked_by: str = Field(..., max_length=16)


class TravelRequestLegIn(BaseModel):
    travel_mode: TravelRequestMode | str | None = None
    from_city: str = Field(..., min_length=1, max_length=128)
    to_city: str = Field(..., min_length=1, max_length=128)
    travel_date: date
    preferred_time: str | None = None

class TravelRequestLegOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    leg_sequence: int
    travel_mode: str | None = None
    from_city: str
    to_city: str
    travel_date: date
    preferred_time: str | None = None
    booked_by: str = "COMPANY"

class LegPickIn(BaseModel):
    seq: int
    choice: str  # "option" (picked from the search) or "own" (described in a note)
    option: dict | None = None
    # Flights: up to 3 picked from the search, best first (`option` alone: an older client's one).
    options: list[dict] = Field(default_factory=list, max_length=3)
    note: str | None = Field(default=None, max_length=500)
    searched_at: str | None = None
    time_windows: list[str] = Field(default_factory=list, max_length=4)  # flights: when they want to leave
    bus_types: list[str] = Field(default_factory=list, max_length=5)  # bus legs (choice "bus"): kinds of bus
    # Train and bus legs: the earliest they can leave and the latest they must arrive, "YYYY-MM-DDTHH:MM".
    leave_after: str | None = Field(default=None, max_length=32)
    reach_by: str | None = Field(default=None, max_length=32)


class TravelOptionSearchIn(BaseModel):
    mode: str
    from_city: str = Field(..., min_length=1, max_length=128)
    to_city: str = Field(..., min_length=1, max_length=128)
    travel_date: date
    # NIGHT / MORNING / AFTERNOON / EVENING — at least one; only the departure time has to fall in it
    time_windows: list[str] = Field(..., min_length=1, max_length=4)


class TravelRequestCreate(BaseModel):
    trip_type: str = "ONE_WAY"
    travel_mode: TravelRequestMode | str = Field(...)
    from_city: str | None = None
    to_city: str | None = None
    travel_date: date | None = None
    return_date: date | None = None
    travel_type: TravelRequestTravelType | str = TravelRequestTravelType.NON_PROJECT.value
    project_code: str | None = None
    purpose: str | None = None
    notes: str | None = None
    legs: list[TravelRequestLegIn] | None = None
    # One choice per ticketable leg — see travel_request_service.validate_leg_picks.
    leg_picks: list[LegPickIn] = Field(default_factory=list)
    # The traveller's ID — all required (travel_id_proof_service.clean_traveller_id). The file is
    # uploaded first (POST /travel-requests/id-proof) and referred to by its `ref`.
    id_name: str | None = Field(default=None, max_length=255)
    id_type: str | None = Field(default=None, max_length=32)
    id_proof_ref: str | None = Field(default=None, max_length=80)
    id_proof_filename: str | None = Field(default=None, max_length=255)
    # "Save this as my ID for next time": the ID above also becomes the one on their profile.
    save_id_to_profile: bool = False
    # VEG / NON_VEG for this trip (the profile's when left out).
    meal_preference: str | None = Field(default=None, max_length=16)
    # Optional — needed for international travel (travel_id_proof_service.clean_passport).
    passport_number: str | None = Field(default=None, max_length=32)
    passport_expiry: date | None = None
    # Who books the tickets: COMPANY (the travel agent / Travel Desk books every leg once approved),
    # SELF (the employee books every leg and uploads its ticket once approved: /{id}/self-tickets), or
    # MIXED — each leg's own choice in `leg_booking` (since 14/12/2026).
    booked_by: str = Field(default="COMPANY", max_length=16)
    leg_booking: list[LegBookingIn] = Field(default_factory=list, max_length=50)


class SelfTicketIn(BaseModel):
    """One leg's ticket on an approved self-booked request (its file uploaded first to
    /{id}/self-tickets/upload, which gives the `ref`)."""

    # The leg's number (legs keep their numbers for good, so a trip that was changed can have gaps).
    seq: int = Field(..., ge=1, le=99)
    ref: str = Field(..., max_length=80)
    filename: str | None = Field(default=None, max_length=255)
    pnr_or_booking_ref: str | None = Field(default=None, max_length=128)
    provider: str | None = Field(default=None, max_length=64)
    ticket_amount: str | None = Field(default=None, max_length=32)


class SelfTicketsSubmitIn(BaseModel):
    tickets: list[SelfTicketIn] = Field(..., min_length=1, max_length=12)
    # "Claim the fares": a travel claim with these tickets is created and submitted straight away.
    claim_fares: bool = False


class SelfTicketClaimOut(BaseModel):
    """What happened to the fares claim: submitted, kept as a draft (with why), or not created."""

    status: str
    claim_id: int | None = None
    claim_reference: str | None = None
    message: str


class TravelRequestExceptionCreate(TravelRequestCreate):
    justification: str = Field(..., min_length=1, max_length=2000)


class TravelExceptionApprovalOut(BaseModel):
    required_role: str
    status: str
    acted_at: datetime | None = None
    comment: str | None = None


class TravelExceptionSummaryOut(BaseModel):
    id: int
    exception_type: str
    exception_types: list[str] = Field(default_factory=list)
    status: str
    description: str | None = None
    decision_comment: str | None = None
    approvals: list[TravelExceptionApprovalOut] = Field(default_factory=list)


class AdminEditNoteOut(BaseModel):
    """An IT admin's edit of a request, as everyone who sees the request is told of it: when, that
    it was IT Admin with permission, and which fields — never the reason or the proof (those are on
    Audit Logs)."""

    model_config = ConfigDict(from_attributes=True)

    edited_at: datetime
    edited_by: str = "IT Admin"
    changed_fields: list[str] = Field(default_factory=list)
    switched_to_self: bool = False
    switched_to_company: bool = False


class TravelRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    # SIL-TR-102-007; empty on trips raised before 15/12/2026 (shown as TR-0011 from the id).
    reference: str | None = None
    employee_user_id: int
    trip_type: str
    travel_mode: str
    from_city: str | None
    to_city: str | None
    travel_date: date | None
    return_date: date | None
    travel_type: str = TravelRequestTravelType.NON_PROJECT.value
    project_code: str | None = None
    purpose: str | None = None
    notes: str | None = None
    leg_picks: list[dict] | None = None
    # The traveller's name as per ID, which ID, and whether a copy is attached (open it with
    # GET /travel-requests/{id}/id-proof).
    id_name: str | None = None
    id_type: str | None = None
    has_id_proof: bool = False
    id_proof_filename: str | None = None
    # VEG / NON_VEG for this trip, and the optional passport (empty on older requests).
    meal_preference: str | None = None
    passport_number: str | None = None
    passport_expiry: date | None = None
    # COMPANY / SELF (who books the tickets), and when the Travel Desk cancelled it once booked.
    booked_by: str = "COMPANY"
    desk_cancelled_at: datetime | None = None
    status: str
    rejection_reason: str | None = None
    requested_at: datetime
    updated_at: datetime | None = None
    # Multi-city trips' legs (one-way and round trips also keep theirs as rows since 14/12/2026, but
    # screens read those from the trip's own fields; every trip's legs, with who books each, are in
    # `segments`).
    legs: list[TravelRequestLegOut] | None = None
    exception: TravelExceptionSummaryOut | None = None
    segments: list[TravelRequestSegmentOut] = Field(default_factory=list)
    supporting_documents: list[TravelRequestSupportingDocumentOut] = Field(default_factory=list)
    # Whether any travel agent has been sent a booking link for this request — the Travel Desk shows
    # the "With agent" pill from this while still APPROVED/PARTIALLY_BOOKED.
    sent_to_agent: bool = False
    # Which agents have a link: FLIGHT, TRAIN, or ALL (one sent before agents were split) — the
    # desk's "Send to / Resend to flight agent" etc.
    agent_modes: list[str] = Field(default_factory=list)
    # "Edited by IT Admin with permission" (admin_edit_service), oldest first.
    admin_edits: list[AdminEditNoteOut] = Field(default_factory=list)
    # The traveller's change waiting for approval, if any ({id, reference, change_number, status,
    # created_at} — travel_change_service.open_change_brief), and how many changes it has had.
    open_change: dict | None = None
    changes_count: int = 0
    # The newest issue the traveller reported on it ({id, status, description, admin_note, ...} —
    # trip_issue_service.issue_brief), and whether they can report one now.
    issue: dict | None = None
    can_report_issue: bool = False
    # The old tickets approved changes left to cancel or reschedule, and how each went
    # (travel_ticket_task_service.task_out), oldest first.
    tasks: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def _legs_for_multi_city_only(self):
        # Only multi-city trips list `legs` (screens draw one-way / round trips from the trip's own
        # fields); in travel order.
        if self.trip_type != "MULTI_CITY":
            self.legs = None
        elif self.legs:
            self.legs = sorted(self.legs, key=lambda leg: (leg.travel_date, leg.leg_sequence))
        return self


class TravelRequestListItemOut(BaseModel):
    request: TravelRequestOut
    ticket: TravelRequestTicketAttachmentOut | None = None


class DeskQueueItemOut(BaseModel):
    request: TravelRequestOut
    employee_display_name: str
    impact_level_code: str
    # Approver queue only: earlier stages whose approver missed their SLA (request passed on).
    sla_passed_over: list[str] = Field(default_factory=list)
    # Approver queue only: who is asking (employee_card_service).
    employee_card: dict | None = None


class TravelChangeLegIn(BaseModel):
    """One leg of the trip as the traveller wants it: `seq` is the trip's own leg (None for a new
    one); `pick` the company's legs' choice of travel, as on a new request (LegPickIn's fields)."""

    seq: int | None = None
    mode: str
    from_city: str = Field(..., max_length=128)
    to_city: str = Field(..., max_length=128)
    travel_date: date
    booked_by: str = "COMPANY"
    pick: dict | None = None


class TravelChangeIn(BaseModel):
    reason: str = Field(..., max_length=2000)
    legs: list[TravelChangeLegIn] = Field(default_factory=list, max_length=12)


class TravelRejectIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=2000)


class TravelApproveIn(BaseModel):
    comment: str | None = Field(default=None, max_length=2000)


class TravelDeskCancelIn(BaseModel):
    """Travel Desk cancelling a booked trip: an optional reason, passed on to the traveller."""

    reason: str | None = Field(default=None, max_length=500)


class EntitlementNoteOut(BaseModel):
    impact_level: str
    text: str


class TicketUploadForm(BaseModel):
    """JSON optional fields for desk upload (also accepted as Form fields)."""

    leg_sequence: int = 1
    pnr_or_booking_ref: str | None = None
    provider: str | None = None
    notes_for_employee: str | None = None


class TravelOptionOut(BaseModel):
    """One entry of an admin-managed travel-request dropdown."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    option_type: str
    value: str
    label: str
    is_active: bool
    # Only meaningful on a TRIP_PURPOSE row — see TravelRequestOption's docstring.
    notify_project_stakeholders: bool = False


class TravelOptionsOut(BaseModel):
    """Active options the travel request form offers."""

    project_codes: list[TravelOptionOut] = Field(default_factory=list)
    trip_purposes: list[TravelOptionOut] = Field(default_factory=list)


class TravelOptionIn(BaseModel):
    option_type: str
    value: str = Field(..., min_length=1, max_length=128)
    label: str | None = Field(default=None, max_length=255)


class TravelOptionUpdateIn(BaseModel):
    # Omit to keep the current value. Changing it only affects new requests — ones already using
    # it keep the old value (the rename is in the audit log).
    value: str | None = Field(default=None, min_length=1, max_length=128)
    label: str = Field(..., min_length=1, max_length=255)
    is_active: bool = True
    notify_project_stakeholders: bool = False


class ProjectRecipientIn(BaseModel):
    project_code: str = Field(..., min_length=1, max_length=128)
    email: str = Field(..., min_length=3, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)

    _valid_email = field_validator("email")(check_email_address)


class ProjectRecipientUpdateIn(BaseModel):
    # project_code is deliberately absent — moving a recipient to a different project is an
    # add-to-the-new-one/remove-from-the-old-one action, not an edit of this row.
    email: str = Field(..., min_length=3, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)

    _valid_email = field_validator("email")(check_email_address)


class ProjectRecipientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_code: str
    email: str
    display_name: str | None = None


class CityExpenseLimitOut(BaseModel):
    """What the travel policy allows the requester to spend in one destination city."""

    city: str
    city_group: str
    city_group_name: str | None = None
    impact_level: str
    # None when no limit row is configured for this level/city-group combination.
    hotel_cap: Decimal | None = None
    hotel_is_hard_block: bool = False
    food_cap: Decimal | None = None
    food_is_hard_block: bool = False
    incidental_cap: Decimal | None = None
    incidental_is_hard_block: bool = False
    day_visit_cap: Decimal | None = None
    day_visit_is_hard_block: bool = False
    has_limits: bool = False


class PublicAgentBookingSegmentOut(BaseModel):
    """One leg of the trip as shown on the travel agent's public /book/{token} page — deliberately
    narrower than TravelRequestSegmentOut: no ticket file metadata, just whether it's done."""

    seq: int
    label: str
    mode: str
    from_city: str | None = None
    to_city: str | None = None
    travel_date: date | None = None
    ticketed: bool = False
    # Its ticket is being rescheduled by an approved trip change (the page's "Changes to make"):
    # not booked again until the new ticket is in.
    rescheduling: bool = False
    # What the traveller asked for on this leg (see travel_request_service.agent_leg_pick).
    pick: dict | None = None
    # The option an admin chose for this leg ("Book this one": option_index, option, chosen_by,
    # chosen_at — agent_conversation_service.agreed_choices). None: the agent can't book it yet.
    agreed: dict | None = None


class PublicAgentBookingOut(BaseModel):
    # The traveller's name as per ID and which ID; the copy opens at /{token}/id-proof.
    id_name: str | None = None
    id_type: str | None = None
    has_id_proof: bool = False
    # "Veg" / "Non-veg", and the passport for an international booking (when given).
    meal_preference: str | None = None
    passport_number: str | None = None
    passport_expiry: date | None = None
    """Everything (and only this) the agent's public booking page may show — see
    travel_request_service.agent_booking_summary. No employee id, exception, or other request's
    data is ever included here."""

    reference: str
    # Whose link this is: FLIGHT (the flight agent's legs), TRAIN, or ALL (every leg; a link sent
    # before agents were split). `segments` holds only this agent's legs.
    agent_mode: str = "ALL"
    employee_name: str
    trip_type: str
    notes: str | None = None
    impact_level: str
    entitlement_text: str
    segments: list[PublicAgentBookingSegmentOut] = Field(default_factory=list)
    # An IT admin switched the trip to self booking (admin_edit_service), or this link was
    # cancelled by such a switch: the booking for this traveller is no longer valid. The page shows
    # only `notice` (who and the trip's reference) — no legs, nothing to book.
    switched_to_self: bool = False
    booking_invalid: bool = False
    switched_at: datetime | None = None
    notice: str | None = None
    # What IT admins changed on the trip (only this agent's legs, nothing internal), newest first:
    # [{changed_at, switched_to_self, changes: [{label, before, after}]}].
    changes: list[dict] = Field(default_factory=list)
    # The tickets an approved trip change left this agent to cancel or reschedule
    # (travel_ticket_task_service.task_out; open ones only).
    tasks: list[dict] = Field(default_factory=list)
