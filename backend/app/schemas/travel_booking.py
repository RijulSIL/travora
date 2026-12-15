from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.models.travel_booking import LocalConveyanceStatus, TravelMode, TripStatus


class FlightSearchIn(BaseModel):
    from_city: str = Field(..., min_length=2, max_length=128)
    to_city: str = Field(..., min_length=2, max_length=128)
    travel_date: date


class FlightOptionOut(BaseModel):
    provider: str
    flight_number: str
    departure_time: str
    arrival_time: str
    duration: str
    travel_class: str
    price: Decimal
    in_policy: bool
    badge: str
    selectable: bool
    cost_delta_vs_lowest: Decimal
    selection_block_reason: str | None = None


class TrainSearchIn(BaseModel):
    from_city: str = Field(..., min_length=2, max_length=128)
    to_city: str = Field(..., min_length=2, max_length=128)
    travel_date: date
    tatkal: bool = False


class TrainOptionOut(BaseModel):
    provider: str
    train_number: str
    train_name: str
    departure_time: str
    arrival_time: str
    travel_class: str
    fare: Decimal
    tatkal_allowed: bool
    selectable: bool
    selection_block_reason: str | None = None


class BusSearchIn(BaseModel):
    from_city: str = Field(..., min_length=2, max_length=128)
    to_city: str = Field(..., min_length=2, max_length=128)
    travel_date: date


class BusOptionOut(BaseModel):
    provider: str
    operator: str
    departure_time: str
    arrival_time: str
    bus_type: str
    fare: Decimal
    preferred_operator: bool


class FlightBookIn(BaseModel):
    provider: str
    flight_number: str
    from_city: str
    to_city: str
    travel_date: date
    travel_class: str


class TrainBookIn(BaseModel):
    provider: str
    train_number: str
    train_name: str
    from_city: str
    to_city: str
    travel_date: date
    travel_class: str
    pnr: str = Field(..., min_length=3, max_length=32)
    is_waitlist: bool = False


class BusBookIn(BaseModel):
    provider: str
    operator: str
    from_city: str
    to_city: str
    travel_date: date
    bus_type: str


class TripOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    employee_user_id: int
    travel_request_id: int | None = None
    # That travel request's number (SIL-TR-102-007); empty for one raised before those numbers.
    travel_request_reference: str | None = None
    booked_by_travel_desk: bool = False
    assigned_to_employee_id: str | None = None
    mode: TravelMode
    from_city: str
    to_city: str
    travel_date: date
    provider: str
    reference_id: str
    travel_class: str | None = None
    amount: Decimal
    gst_invoice_requested: bool
    eticket_url: str | None = None
    booking_metadata: dict | None = None
    status: TripStatus
    refunded_amount: Decimal | None = None
    boarding_pass_path: str | None = None
    desk_ticket_id: int | None = None
    return_date: date | None = None
    # The parent TravelRequest's own trip_type (ONE_WAY/ROUND_TRIP/MULTI_CITY) — a trip with
    # several legs (one TravelTrip row per ticket) needs this to tell a round trip (2 legs,
    # same pair of cities) apart from a genuine multi-city itinerary, which leg count alone
    # can't distinguish.
    trip_type: str | None = None
    # The parent TravelRequest's purpose / travel_type / project_code — lets the Travel Claim
    # wizard auto-fill these from a linked trip the same way it already does from_city/to_city/
    # dates. None for a trip with no originating request (e.g. Travel Desk ad-hoc booking). Not
    # to be confused with trip_type (ONE_WAY/ROUND_TRIP/MULTI_CITY) above — travel_type here is
    # PROJECT/NON_PROJECT, a different TravelRequest column entirely.
    purpose: str | None = None
    travel_type: str | None = None
    project_code: str | None = None
    # More than the archive window (Approval Matrix, default 30 days) after its trip's to date: it
    # can no longer be claimed (claim_submission_rules.claim_lateness).
    archived: bool = False
    # With claimable=true: the other claims this trip is already on (it can be on several).
    claim_references: list[str] = Field(default_factory=list)
    created_at: datetime


class CancelTripIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=255)
    refunded_amount: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))


class BoardingPassOut(BaseModel):
    trip_id: int
    boarding_pass_path: str


class LocalConveyanceClaimIn(BaseModel):
    trip_id: int | None = None
    mode: str = Field(..., min_length=2, max_length=64)
    city: str | None = Field(default=None, max_length=128)
    travel_date: date
    amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    distance_km: Decimal | None = Field(default=None, ge=Decimal("0"))
    bill_reference: str | None = Field(default=None, max_length=512)


class LocalConveyanceClaimOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    employee_user_id: int
    trip_id: int | None = None
    mode: str
    city: str | None = None
    travel_date: date
    amount: Decimal
    distance_km: Decimal | None = None
    bill_required: bool
    bill_reference: str | None = None
    manager_approval_required: bool
    claim_metadata: dict | None = None
    status: LocalConveyanceStatus
    created_at: datetime


class SearchEnvelopeOut(BaseModel):
    impact_level: str
    in_policy_note: str
