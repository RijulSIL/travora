"""Changes to an approved or booked trip, asked for by its traveller (since 14/12/2026).

The traveller can remove a leg, add one, or change one — its date, cities, mode, or who books it
(the company or themselves) — with a reason. Legs dated before today can't change, at least one leg
has to stay (cancelling a whole trip stays with the Travel Desk), and a trip has one change open at
a time. Changes have no notice check (the 15-day rule is for new trips). Air travel (15/12/2026):
for someone whose level needs air travel approved, a change that adds or changes a flight goes
through the travel exception route only when air travel isn't approved for the trip yet; when it
is, nothing is raised and those flights are marked (air_travel: ALREADY_APPROVED on their diff
entries) so approvers see them highlighted with the rest of the change.

A change follows the travel requests' approval route (Approval Matrix; the CEO's own, the CEO's
route), with its own steps (TravelChangeApprovalStage) and the same SLA, no-manager and CEO-repeat
rules as a trip's. While it waits the trip stays exactly as it is — its tickets stay valid and the
agents can keep booking it; rejected or withdrawn, nothing changes. Approved, it's made to the trip
(apply_change) and each booker gets their part: what to cancel, reschedule or book.

How each leg is read (plan_change):
- KEEP: unchanged.
- CHANGE: same mode and same booker, with its cities, date or choice of travel changed — a
  reschedule when it has a ticket, otherwise the booker just gets the new details.
- REMOVE + ADD: a different mode or a different booker — the old booker cancels it and the new one
  books it as a new leg (a new leg number). REMOVE alone: the leg goes.
- ADD: a new leg, with a new number (leg numbers are never reused).
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.references import travel_ref, trip_ref
from app.models.auth import Role, User
from app.models.claim_workflow import (
    ClaimApprovalStageStatus,
    ExceptionApproval,
    ExceptionRequest,
    ExceptionRequestStatus,
    NotificationCategory,
)
from app.models.travel_change import (
    OPEN_CHANGE_STATUSES,
    TravelChangeApprovalStage,
    TravelChangeStatus,
    TravelRequestChange,
)
from app.models.travel_request import TravelRequest, TravelRequestStatus
from app.services import workflow_service as ws
from app.services.audit_service import log_event
from app.services.notification_service import create_notification, send_turn_email_now
from app.services.working_time import sla_deadline

logger = logging.getLogger(__name__)

KEEP = "KEEP"
CHANGE = "CHANGE"
REMOVE = "REMOVE"
ADD = "ADD"

COMPANY = "COMPANY"
SELF = "SELF"
MODES = ("FLIGHT", "TRAIN", "BUS")
MODE_NAMES = {"FLIGHT": "flight", "TRAIN": "train", "BUS": "bus"}

# A trip can be changed while it's approved (with the agents / the employee) or booked.
CHANGEABLE_STATUSES = (
    TravelRequestStatus.APPROVED.value,
    TravelRequestStatus.PARTIALLY_BOOKED.value,
    TravelRequestStatus.BOOKED.value,
)
STAGE_WITHDRAWN = "WITHDRAWN"
AIR_TRAVEL_UNLOCK = "AIR_TRAVEL_UNLOCK"
# On a flight's diff entry: air travel was already approved for the trip, so no exception.
AIR_ALREADY_APPROVED = "ALREADY_APPROVED"
AIR_NEEDS_EXCEPTION = "EXCEPTION"
REASON_MIN = 5
REASON_MAX = 1000
APPROVALS_LINK = "/claims/pending?tab=travel"
TRAVELLER_LINK = "/travel-requests"


def _today() -> date:
    from app.services.travel_request_service import _today_ist

    return _today_ist()


def _now() -> datetime:
    return ws._now()


def _trip_ref_of(change: TravelRequestChange) -> str:
    """The number of the trip a change is to (SIL-TR-102-007, or TR-0011 for an older trip)."""
    return trip_ref(change.travel_request_id, getattr(change, "trip_reference", None))


def _mode(value) -> str:
    return str(getattr(value, "value", value) or "").strip().upper()


def _city(value) -> str:
    return " ".join(str(value or "").split())


def _same_city(a, b) -> bool:
    return _city(a).lower() == _city(b).lower()


def _day(value) -> date | None:
    if value is None or isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _label(leg: dict) -> str:
    from app.services.travel_request_service import leg_label

    return leg_label(leg.get("from_city"), leg.get("to_city"), _day(leg.get("travel_date")))


def _value(raw, key):
    return raw.get(key) if isinstance(raw, dict) else getattr(raw, key, None)


# ---------------------------------------------------------------- the trip as it stands


def _ticket_summary(ticket) -> dict | None:
    if ticket is None:
        return None
    return {
        "id": ticket.id,
        "pnr": ticket.pnr_or_booking_ref,
        "provider": ticket.external_booking_source,
        "amount": str(ticket.ticket_amount) if ticket.ticket_amount is not None else None,
        "travel_class": ticket.ticket_travel_class,
    }


def current_legs(req: TravelRequest) -> list[dict]:
    """The trip's legs as they are, in travel order: seq, mode, from_city, to_city, travel_date
    (ISO), booked_by, label, ticket (a summary, or None) and pick (the company's legs' choice of
    travel)."""
    from app.services.admin_edit_service import picks_by_seq
    from app.services.travel_request_service import _segments_for_request, _ticket_for_leg

    picks = picks_by_seq(req.leg_picks)
    out = []
    for seg in _segments_for_request(req):
        seq = seg["seq"]
        booked_by = seg.get("booked_by") or COMPANY
        out.append(
            {
                "seq": seq,
                "mode": _mode(seg["mode"]),
                "from_city": seg["from_city"],
                "to_city": seg["to_city"],
                "travel_date": seg["travel_date"].isoformat() if seg["travel_date"] else None,
                "booked_by": booked_by,
                "label": seg["label"],
                "ticket": _ticket_summary(_ticket_for_leg(req, seq)),
                "pick": picks.get(seq) if booked_by == COMPANY else None,
            }
        )
    return out


def why_not_changeable(req: TravelRequest, today: date, *, reopened: bool = False) -> str | None:
    """Why this trip can't be changed now (None when it can). An open change is checked apart.
    `reopened`: IT Admin reopened it after an issue was reported (trip_issue_service) — then it
    can be changed even when it's over."""
    if req.status not in CHANGEABLE_STATUSES:
        return "Only an approved or booked trip can be changed."
    if reopened:
        return None
    dates = [_day(leg["travel_date"]) for leg in current_legs(req)]
    dates = [d for d in dates if d]
    if dates and max(dates) < today:
        return "This trip is over, so it can't be changed. Report an issue instead."
    return None


async def open_change_for(trip_id: int, db: AsyncSession) -> TravelRequestChange | None:
    return (
        await db.execute(
            select(TravelRequestChange)
            .where(
                TravelRequestChange.travel_request_id == trip_id,
                TravelRequestChange.status.in_(OPEN_CHANGE_STATUSES),
            )
            .order_by(TravelRequestChange.id.desc())
        )
    ).scalars().first()


async def open_changes_for(trip_ids, db: AsyncSession) -> dict[int, TravelRequestChange]:
    """The open change on each of these trips (if any)."""
    ids = list({int(i) for i in trip_ids or []})
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(TravelRequestChange).where(
                TravelRequestChange.travel_request_id.in_(ids),
                TravelRequestChange.status.in_(OPEN_CHANGE_STATUSES),
            )
        )
    ).scalars().all()
    return {row.travel_request_id: row for row in rows}


async def change_counts_for(trip_ids, db: AsyncSession) -> dict[int, int]:
    ids = list({int(i) for i in trip_ids or []})
    if not ids:
        return {}
    rows = await db.execute(
        select(TravelRequestChange.travel_request_id, func.count(TravelRequestChange.id))
        .where(TravelRequestChange.travel_request_id.in_(ids))
        .group_by(TravelRequestChange.travel_request_id)
    )
    return {int(trip_id): int(n) for trip_id, n in rows.all()}


def open_change_brief(change: TravelRequestChange | None) -> dict | None:
    """What a trip's own views show of its open change."""
    if change is None:
        return None
    return {
        "id": change.id,
        "reference": change.reference,
        "change_number": change.change_number,
        "status": change.status,
        "created_at": change.created_at,
    }


# ---------------------------------------------------------------- working out a change


def _next_seq(req: TravelRequest, legs: list[dict]) -> int:
    ticketed = [t.leg_sequence for t in (req.tickets or [])]
    return max(
        [int(getattr(req, "next_leg_seq", None) or 1), *(leg["seq"] + 1 for leg in legs), *(n + 1 for n in ticketed)]
    )


def _clean_booker(value) -> str:
    who = _mode(value)
    if who not in (COMPANY, SELF):
        raise HTTPException(status_code=422, detail="Choose who books each leg: the company or you")
    return who


def plan_change(req: TravelRequest, legs_in: list, today: date, *, past_ok: bool = False) -> dict:
    """Checks the trip as the traveller wants it and works out what that does to each leg.
    `legs_in`: the legs in travel order, each {seq (one of the trip's legs, or None for a new
    one), mode, from_city, to_city, travel_date, booked_by, pick}. Returns {legs, diff,
    days_before_travel, next_leg_seq, flights (the new or changed flights' numbers)}; changes
    nothing.

    Picks: a leg the company books that's new or changed needs a choice of travel, as on a new
    request; a kept leg keeps its own.

    `past_ok`: the trip was reopened after an issue (trip_issue_service), so legs already travelled
    can change and dates can be in the past."""
    from app.services.admin_edit_service import _pick_key, validate_one_pick

    # Legs dated before this can't change (none, on a reopened trip).
    cutoff = date.min if past_ok else today

    before = current_legs(req)
    by_seq = {leg["seq"]: leg for leg in before}
    if not legs_in:
        raise HTTPException(status_code=422, detail="Keep at least one leg — the Travel Desk cancels whole trips")
    if len(legs_in) > 12:
        raise HTTPException(status_code=422, detail="A trip can have up to 12 legs")

    proposed: list[dict] = []
    seen: set[int] = set()
    for position, raw in enumerate(legs_in, start=1):
        mode = _mode(_value(raw, "mode") or _value(raw, "travel_mode"))
        if mode not in MODES:
            raise HTTPException(status_code=422, detail=f"Choose flight, train or bus for leg {position}")
        from_city, to_city = _city(_value(raw, "from_city")), _city(_value(raw, "to_city"))
        if not from_city or not to_city:
            raise HTTPException(status_code=422, detail=f"Enter where leg {position} goes from and to")
        if _same_city(from_city, to_city):
            raise HTTPException(status_code=422, detail=f"Leg {position} starts and ends in the same city")
        day = _day(_value(raw, "travel_date"))
        if day is None:
            raise HTTPException(status_code=422, detail=f"Choose a date for leg {position}")
        seq = _value(raw, "seq")
        if seq is not None:
            try:
                seq = int(seq)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=f"Leg {position} isn't one of this trip's legs") from exc
            if seq not in by_seq or seq in seen:
                raise HTTPException(status_code=422, detail=f"Leg {position} isn't one of this trip's legs")
            seen.add(seq)
        pick = _value(raw, "pick")
        if hasattr(pick, "model_dump"):
            pick = pick.model_dump()
        proposed.append(
            {
                "position": position,
                "seq": seq,
                "mode": mode,
                "from_city": from_city,
                "to_city": to_city,
                "day": day,
                "booked_by": _clean_booker(_value(raw, "booked_by")),
                "pick": dict(pick) if isinstance(pick, dict) else None,
            }
        )
    for i in range(1, len(proposed)):
        if proposed[i]["day"] < proposed[i - 1]["day"]:
            raise HTTPException(
                status_code=422, detail=f"Leg {i + 1} is before leg {i} — put the legs in date order"
            )

    next_seq = _next_seq(req, before)
    count = len(proposed)
    legs_out: list[dict] = []
    diff: list[dict] = []
    kept_seqs: set[int] = set()
    replaced: dict[int, int] = {}  # old seq -> the new leg that takes its place
    for p in proposed:
        old = by_seq.get(p["seq"]) if p["seq"] is not None else None
        new_leg = {
            "mode": p["mode"],
            "from_city": p["from_city"],
            "to_city": p["to_city"],
            "travel_date": p["day"].isoformat(),
            "booked_by": p["booked_by"],
        }
        kind = ADD
        if old is not None:
            if old["mode"] != p["mode"] or old["booked_by"] != p["booked_by"]:
                kind = ADD  # a new leg in place of the old one, which is removed
            elif (
                _same_city(old["from_city"], p["from_city"])
                and _same_city(old["to_city"], p["to_city"])
                and old["travel_date"] == new_leg["travel_date"]
                and not (
                    # Only the time or flight changes (same day and route): still a change — or a
                    # choice given for a leg that had none (older requests).
                    p["booked_by"] == COMPANY
                    and p["pick"] is not None
                    and (old.get("pick") is None or _pick_key(p["pick"]) != _pick_key(old["pick"]))
                )
            ):
                kind = KEEP
            else:
                kind = CHANGE
        old_day = _day(old["travel_date"]) if old else None
        if old is not None and old_day is not None and old_day < cutoff and kind != KEEP:
            raise HTTPException(
                status_code=422, detail=f"{old['label']} has already gone, so it can't change"
            )
        if kind != KEEP and p["day"] < cutoff:
            raise HTTPException(status_code=422, detail=f"The date of leg {p['position']} is in the past")

        if kind in (KEEP, CHANGE):
            seq = old["seq"]
            kept_seqs.add(seq)
        else:
            seq = next_seq
            next_seq += 1
            if old is not None:
                replaced[old["seq"]] = seq

        pick = None
        if p["booked_by"] == COMPANY:
            if kind == KEEP:
                pick = old.get("pick")
            else:
                if p["pick"] is None:
                    leg_name = "the trip" if count == 1 else f"leg {p['position']}"
                    raise HTTPException(status_code=422, detail=f"Choose a flight, train or bus for {leg_name}")
                pick = validate_one_pick(
                    p["pick"], seq=seq, mode=p["mode"], count=count, day=p["day"], position=p["position"]
                )
        leg_out = {"seq": seq, **new_leg, "pick": pick}
        legs_out.append(leg_out)
        entry = {"kind": kind, "seq": seq, "new": {**leg_out, "label": _label(leg_out)}}
        if old is not None and kind in (KEEP, CHANGE):
            entry["old"] = old
            entry["ticketed"] = bool(old.get("ticket"))
        if kind == ADD and old is not None:
            entry["replaces"] = old["seq"]
        diff.append(entry)

    for old in before:
        if old["seq"] in kept_seqs:
            continue
        old_day = _day(old["travel_date"])
        if old_day is not None and old_day < cutoff:
            raise HTTPException(status_code=422, detail=f"{old['label']} has already gone, so it can't be removed")
        entry = {"kind": REMOVE, "seq": old["seq"], "old": old, "ticketed": bool(old.get("ticket"))}
        if old["seq"] in replaced:
            entry["replaced_by"] = replaced[old["seq"]]
        diff.append(entry)

    if all(e["kind"] == KEEP for e in diff):
        raise HTTPException(status_code=422, detail="Nothing has changed — change, remove or add a leg first")

    def when(e: dict) -> tuple:
        leg = e.get("new") if e["kind"] != REMOVE else e["old"]
        return (str(leg.get("travel_date") or ""), 0 if e["kind"] == REMOVE else 1, e["seq"])

    diff.sort(key=when)
    touched = []
    for e in diff:
        if e["kind"] == KEEP:
            continue
        for leg in (e.get("old"), e.get("new")):
            if leg and _day(leg.get("travel_date")):
                touched.append(_day(leg["travel_date"]))
    return {
        "legs": legs_out,
        "diff": diff,
        "days_before_travel": (min(touched) - today).days if touched else None,
        "next_leg_seq": next_seq,
        # Every flight the change adds or changes (moved, a new choice, booked by someone else).
        "flights": [e["seq"] for e in diff if e["kind"] in (ADD, CHANGE) and e["new"]["mode"] == "FLIGHT"],
    }


def diff_lines(diff: list[dict]) -> list[str]:
    """The change in a few lines, for notifications and emails: 'Removed Agra → Delhi ·
    23/01/2027', 'Delhi → Agra · 20/01/2027 → 22/01/2027', ..."""
    by_new = {e["seq"]: e for e in diff if e["kind"] == ADD}
    lines = []
    for e in diff:
        kind = e["kind"]
        if kind == KEEP or (kind == REMOVE and e.get("replaced_by")):
            continue
        if kind == REMOVE:
            lines.append(f"Removed {_label(e['old'])}")
        elif kind == CHANGE:
            old, new = e["old"], e["new"]
            if _label(old) == _label(new):
                lines.append(f"{_label(new)}: a different choice of travel")
            else:
                lines.append(f"{_label(old)} → {_label(new)}")
        elif e.get("replaces") is not None:
            old = next((x["old"] for x in diff if x["kind"] == REMOVE and x["seq"] == e["replaces"]), None)
            new = by_new[e["seq"]]["new"]
            how = []
            if old and old["mode"] != new["mode"]:
                was = MODE_NAMES.get(old["mode"], old["mode"].lower())
                how.append(f"by {MODE_NAMES[new['mode']]} instead of {was}")
            if old and old["booked_by"] != new["booked_by"]:
                how.append("booked by the employee now" if new["booked_by"] == SELF else "booked by the company now")
            head = _label(old) if old else "A leg"
            tail = _label(new)
            if head == tail:
                lines.append(f"{head}: {', '.join(how)}" if how else head)
            else:
                lines.append(f"{head} → {tail}" + (f" ({', '.join(how)})" if how else ""))
        else:
            lines.append(f"Added {_label(e['new'])} ({MODE_NAMES.get(e['new']['mode'], '')})")
        if e.get("air_travel") == AIR_ALREADY_APPROVED:
            lines[-1] += " · air travel already approved for this trip"
    return lines


# ---------------------------------------------------------------- loading


async def load_trip(trip_id: int, db: AsyncSession, *, lock: bool = False) -> TravelRequest | None:
    from sqlalchemy.orm import selectinload

    stmt = (
        select(TravelRequest)
        .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
        .where(TravelRequest.id == trip_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def load_change(change_id: int, db: AsyncSession, *, lock: bool = False) -> TravelRequestChange:
    stmt = select(TravelRequestChange).where(TravelRequestChange.id == change_id).execution_options(
        populate_existing=True
    )
    if lock:
        stmt = stmt.with_for_update()
    change = (await db.execute(stmt)).scalar_one_or_none()
    if change is None:
        raise HTTPException(status_code=404, detail="Change not found")
    return change


async def change_stages(change_id: int, db: AsyncSession) -> list[TravelChangeApprovalStage]:
    return list(
        (
            await db.execute(
                select(TravelChangeApprovalStage)
                .where(TravelChangeApprovalStage.change_id == change_id)
                .order_by(TravelChangeApprovalStage.stage_number)
            )
        ).scalars().all()
    )


async def _traveller_name(user_id: int, db: AsyncSession) -> str:
    name, _role = await ws._user_identity(user_id, db)
    return name or "The traveller"


# ---------------------------------------------------------------- the change form, asking, withdrawing


async def change_form(trip_id: int, user_id: int, db: AsyncSession) -> dict:
    """What the traveller's change form starts from: the trip's legs as they are (legs dated
    before today locked), whether it can be changed now, and its open change if there is one."""
    from app.services.trip_issue_service import issue_brief, reopened_issue_for

    req = await load_trip(trip_id, db)
    if req is None or req.employee_user_id != user_id:
        raise HTTPException(status_code=404, detail="Travel request not found")
    today = _today()
    # Reopened by IT Admin after an issue: nothing is locked, even legs already travelled.
    reopened = await reopened_issue_for(req.id, db)
    legs = current_legs(req)
    for leg in legs:
        day = _day(leg["travel_date"])
        leg["locked"] = bool(day and day < today) and reopened is None
    open_change = await open_change_for(req.id, db)
    air_needs_approval = await air_travel_needs_approval(req.employee_user_id, db)
    why_not = why_not_changeable(req, today, reopened=reopened is not None)
    if why_not is None and open_change is not None:
        why_not = f"{open_change.reference} is waiting for approval — withdraw it to ask for another change."
    return {
        "id": req.id,
        "reference": travel_ref(req),
        "status": req.status,
        "trip_type": req.trip_type,
        "purpose": req.purpose,
        "can_change": why_not is None,
        "why_not": why_not,
        "open_change": open_change_brief(open_change),
        "legs": legs,
        "today": today.isoformat(),
        # IT Admin reopened it after an issue: past dates are allowed (the form's date pickers).
        "reopened_issue": issue_brief(reopened),
        # For the form's note on flights: whether their level needs air travel approved, and
        # whether it already is for this trip (then new or changed flights need no exception).
        "air_travel": {
            "needs_approval": air_needs_approval,
            "approved_for_trip": air_needs_approval and await trip_air_travel_approved(req, db),
        },
    }


def _clean_reason(reason: str | None) -> str:
    text = " ".join((reason or "").split())
    if len(text) < REASON_MIN:
        raise HTTPException(status_code=422, detail="Say why the trip needs to change")
    if len(text) > REASON_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the reason under {REASON_MAX} characters")
    return text


async def air_travel_needs_approval(user_id: int, db: AsyncSession) -> bool:
    """Whether this person's flights need air travel approved at all: their level calls for it and
    that check is on. Never the CEO, who has no limits."""
    if await ws.is_ceo_user(user_id, db):
        return False
    from app.services.travel_booking_service import LEVELS_REQUIRING_AIR_UNLOCK, _get_user_impact_level_code

    cfg = await ws.get_workflow_config(db)
    if not ws.is_exception_enabled(cfg, AIR_TRAVEL_UNLOCK):
        return False
    return await _get_user_impact_level_code(user_id, db) in LEVELS_REQUIRING_AIR_UNLOCK


async def trip_air_travel_approved(req: TravelRequest, db: AsyncSession) -> bool:
    """Air travel is already approved for this trip: it has a flight (it was approved with one), or
    an air-travel exception on it — the trip's own or an earlier change's — was approved."""
    if any(leg["mode"] == "FLIGHT" for leg in current_legs(req)):
        return True
    rows = (
        await db.execute(
            select(ExceptionRequest.exception_type, ExceptionRequest.exception_types).where(
                ExceptionRequest.travel_request_id == req.id,
                ExceptionRequest.status == ExceptionRequestStatus.APPROVED.value,
            )
        )
    ).all()
    return any(AIR_TRAVEL_UNLOCK in (types or [kind]) for kind, types in rows)


async def air_travel_on_change(req: TravelRequest, flights: list[int], db: AsyncSession) -> str | None:
    """What a change's new or changed flights need: None (nothing — no flights, or their level
    doesn't need air travel approved), AIR_NEEDS_EXCEPTION (the air-travel exception first), or
    AIR_ALREADY_APPROVED (approved for this trip already: no exception, the flights highlighted)."""
    if not flights or not await air_travel_needs_approval(req.employee_user_id, db):
        return None
    return AIR_ALREADY_APPROVED if await trip_air_travel_approved(req, db) else AIR_NEEDS_EXCEPTION


async def submit_change(trip_id: int, user_id: int, reason: str | None, legs, db: AsyncSession) -> TravelRequestChange:
    """The traveller asks for a change: checked (plan_change), saved and sent on its route — the
    travel requests' approval route, or the travel exception route when it adds a flight their
    level needs approved. The trip itself doesn't change until it's approved."""
    reason = _clean_reason(reason)
    from app.services import trip_issue_service

    req = await load_trip(trip_id, db, lock=True)
    if req is None or req.employee_user_id != user_id:
        raise HTTPException(status_code=404, detail="Travel request not found")
    today = _today()
    reopened = await trip_issue_service.reopened_issue_for(req.id, db) is not None
    why_not = why_not_changeable(req, today, reopened=reopened)
    if why_not:
        raise HTTPException(status_code=409, detail=why_not)
    if (open_change := await open_change_for(req.id, db)) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{open_change.reference} is still waiting for approval — withdraw it first to ask for "
            "another change",
        )
    plan = plan_change(req, list(legs or []), today, past_ok=reopened)
    number = int(
        (
            await db.execute(
                select(func.max(TravelRequestChange.change_number)).where(
                    TravelRequestChange.travel_request_id == req.id
                )
            )
        ).scalar()
        or 0
    ) + 1
    air = await air_travel_on_change(req, plan["flights"], db)
    needs_exception = air == AIR_NEEDS_EXCEPTION
    if air == AIR_ALREADY_APPROVED:
        for e in plan["diff"]:
            if e["kind"] in (ADD, CHANGE) and e["seq"] in plan["flights"]:
                e["air_travel"] = AIR_ALREADY_APPROVED
    change = TravelRequestChange(
        travel_request_id=req.id,
        trip_reference=getattr(req, "reference", None),  # read-only: so "SIL-TR-102-007 · Change 1" shows right away
        change_number=number,
        employee_user_id=req.employee_user_id,
        requested_by_user_id=user_id,
        status=(TravelChangeStatus.PENDING_EXCEPTION if needs_exception else TravelChangeStatus.PENDING).value,
        reason=reason,
        legs=plan["legs"],
        diff=plan["diff"],
        days_before_travel=plan["days_before_travel"],
    )
    db.add(change)
    await db.flush()
    if reopened:  # the one change the reopened trip allowed
        await trip_issue_service.change_sent(req.id, change.id, db)
    await log_event(
        entity_type="travel_request",
        entity_id=str(req.id),
        action="change_requested",
        actor_id=user_id,
        old={"status": req.status},
        new={
            "change_id": change.id,
            "change_number": change.change_number,
            "status": change.status,
            "reason": reason,
            "changes": diff_lines(plan["diff"]),
        },
        db=db,
    )
    if needs_exception:
        await ws.set_approval_route(change, db)
        # Commits (and notifies the exception route's first approver and the traveller).
        await ws.create_travel_exception_request(
            req.id, user_id, [AIR_TRAVEL_UNLOCK], reason, db, change=change
        )
    else:
        await init_change_approval_chain(change, req, db)
        await db.commit()
    return await load_change(change.id, db)


async def _close_change(
    change: TravelRequestChange, req: TravelRequest | None, status: str, note: str, db: AsyncSession
) -> list[int]:
    """Close an open change without a decision (WITHDRAWN / CANCELLED): its open steps, and its
    exception if it's on the exception route. Returns whoever's turn it was. Doesn't commit."""
    now = _now()
    waiting_on: list[int] = []
    for stage in await change_stages(change.id, db):
        if stage.status == ClaimApprovalStageStatus.PENDING.value:
            waiting_on += await ws._user_ids_for_exception_role_for_travel(change, stage.required_role or "", db)
        if stage.status in (ClaimApprovalStageStatus.PENDING.value, ws.STAGE_STATUS_NOT_STARTED):
            stage.status = STAGE_WITHDRAWN
            stage.sla_deadline_at = None
    exceptions = (
        await db.execute(
            select(ExceptionRequest).where(
                ExceptionRequest.travel_change_id == change.id,
                ExceptionRequest.status == ExceptionRequestStatus.PENDING.value,
            )
        )
    ).scalars().all()
    for exc in exceptions:
        exc.status = ExceptionRequestStatus.CANCELLED.value
        exc.decided_at = now
        exc.decision_comment = note
        steps = (
            await db.execute(select(ExceptionApproval).where(ExceptionApproval.exception_request_id == exc.id))
        ).scalars().all()
        for step in steps:
            if step.status == ExceptionRequestStatus.PENDING.value:
                waiting_on += await ws._user_ids_for_exception_role_for_travel(change, step.required_role, db)
            if step.status in (ExceptionRequestStatus.PENDING.value, "AWAITING"):
                step.status = ExceptionRequestStatus.CANCELLED.value
    change.status = status
    change.current_approval_stage = None
    change.decided_at = now
    if status == TravelChangeStatus.CANCELLED.value:
        change.rejection_reason = note  # why, on the trip's history ("The travel desk cancelled the trip.")
    return list(dict.fromkeys(waiting_on))


async def withdraw_change(change_id: int, user_id: int, db: AsyncSession) -> TravelRequestChange:
    """The traveller takes back a change still waiting for approval; the trip stays as it is."""
    change = await load_change(change_id, db, lock=True)
    if change.employee_user_id != user_id:
        raise HTTPException(status_code=404, detail="Change not found")
    if change.status not in OPEN_CHANGE_STATUSES:
        raise HTTPException(status_code=409, detail="This change has already been decided")
    req = await load_trip(change.travel_request_id, db)
    waiting_on = await _close_change(change, req, TravelChangeStatus.WITHDRAWN.value, "Withdrawn by the traveller.", db)
    # Sent on a trip reopened after an issue: nothing happened, so it's open for a change again.
    from app.services.trip_issue_service import change_withdrawn

    await change_withdrawn(change.id, db)
    await log_event(
        entity_type="travel_request",
        entity_id=str(change.travel_request_id),
        action="change_withdrawn",
        actor_id=user_id,
        old={"change_id": change.id, "status": "PENDING"},
        new={"change_id": change.id, "change_number": change.change_number, "status": change.status},
        db=db,
    )
    name = await _traveller_name(change.employee_user_id, db)
    for uid in waiting_on:
        if uid == user_id:
            continue
        await create_notification(
            user_id=uid,
            title=f"Change withdrawn: {change.reference}",
            body=f"{name} withdrew this change to their trip, so it no longer needs your decision.",
            link=APPROVALS_LINK,
            category=NotificationCategory.CLAIM_UPDATE.value,
            db=db,
            send_email=False,
        )
    await db.commit()
    return await load_change(change.id, db)


async def cancel_open_changes(req: TravelRequest, note: str, db: AsyncSession) -> list[TravelRequestChange]:
    """The trip was cancelled (by the Travel Desk): any change still waiting on it is closed as
    CANCELLED and whoever's turn it was is told in the app. Doesn't commit."""
    closed = []
    rows = (
        await db.execute(
            select(TravelRequestChange).where(
                TravelRequestChange.travel_request_id == req.id,
                TravelRequestChange.status.in_(OPEN_CHANGE_STATUSES),
            )
        )
    ).scalars().all()
    for change in rows:
        waiting_on = await _close_change(change, req, TravelChangeStatus.CANCELLED.value, note, db)
        for uid in waiting_on:
            await create_notification(
                user_id=uid,
                title=f"Change cancelled: {change.reference}",
                body=f"The trip was cancelled, so this change no longer needs your decision. {note}".strip(),
                link=APPROVALS_LINK,
                category=NotificationCategory.CLAIM_UPDATE.value,
                db=db,
                send_email=False,
            )
        closed.append(change)
    return closed


# ---------------------------------------------------------------- the approval route


async def _notify_stage_approver(
    change: TravelRequestChange, stage_def: dict, db: AsyncSession, note: str | None = None
) -> None:
    recipients = await ws._user_ids_for_exception_role_for_travel(change, str(stage_def.get("route_role") or ""), db)
    if not recipients:
        return
    name = await _traveller_name(change.employee_user_id, db)
    lines = diff_lines(change.diff or [])
    what = "; ".join(lines[:4]) + ("…" if len(lines) > 4 else "")
    body = f"{name} asked to change their trip: {what}. Reason: {change.reason}"
    if note:
        body += f" {note}"
    for uid in recipients:
        notice = {
            "user_id": uid,
            "title": f"Approval required: {change.reference}",
            "body": body,
            "link": APPROVALS_LINK,
            "category": NotificationCategory.APPROVAL_REQUIRED.value,
        }
        await create_notification(**notice, db=db, send_email=send_turn_email_now(**notice))


async def init_change_approval_chain(change: TravelRequestChange, req: TravelRequest, db: AsyncSession) -> None:
    """The change's steps (the trip's route — see workflow_service.starting_travel_stage_defs),
    the first opened with its SLA clock and its approver(s) notified. Doesn't commit."""
    stage_defs = await ws.starting_travel_stage_defs(change, db)
    now = _now()
    first = min(int(s["number"]) for s in stage_defs)
    change.current_approval_stage = first
    deadline = await sla_deadline(db, ws._stage_hours(stage_defs, first), now)
    active = None
    for stage in stage_defs:
        n = int(stage["number"])
        db.add(
            TravelChangeApprovalStage(
                change_id=change.id,
                stage_number=n,
                stage_label=str(stage["label"]),
                required_role=stage["route_role"],
                status=ClaimApprovalStageStatus.PENDING.value if n == first else ws.STAGE_STATUS_NOT_STARTED,
                sla_deadline_at=(
                    None
                    if n != first or await ws.manager_step_has_no_sla(stage["route_role"], change.employee_user_id, db)
                    else deadline
                ),
                last_notified_at=now if n == first else None,
            )
        )
        if n == first:
            active = stage
    await db.flush()
    if active:
        await _notify_stage_approver(change, active, db)


async def change_stage_defs(change: TravelRequestChange, db: AsyncSession) -> list[dict]:
    return await ws.travel_stage_defs(change, await ws.get_workflow_config(db), db)


async def activate_stage(
    change: TravelRequestChange,
    stages: list,
    stage_defs: list[dict],
    stage_number: int,
    now: datetime,
    db: AsyncSession,
    note: str | None = None,
) -> None:
    """Open `stage_number` (its SLA clock started, its approver(s) notified) — or, when the CEO
    already approved an earlier step of this change, pass over the CEO's: the next step opens, or
    after the last the change is approved. Doesn't commit."""
    change.current_approval_stage = stage_number
    ceo_ids = await ws.ceo_user_ids(db)
    earlier = ws.ceo_approved_earlier_stage(stages, stage_number, ceo_ids)
    if earlier:
        skip_note = ws.ceo_skip_note(earlier)
        for row in [s for s in stages if s.stage_number == stage_number]:
            row.status = ws.STAGE_STATUS_SKIPPED_ALREADY_APPROVED
            row.decided_at = now
            row.comment = skip_note
            row.sla_deadline_at = None
        next_number = min((s.stage_number for s in stages if s.stage_number > stage_number), default=None)
        await log_event(
            entity_type="travel_request",
            entity_id=str(change.travel_request_id),
            action="change_stage_skipped_ceo_already_approved",
            actor_id=None,
            old={"change_id": change.id, "current_approval_stage": stage_number},
            new={"change_id": change.id, "current_approval_stage": next_number, "comment": skip_note},
            db=db,
        )
        if next_number is not None:
            await activate_stage(change, stages, stage_defs, next_number, now, db, note)
            return
        ceo_id = next(
            s.decided_by_user_id
            for s in sorted(stages, key=lambda s: s.stage_number)
            if s.stage_number < stage_number and s.decided_by_user_id in ceo_ids
        )
        await _approved(change, ceo_id, db)
        return
    deadline = await sla_deadline(db, ws._stage_hours(stage_defs, stage_number), now)
    row_defs = [d for d in stage_defs if int(d["number"]) == stage_number]
    for row in [s for s in stages if s.stage_number == stage_number]:
        row.status = ClaimApprovalStageStatus.PENDING.value
        no_sla = await ws.manager_step_has_no_sla(row.required_role, change.employee_user_id, db)
        row.sla_deadline_at = None if no_sla else deadline
        row.last_notified_at = now
        row.sla_breached_at = None
        row_def = next((d for d in row_defs if d["route_role"] == row.required_role), None)
        await _notify_stage_approver(change, row_def or {"route_role": row.required_role}, db, note)


def _active_stage(change: TravelRequestChange, stages: list):
    if change.current_approval_stage is None:
        return None
    row = next((s for s in stages if s.stage_number == change.current_approval_stage), None)
    if row is None or row.status != ClaimApprovalStageStatus.PENDING.value:
        return None
    return row


async def _decision_context(change_id: int, user_id: int, db: AsyncSession, *, override_reason: str | None, verb: str):
    change = await load_change(change_id, db, lock=True)
    if change.status != TravelChangeStatus.PENDING.value:
        raise HTTPException(status_code=409, detail="This change isn't waiting for approval any more")
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    stages = await change_stages(change.id, db)
    pending = _active_stage(change, stages)
    if pending is None:
        raise HTTPException(status_code=409, detail="No pending approval stage")
    if ws.is_own_item(user, change.employee_user_id):
        raise HTTPException(status_code=403, detail=f"You can't {verb} a change to your own trip")
    if not override_reason:
        subject = await db.get(User, change.employee_user_id)
        if not await ws._user_matches_required_role(
            user, pending.required_role, subject.employee_id if subject else None, db
        ):
            raise HTTPException(status_code=403, detail=f"Not allowed to {verb} this stage")
    return change, user, stages, pending


async def approve_change_stage(
    change_id: int, user_id: int, comment: str | None, db: AsyncSession, *, override_reason: str | None = None
) -> TravelRequestChange:
    change, user, stages, pending = await _decision_context(
        change_id, user_id, db, override_reason=override_reason, verb="approve"
    )
    if override_reason:
        comment = ws.override_note(user, override_reason)
    now = _now()
    previous = change.current_approval_stage
    pending.status = ClaimApprovalStageStatus.APPROVED.value
    pending.decided_at = now
    pending.decided_by_user_id = user_id
    if comment:
        pending.comment = comment
    next_number = min((s.stage_number for s in stages if s.stage_number > pending.stage_number), default=None)
    if next_number is None:
        await _approved(change, user_id, db)
    else:
        await activate_stage(change, stages, await change_stage_defs(change, db), next_number, now, db)
    await log_event(
        entity_type="travel_request",
        entity_id=str(change.travel_request_id),
        action="change_approve_stage",
        actor_id=user_id,
        old={"change_id": change.id, "current_approval_stage": previous},
        new={
            "change_id": change.id,
            "change_number": change.change_number,
            "status": change.status,
            "current_approval_stage": change.current_approval_stage,
            "approved_stage_number": pending.stage_number,
            "comment": comment,
            "override_reason": override_reason,
        },
        db=db,
    )
    await db.commit()
    return await load_change(change.id, db)


async def reject_change_stage(
    change_id: int, user_id: int, reason: str | None, db: AsyncSession, *, override_reason: str | None = None
) -> TravelRequestChange:
    reason = (reason or "").strip()
    if not reason and not override_reason:
        raise HTTPException(status_code=422, detail="Say why the change is rejected")
    change, user, _stages, pending = await _decision_context(
        change_id, user_id, db, override_reason=override_reason, verb="reject"
    )
    if override_reason:
        reason = ws.override_note(user, override_reason)
    now = _now()
    previous = change.current_approval_stage
    pending.status = ClaimApprovalStageStatus.REJECTED.value
    pending.decided_at = now
    pending.decided_by_user_id = user_id
    pending.comment = reason
    await _rejected(change, user_id, reason, db)
    await log_event(
        entity_type="travel_request",
        entity_id=str(change.travel_request_id),
        action="change_rejected",
        actor_id=user_id,
        old={"change_id": change.id, "current_approval_stage": previous},
        new={
            "change_id": change.id,
            "change_number": change.change_number,
            "status": change.status,
            "reason": reason,
            "override_reason": override_reason,
        },
        db=db,
    )
    await db.commit()
    return await load_change(change.id, db)


async def _rejected(change: TravelRequestChange, approver_id: int | None, reason: str | None, db: AsyncSession) -> None:
    change.status = TravelChangeStatus.REJECTED.value
    change.current_approval_stage = None
    change.decided_at = _now()
    change.decided_by_user_id = approver_id
    change.rejection_reason = reason
    await create_notification(
        user_id=change.employee_user_id,
        title=f"Change not approved: {change.reference}",
        body=f"Your change to {_trip_ref_of(change)} wasn't approved"
        + (f". Reason: {reason}" if reason else "")
        + ". Your trip stays as it was.",
        link=TRAVELLER_LINK,
        category=NotificationCategory.CLAIM_UPDATE.value,
        db=db,
    )


async def _approved(change: TravelRequestChange, approver_id: int | None, db: AsyncSession) -> None:
    """The change's last approval: it's approved, and made to the trip (apply_change). Doesn't
    commit."""
    change.status = TravelChangeStatus.APPROVED.value
    change.current_approval_stage = None
    change.decided_at = _now()
    change.decided_by_user_id = approver_id
    req = await load_trip(change.travel_request_id, db, lock=True)
    lines = diff_lines(change.diff or [])
    await create_notification(
        user_id=change.employee_user_id,
        title=f"Change approved: {change.reference}",
        body=f"Your change to {_trip_ref_of(change)} is approved: {'; '.join(lines)}.",
        link=TRAVELLER_LINK,
        category=NotificationCategory.CLAIM_UPDATE.value,
        db=db,
    )
    if req is not None:
        await apply_change(change, req, approver_id, db)


async def apply_change(change: TravelRequestChange, req: TravelRequest, actor_id: int | None, db: AsyncSession) -> None:
    """Makes an approved change to the trip, and hands each booker their part. Doesn't commit."""
    from app.services.travel_change_apply import apply_approved_change

    await apply_approved_change(change, req, actor_id, db)


async def change_exception_decided(
    row: ExceptionRequest, approved: bool, approver_id: int | None, comment: str | None, db: AsyncSession
) -> None:
    """The travel exception a change raised was decided (workflow_service.decide_exception_request):
    its route is the change's whole approval, so the change is approved — and made — or rejected.
    The trip itself is never touched by the exception. Doesn't commit."""
    change = await load_change(row.travel_change_id, db, lock=True)
    if change.status != TravelChangeStatus.PENDING_EXCEPTION.value:
        return
    if approved:
        await _approved(change, approver_id, db)
        action = "change_approved_via_exception"
    else:
        # The traveller is told by the exception's own notification (it says the trip stays as it was).
        change.status = TravelChangeStatus.REJECTED.value
        change.current_approval_stage = None
        change.decided_at = _now()
        change.decided_by_user_id = approver_id
        change.rejection_reason = comment
        action = "change_rejected_via_exception"
    await log_event(
        entity_type="travel_request",
        entity_id=str(change.travel_request_id),
        action=action,
        actor_id=approver_id,
        old={"change_id": change.id, "status": TravelChangeStatus.PENDING_EXCEPTION.value},
        new={"change_id": change.id, "status": change.status, "exception_request_id": row.id, "comment": comment},
        db=db,
    )


# ---------------------------------------------------------------- what the screens show


async def _stage_dicts(change: TravelRequestChange, stages: list, db: AsyncSession) -> list[dict]:
    subject = await db.get(User, change.employee_user_id)
    employee_id = subject.employee_id if subject else None
    out = []
    for s in stages:
        name, _ = await ws._user_identity(s.decided_by_user_id, db)
        waiting = []
        if change.status == TravelChangeStatus.PENDING.value and s.status in (
            ClaimApprovalStageStatus.PENDING.value,
            ws.STAGE_STATUS_NOT_STARTED,
        ) and s.required_role:
            waiting = await ws._pending_approver_names(s.required_role, employee_id, db)
        out.append(
            {
                "stage_number": s.stage_number,
                "label": s.stage_label,
                "required_role": s.required_role,
                "status": s.status,
                "sla_deadline_at": s.sla_deadline_at,
                "decided_at": s.decided_at,
                "decided_by_name": name,
                "pending_approver_names": waiting,
                "comment": s.comment,
            }
        )
    return out


async def _exception_dict(change: TravelRequestChange, db: AsyncSession) -> dict | None:
    exc = (
        await db.execute(
            select(ExceptionRequest)
            .where(ExceptionRequest.travel_change_id == change.id)
            .order_by(ExceptionRequest.id.desc())
        )
    ).scalars().first()
    if exc is None:
        return None
    steps = (
        await db.execute(
            select(ExceptionApproval)
            .where(ExceptionApproval.exception_request_id == exc.id)
            .order_by(ExceptionApproval.id)
        )
    ).scalars().all()
    subject = await db.get(User, change.employee_user_id)
    employee_id = subject.employee_id if subject else None
    out_steps = []
    for a in steps:
        name, _ = await ws._user_identity(a.acted_by_user_id, db)
        waiting = []
        open_step = a.status in (ExceptionRequestStatus.PENDING.value, "AWAITING")
        if open_step and exc.status == ExceptionRequestStatus.PENDING.value:
            waiting = await ws._pending_approver_names(a.required_role, employee_id, db)
        out_steps.append(
            {
                "required_role": a.required_role,
                "label": ws._humanize_token(a.required_role),
                "status": a.status,
                "acted_at": a.acted_at,
                "acted_by_name": name,
                "pending_approver_names": waiting,
                "comment": a.comment,
                "sla_deadline_at": a.sla_deadline_at,
            }
        )
    return {
        "id": exc.id,
        "reference": f"EXC-{exc.id:04d}",
        "status": exc.status,
        "exception_types": exc.exception_types or [exc.exception_type],
        "steps": out_steps,
    }


async def change_out(change: TravelRequestChange, db: AsyncSession, *, req: TravelRequest | None = None) -> dict:
    """A change as the trip's views, the approval panel and All Requests show it."""
    if req is None:
        req = await load_trip(change.travel_request_id, db)
    stages = await change_stages(change.id, db)
    pending = _active_stage(change, stages)
    requested_by, _ = await ws._user_identity(change.requested_by_user_id, db)
    decided_by, _ = await ws._user_identity(change.decided_by_user_id, db)
    return {
        "id": change.id,
        "reference": change.reference,
        "travel_request_id": change.travel_request_id,
        "trip_reference": _trip_ref_of(change),
        "change_number": change.change_number,
        "status": change.status,
        "reason": change.reason,
        "employee_user_id": change.employee_user_id,
        "employee_name": await _traveller_name(change.employee_user_id, db),
        "requested_by_name": requested_by,
        "created_at": change.created_at,
        "decided_at": change.decided_at,
        "decided_by_name": decided_by,
        "rejection_reason": change.rejection_reason,
        "applied_at": change.applied_at,
        "days_before_travel": change.days_before_travel,
        "current_approval_stage": change.current_approval_stage,
        "waiting_on": pending.stage_label if pending else None,
        "sla_deadline_at": pending.sla_deadline_at if pending else None,
        "legs": change.legs or [],
        "diff": change.diff or [],
        "summary": diff_lines(change.diff or []),
        "trip": (
            {
                "status": req.status,
                "trip_type": req.trip_type,
                "travel_mode": req.travel_mode,
                "purpose": req.purpose,
                "travel_type": req.travel_type,
                "project_code": req.project_code,
                "booked_by": req.booked_by,
                "id_name": req.id_name,
                "id_type": req.id_type,
                "meal_preference": req.meal_preference,
            }
            if req is not None
            else None
        ),
        "stages": await _stage_dicts(change, stages, db),
        "exception": await _exception_dict(change, db),
        # The old tickets this change left to cancel or reschedule, and how each went.
        "tasks": _change_tasks(change, req),
    }


def _change_tasks(change: TravelRequestChange, req: TravelRequest | None) -> list[dict]:
    from app.services.travel_ticket_task_service import loaded_tasks, task_out

    if req is None:
        return []
    return [task_out(t, req.employee_user_id) for t in loaded_tasks(req) if t.change_id == change.id]


async def changes_for_trip(trip_id: int, db: AsyncSession) -> list[dict]:
    """A trip's changes, newest first."""
    rows = (
        await db.execute(
            select(TravelRequestChange)
            .where(TravelRequestChange.travel_request_id == trip_id)
            .order_by(TravelRequestChange.change_number.desc())
        )
    ).scalars().all()
    req = await load_trip(trip_id, db) if rows else None
    return [await change_out(row, db, req=req) for row in rows]


async def list_pending_changes_for_approver(user_id: int, db: AsyncSession) -> list[dict]:
    """Changes whose current step this person decides (or could, as a delegate), oldest trip
    date first is left to the screen."""
    actor = await db.get(User, user_id)
    if actor is None:
        return []
    candidates = (
        await db.execute(
            select(TravelRequestChange, TravelChangeApprovalStage)
            .join(
                TravelChangeApprovalStage,
                (TravelChangeApprovalStage.change_id == TravelRequestChange.id)
                & (TravelChangeApprovalStage.stage_number == TravelRequestChange.current_approval_stage),
            )
            .where(
                TravelRequestChange.status == TravelChangeStatus.PENDING.value,
                TravelChangeApprovalStage.status == ClaimApprovalStageStatus.PENDING.value,
            )
            .order_by(TravelRequestChange.created_at)
        )
    ).all()
    out = []
    for change, stage in candidates:
        if change.employee_user_id == actor.id:
            continue
        subject = await db.get(User, change.employee_user_id)
        if not await ws._user_matches_required_role(
            actor, stage.required_role, subject.employee_id if subject else None, db
        ):
            continue
        item = await change_out(change, db)
        item["sla_passed_over"] = [
            s["label"] for s in item["stages"] if s["status"] == ws.STAGE_STATUS_SLA_SKIPPED
            and s["stage_number"] < stage.stage_number
        ]
        item["impact_level_code"] = await _impact_level(subject, db)
        out.append(item)
    return out


async def count_pending_changes_for_approver(user_id: int, db: AsyncSession) -> int:
    """How many changes wait on this person (the sidebar's count) — the same test as the list."""
    actor = await db.get(User, user_id)
    if actor is None:
        return 0
    candidates = (
        await db.execute(
            select(TravelRequestChange.employee_user_id, TravelChangeApprovalStage.required_role)
            .join(
                TravelChangeApprovalStage,
                (TravelChangeApprovalStage.change_id == TravelRequestChange.id)
                & (TravelChangeApprovalStage.stage_number == TravelRequestChange.current_approval_stage),
            )
            .where(
                TravelRequestChange.status == TravelChangeStatus.PENDING.value,
                TravelChangeApprovalStage.status == ClaimApprovalStageStatus.PENDING.value,
            )
        )
    ).all()
    n = 0
    for employee_user_id, role in candidates:
        if employee_user_id == actor.id:
            continue
        subject = await db.get(User, employee_user_id)
        if await ws._user_matches_required_role(actor, role, subject.employee_id if subject else None, db):
            n += 1
    return n


async def _impact_level(user: User | None, db: AsyncSession) -> str | None:
    if user is None or not user.employee_id:
        return None
    from app.services.travel_request_service import _employee_impact_bundle, _normalize_level

    bundle = await _employee_impact_bundle([user.employee_id], db)
    _name, impact = bundle.get(user.employee_id, ("", None))
    return _normalize_level(impact.level_code) if impact else None


async def assert_can_view_trip_changes(trip_id: int, user_id: int, role: Role, db: AsyncSession) -> None:
    """Whoever can open the trip can see its changes."""
    from app.services.travel_request_service import get_travel_request_for_viewer

    await get_travel_request_for_viewer(trip_id, user_id, role, db)
