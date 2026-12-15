import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class TravelRequestMode(str, enum.Enum):
    FLIGHT = "FLIGHT"
    TRAIN = "TRAIN"
    BUS = "BUS"


class TravelRequestStatus(str, enum.Enum):
    PENDING = "PENDING"
    PENDING_EXCEPTION = "PENDING_EXCEPTION"
    APPROVED = "APPROVED"
    PARTIALLY_BOOKED = "PARTIALLY_BOOKED"
    BOOKED = "BOOKED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class TripType(str, enum.Enum):
    ONE_WAY = "ONE_WAY"
    ROUND_TRIP = "ROUND_TRIP"
    MULTI_CITY = "MULTI_CITY"


class TravelRequestTravelType(str, enum.Enum):
    PROJECT = "PROJECT"
    NON_PROJECT = "NON_PROJECT"


class TravelOptionType(str, enum.Enum):
    """Which admin-managed dropdown a TravelRequestOption row belongs to."""

    PROJECT_CODE = "PROJECT_CODE"
    TRIP_PURPOSE = "TRIP_PURPOSE"


class TravelRequestOption(Base):
    """Admin-managed dropdown entries for the travel request form (Project Code, Trip Purpose).

    `value` is what a TravelRequest stores (project_code / purpose) as a plain string — same
    pattern as CityGroupTier.code, no hard foreign key — so a historical request keeps reading
    exactly as submitted even after its option is later renamed or deactivated. A rename changes
    only this row (and moves a project code's recipients); it's recorded in the audit log, which
    travel_request_service.find_travel_option uses to trace an old value to the option. Options
    are deactivated, never deleted."""

    __tablename__ = "travel_request_options"
    __table_args__ = (UniqueConstraint("option_type", "value", name="uq_travel_request_options_type_value"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    option_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    value: Mapped[str] = mapped_column(String(128), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    # Only meaningful on a TRIP_PURPOSE row: when a PROJECT-type request is submitted with this
    # purpose selected, every email configured for its project_code (ProjectNotificationRecipient
    # below) gets notified — see travel_request_service.notify_project_stakeholders_if_applicable.
    notify_project_stakeholders: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class ProjectNotificationRecipient(Base):
    """Admin-managed "who to email" list for a given project_code (a TravelRequestOption value,
    stored the same unbound way — no FK, see that model's docstring; renaming the code moves
    this list to the new code, so it never gets orphaned). These people
    don't need an account on the system at all — they're just plain email addresses
    notify_project_stakeholders_if_applicable (travel_request_service.py) sends to."""

    __tablename__ = "project_notification_recipients"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_code: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TravelRequest(Base):
    __tablename__ = "travel_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    # Its number, SIL-TR-102-007 (app/core/references.py), given when it's raised. Trips raised
    # before 15/12/2026 have none and keep TR-0011 from their id: show it with `ref`.
    reference: Mapped[str | None] = mapped_column(String(80), nullable=True, unique=True)
    trip_type: Mapped[str] = mapped_column(String(24), nullable=False, default=TripType.ONE_WAY.value)
    travel_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    from_city: Mapped[str | None] = mapped_column(String(128), nullable=True) # Optional for multi-city
    to_city: Mapped[str | None] = mapped_column(String(128), nullable=True) # Optional for multi-city
    travel_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True) # Optional for multi-city
    return_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Value of the selected active TRIP_PURPOSE option (see TravelRequestOption); older rows may
    # still hold the free text that was typed before this became a dropdown.
    purpose: Mapped[str | None] = mapped_column(Text)
    travel_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TravelRequestTravelType.NON_PROJECT.value, server_default="NON_PROJECT"
    )
    # Value of the selected PROJECT_CODE option; only set when travel_type == PROJECT.
    project_code: Mapped[str | None] = mapped_column(String(128))
    # Legacy: the Preferred Cabin Class input was removed from the form, the column is kept
    # only so already-submitted requests keep their data.
    preferred_class: Mapped[str | None] = mapped_column(String(64))
    notes: Mapped[str | None] = mapped_column(Text)
    # The traveler's choice for each ticketable leg, as a recommendation for the Travel Desk:
    # [{"seq": 1, "choice": "option", "option": {...}, "note": None, "searched_at": "..."}, or
    #  {"seq": 2, "choice": "own", "option": None, "note": "Any evening flight after 6 pm"}, or for a
    #  train leg {"choice": "times", "leave_after", "reach_by"}, or for a bus leg {"choice": "bus",
    #  "leave_after", "reach_by", "bus_types": [...]} — each "YYYY-MM-DDTHH:MM" or None, at least one
    #  set, since 08/12/2026 (older train/bus choices have "time_windows" instead); a flight's may
    #  carry time_windows].
    leg_picks: Mapped[list | None] = mapped_column(JSON)
    # The traveller's ID (travel_id_proof_service): full name exactly as on it, which ID it is
    # (AADHAAR, PAN, PASSPORT, ...), and the uploaded copy — stored per user under its content
    # hash (`ref`), so the same file can be reused on later requests. Required on new requests;
    # empty on requests made before it was asked for.
    id_name: Mapped[str | None] = mapped_column(String(255))
    id_type: Mapped[str | None] = mapped_column(String(32))
    id_proof_ref: Mapped[str | None] = mapped_column(String(80))
    id_proof_filename: Mapped[str | None] = mapped_column(String(255))
    id_proof_content_type: Mapped[str | None] = mapped_column(String(128))
    # VEG / NON_VEG for this trip (filled in from the traveller's profile, changeable per request).
    meal_preference: Mapped[str | None] = mapped_column(String(16))
    # Optional — needed for international travel.
    passport_number: Mapped[str | None] = mapped_column(String(32))
    passport_expiry: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=TravelRequestStatus.PENDING.value, index=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    # Which TravelRequestApprovalStage.stage_number is currently active — mirrors
    # ClaimDraft.current_approval_stage. None once the request leaves PENDING (approved/
    # rejected/cancelled) or while it's gated behind an exception (same as claims).
    current_approval_stage: Mapped[int | None] = mapped_column(Integer)
    # "CEO_REQUESTS" on the CEO's own requests (the Approval Matrix's CEO's requests route); NULL =
    # the travel request route, whoever books the trip. "SELF_BOOKED_TRAVEL" only on self-booked
    # trips whose route was set up before 08/12/2026 (they finish on it). Set when the route is set up.
    approval_route: Mapped[str | None] = mapped_column(String(32))
    # Who books the tickets, for the whole trip: COMPANY (the travel agent / Travel Desk books every
    # leg once approved), SELF (the employee books every leg and uploads the tickets), or MIXED (some
    # legs each way, since 14/12/2026). Each leg's own choice is TravelRequestLeg.booked_by, which is
    # what decides who books it; this summary is kept in step with the legs (leg_booking.sync_booked_by).
    booked_by: Mapped[str] = mapped_column(String(16), nullable=False, default="COMPANY", server_default="COMPANY")
    # The number the next new leg gets. Leg numbers are never reused or renumbered: tickets, choices of
    # travel, agent messages and agreed options all refer to a leg by its number.
    next_leg_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # When the Travel Desk cancelled this booked trip (travel_request_service.cancel_booked_trip).
    desk_cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    requested_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )
    # The booking links emailed to the travel agents (one per agent: FLIGHT / TRAIN, or ALL for a
    # link sent before agents were split) — see TravelAgentLink. (The old agent_token /
    # agent_sent_at / agent_sent_by_user_id columns are still in the table, unused.)
    agent_links = relationship(
        "TravelAgentLink",
        order_by="TravelAgentLink.mode",
        lazy="selectin",
        viewonly=True,
    )

    @property
    def ref(self) -> str:
        """Its number to show: SIL-TR-102-007, or TR-0011 for a trip raised before those."""
        from app.core.references import travel_ref

        return travel_ref(self)

    # Every trip's legs as rows (one-way and round trips too, since 14/12/2026 — see
    # travel_request_service._segments_for_request). selectin: so reading a trip's legs never needs an
    # explicit load, whatever query returned it.
    legs = relationship(
        "TravelRequestLeg",
        back_populates="request",
        cascade="all, delete-orphan",
        order_by="TravelRequestLeg.leg_sequence",
        lazy="selectin",
    )
    tickets = relationship(
        "TravelRequestTicket",
        order_by="TravelRequestTicket.leg_sequence, TravelRequestTicket.uploaded_at",
        viewonly=True,
    )
    # Tickets approved changes need cancelled or rescheduled (travel_change_apply). selectin: the
    # booking status counts a leg whose ticket is being rescheduled as not booked yet.
    ticket_tasks = relationship(
        "TravelTicketTask",
        order_by="TravelTicketTask.id",
        lazy="selectin",
        viewonly=True,
    )
    # selectin so every query that returns a TravelRequest (there are many, each with its own
    # selectinload list) serializes safely under the async session without per-site opt-in.
    supporting_documents = relationship(
        "TravelRequestSupportingDocument",
        order_by="TravelRequestSupportingDocument.uploaded_at",
        lazy="selectin",
        viewonly=True,
    )

    # IT admins' edits of this request (admin_edit_service) — everyone who sees it is told it was
    # edited with permission, and which fields.
    admin_edits = relationship(
        "RequestAdminEdit",
        primaryjoin="and_(foreign(RequestAdminEdit.entity_id) == TravelRequest.id, "
        "RequestAdminEdit.entity_type == 'TRAVEL_REQUEST')",
        order_by="RequestAdminEdit.id",
        lazy="selectin",
        viewonly=True,
    )

    @property
    def has_id_proof(self) -> bool:
        return bool(self.id_proof_ref)

    @property
    def live_agent_links(self) -> list:
        """The agents' booking links still in force: none while the trip is self booked, and never
        one cancelled when it was switched to self booking (voided_at) — that stays cancelled even
        if the trip goes back to corporate booking, until the Travel Desk sends the agent a new one."""
        if (self.booked_by or "COMPANY") == "SELF":
            return []
        return [link for link in self.agent_links or [] if link.voided_at is None]

    @property
    def sent_to_agent(self) -> bool:
        """Whether any agent has a booking link in force for this request — the Travel Desk's
        "With agent" pill shows while this is true AND the request is still APPROVED/
        PARTIALLY_BOOKED. Not once it's been switched to self booking: the agents' links only say
        the booking is no longer valid."""
        return bool(self.live_agent_links)

    @property
    def agent_modes(self) -> list[str]:
        """Which agents have a link in force for this request: FLIGHT, TRAIN, or ALL (one sent
        before agents were split, covering every leg)."""
        return [link.mode for link in self.live_agent_links]


class TravelAgentLink(Base):
    """A booking link emailed to one travel agent for one request: the flight agent gets the
    flight legs, the train agent the train legs (bus legs are booked on the Travel Desk). The token
    is the agent's only credential (no login) and is replaced on every resend, so an older emailed
    link stops working. Mode ALL: a link sent before agents were split, covering every leg."""

    __tablename__ = "travel_agent_links"
    __table_args__ = (UniqueConstraint("travel_request_id", "mode", name="uq_travel_agent_links_request_mode"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(ForeignKey("travel_requests.id"), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    agent_email: Mapped[str | None] = mapped_column(String(255))
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    sent_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # Set when an IT admin switched the trip to self booking: the link then only says the booking is
    # no longer valid. A fresh send (issue_agent_booking_links) clears it.
    voided_at: Mapped[datetime | None] = mapped_column(DateTime)


class TravelAdminLink(Base):
    """One admin's private link to talk to the travel agents about one trip (see
    agent_conversation_service) — no sign-in, like the agent's own link. It only works while that
    user is an active admin; it never changes, so every email about the trip carries the same one."""

    __tablename__ = "travel_admin_links"
    __table_args__ = (UniqueConstraint("travel_request_id", "user_id", name="uq_travel_admin_links_request_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(ForeignKey("travel_requests.id"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TravelAgentMessage(Base):
    """One message in the conversation between the admins and one travel agent about one trip.
    `mode` is whose conversation it is (FLIGHT / TRAIN agent, or ALL for a link sent before agents
    were split). kind MESSAGE: text and/or files. OPTIONS: the agent offering tickets for one of
    their legs (`options`, `leg_sequence`). CHOICE: an admin picking one of them (`reply_to_id`,
    `option_index`)."""

    __tablename__ = "travel_agent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(ForeignKey("travel_requests.id"), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    sender: Mapped[str] = mapped_column(String(16), nullable=False)  # AGENT / ADMIN
    sender_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))  # the admin
    sender_email: Mapped[str | None] = mapped_column(String(255))  # the agent's address when sent
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="MESSAGE")
    body: Mapped[str | None] = mapped_column(Text)
    leg_sequence: Mapped[int | None] = mapped_column(Integer)
    options: Mapped[list | None] = mapped_column(JSON)
    reply_to_id: Mapped[int | None] = mapped_column(ForeignKey("travel_agent_messages.id"))
    option_index: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TravelAgentMessageFile(Base):
    """A file sent with a TravelAgentMessage (a fare screenshot, a quote PDF, ...)."""

    __tablename__ = "travel_agent_message_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("travel_agent_messages.id"), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TravelTravellerShare(Base):
    """An agent's message (text, files or ticket options) an admin sent on to the traveller — the
    trip's employee, who sees it in Travora — with the admin's optional note, and the traveller's
    one reply (text and/or the option they'd prefer). The reply is seen only by the admins; when
    an admin passes it on to the agent, `forwarded_message_id` is the message it went as. The
    agent never sees this row (see agent_conversation_service)."""

    __tablename__ = "travel_traveller_shares"
    __table_args__ = (UniqueConstraint("message_id", name="uq_travel_traveller_shares_message"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(ForeignKey("travel_requests.id"), nullable=False, index=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("travel_agent_messages.id"), nullable=False)
    shared_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    reply_body: Mapped[str | None] = mapped_column(Text)
    reply_option_index: Mapped[int | None] = mapped_column(Integer)
    replied_at: Mapped[datetime | None] = mapped_column(DateTime)
    forwarded_message_id: Mapped[int | None] = mapped_column(ForeignKey("travel_agent_messages.id"))


class TravelRequestLeg(Base):
    __tablename__ = "travel_request_legs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(ForeignKey("travel_requests.id"), nullable=False, index=True)
    leg_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    travel_mode: Mapped[str | None] = mapped_column(String(16))
    from_city: Mapped[str] = mapped_column(String(128), nullable=False)
    to_city: Mapped[str] = mapped_column(String(128), nullable=False)
    travel_date: Mapped[date] = mapped_column(Date, nullable=False)
    preferred_time: Mapped[str | None] = mapped_column(String(64))
    # COMPANY: the travel agent (flight / train) or the Travel Desk (bus) books this leg once the trip
    # is approved. SELF: the employee books it and uploads its ticket (self_booked_travel_service).
    booked_by: Mapped[str] = mapped_column(String(16), nullable=False, default="COMPANY", server_default="COMPANY")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    request = relationship("TravelRequest", back_populates="legs")


class TravelRequestTicket(Base):
    __tablename__ = "travel_request_tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(ForeignKey("travel_requests.id"), nullable=False, index=True)
    travel_trip_id: Mapped[int | None] = mapped_column(ForeignKey("travel_trips.id"), nullable=True, index=True)
    leg_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    uploaded_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    pnr_or_booking_ref: Mapped[str | None] = mapped_column(String(128))
    ticket_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    ticket_travel_class: Mapped[str | None] = mapped_column(String(64))
    external_booking_source: Mapped[str | None] = mapped_column(String(128))
    notes_for_employee: Mapped[str | None] = mapped_column(Text)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TravelRequestSupportingDocument(Base):
    """Additional documents the Travel Desk can attach to a request (hotel voucher, itinerary,
    ...). Optional, and they don't change the request's status. Separate from
    TravelRequestTicket, which is strictly one ticket per itinerary leg."""

    __tablename__ = "travel_request_supporting_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(
        ForeignKey("travel_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    uploaded_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class TravelRequestApprovalStage(Base):
    """Mirrors ClaimApprovalStage exactly — one row per configured stage, advanced in order by
    workflow_service.approve_travel_request_stage/reject_travel_request_stage. Reuses
    ClaimApprovalStageStatus's values (PENDING/APPROVED/SENT_BACK/REJECTED) plus the same
    "NOT_STARTED" sentinel claims use for stages that haven't become active yet — no new status
    enum needed since the meaning is identical."""

    __tablename__ = "travel_request_approval_stages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    travel_request_id: Mapped[int] = mapped_column(
        ForeignKey("travel_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage_number: Mapped[int] = mapped_column(Integer, nullable=False)
    stage_label: Mapped[str] = mapped_column(String(128), nullable=False)
    required_role: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="NOT_STARTED")
    sla_deadline_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Same SLA bookkeeping as ClaimApprovalStage (see app.workers.sla_monitor).
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    sla_breached_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None] = mapped_column(Text)


class TravelOptionSearch(Base):
    """A saved flight/train/bus search for the travel request form, so the same route, date and
    classes aren't searched again (and paid for again) within a few hours. `results` is the list
    of options shown to the traveler."""

    __tablename__ = "travel_option_searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    from_city: Mapped[str] = mapped_column(String(128), nullable=False)
    to_city: Mapped[str] = mapped_column(String(128), nullable=False)
    travel_date: Mapped[date] = mapped_column(Date, nullable=False)
    classes: Mapped[str] = mapped_column(String(128), nullable=False)
    results: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class NearbyStations(Base):
    """The airports (mode FLIGHT) or railway stations (mode TRAIN) nearest a place that has none in
    the search's own list (flight_schedule / rail_timetable, e.g. Paradeep), found once by Gemini
    with Google Search and reused, so that place can still be searched in airline schedules or the
    train timetable. `stations` is nearest first: [{"code", "name", "city", "distance_km"}]; an
    empty list means none within reach."""

    __tablename__ = "nearby_stations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # "<mode>|<the place as typed, in lower case with single spaces>"
    cache_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    place: Mapped[str] = mapped_column(String(128), nullable=False)
    stations: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
