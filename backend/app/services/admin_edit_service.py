"""IT admin edits of someone's travel request or claim — the "edit_requests" permission (IT Admin by
default), asked for on 08/12/2026.

A travel request can be edited whatever stage it's at — pending, waiting on an exception, approved
(with the travel agent or the employee), partly or fully booked — until 30 days after its last
travel date (asked for on 21/12/2026; it used to stop once fully booked). Rejected and cancelled
trips can't be. A claim until it's paid (submitted, waiting on exceptions, in approval, on hold,
sent back, ready for payment). Never your own.

The edit changes the request and nothing else about where it stands: an approved trip stays
approved, approvals already given stand, the approval route isn't set up again and no exception is
raised (the admin's reason covers it). Nobody is emailed (the user's rule) except the admins, once,
when a trip is switched between company and self booking: the employee gets an in-app
notification. A booked leg can't be changed; a trip with a booked leg keeps its shape.

A trip can be switched between company and self booking, either way, while no leg is booked:
- to self booking: the employee books and uploads their own tickets (self_booked_travel_service —
  the same upload, reminders and Travel Desk view as any self-booked trip). Each travel agent's link
  is cancelled (voided_at): it opens saying the booking for that traveller is no longer valid, and
  takes nothing more. The admins' links say the trip was changed to self booking.
- to corporate booking: the trip needs a choice of travel for every leg, as on the request form. An
  approved one isn't sent to the travel agent by the edit (that would email them): the Travel Desk
  sends it, and is told so in Travora. A link cancelled by an earlier switch stays cancelled until
  then.
Either way every active admin gets one email saying so (admin_travel_email).

Other edits on a trip with the agent are listed on the agents' and admins' links (what changed,
from what to what, and when) — they aren't emailed, so they see it when they open the link.

A reason is required; a proof (an image or a PDF) is optional. Each edit is a RequestAdminEdit row
and one audit-log entry ("edited_by_admin") with the changes, the reason and the proof, which the
Audit Logs page opens. Everyone else who sees the request is told only that it was edited by IT
Admin with permission, and which fields.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException, status
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import storage as file_storage
from app.core.config import settings
from app.core.references import travel_ref, trip_ref
from app.core.timezone import format_date, today_ist
from app.models.admin_edit import RequestAdminEdit
from app.models.auth import User
from app.models.expense_category import ExpenseCategory
from app.models.reimbursement import (
    ClaimDraft,
    ClaimInvoice,
    ClaimStatus,
    ClaimTrip,
    Invoice,
    InvoiceField,
    InvoiceLineItem,
    ReimbursementCategory,
)
from app.models.travel_booking import TravelTrip, TripStatus
from app.models.travel_request import (
    TravelOptionType,
    TravelRequest,
    TravelRequestLeg,
    TravelRequestStatus,
    TravelRequestTravelType,
    TripType,
)
from app.services.audit_service import log_event
from app.services.notification_service import create_notification

logger = logging.getLogger(__name__)

EDIT_PERMISSION = "edit_requests"
EDIT_ACTION = "edited_by_admin"
TRAVEL = "TRAVEL_REQUEST"
CLAIM = "CLAIM"
REASON_MAX = 1000
PROOF_MAX_BYTES = 10 * 1024 * 1024
# Who edits, as everyone else is told: "Edited by IT Admin with permission".
EDITOR_LABEL = "IT Admin"

TRAVEL_EDITABLE_STATUSES = (
    TravelRequestStatus.PENDING.value,
    TravelRequestStatus.PENDING_EXCEPTION.value,
    TravelRequestStatus.APPROVED.value,
    TravelRequestStatus.PARTIALLY_BOOKED.value,
    TravelRequestStatus.BOOKED.value,  # booked legs stay as booked (plan_travel_edit)
)
# A trip can be edited until this many days after its last travel date.
TRAVEL_EDIT_DAYS_AFTER_TRIP = 30
CLAIM_EDITABLE_STATUSES = (
    ClaimStatus.SUBMITTED,
    ClaimStatus.PENDING_EXCEPTION,
    ClaimStatus.IN_APPROVAL,
    ClaimStatus.ON_HOLD,
    ClaimStatus.SENT_BACK,
    ClaimStatus.READY_FOR_PAYMENT,
)
_NOT_EDITABLE_TRAVEL = {
    TravelRequestStatus.REJECTED.value: "was rejected",
    TravelRequestStatus.CANCELLED.value: "was cancelled",
}
_NOT_EDITABLE_CLAIM = {
    ClaimStatus.PAID: "has been paid",
    ClaimStatus.REJECTED: "was rejected",
    ClaimStatus.DRAFT: "is still a draft — it's the employee's to finish",
}

_PROOF_TYPES = {
    "pdf": (".pdf", "application/pdf"),
    "jpeg": (".jpg", "image/jpeg"),
    "png": (".png", "image/png"),
    "heic": (".heic", "image/heic"),
}


def travel_reference(req: TravelRequest) -> str:
    return travel_ref(req)


def claim_reference(claim: ClaimDraft) -> str:
    return claim.claim_reference or f"Claim #{claim.id}"


# ------------------------------------------------------------------ reason, proof, who


def clean_reason(reason: str | None) -> str:
    text = " ".join((reason or "").split())
    if len(text) < 5:
        raise HTTPException(status_code=422, detail="Say why you're making this change")
    if len(text) > REASON_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the reason under {REASON_MAX} characters")
    return text


def check_proof(filename: str | None, content: bytes | None) -> dict | None:
    """The optional proof: an image (JPEG, PNG, HEIC) or a PDF, up to 10 MB — judged by its bytes,
    never the name or the type the browser reports. None when no file was attached."""
    if content is None or (not content and not filename):
        return None
    if not content:
        raise HTTPException(status_code=422, detail="The proof file is empty")
    if len(content) > PROOF_MAX_BYTES:
        raise HTTPException(status_code=413, detail="The proof is larger than 10 MB")
    from app.services.travel_booking_service import _file_kind

    kind = _file_kind(content)
    if kind is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Attach the proof as an image (JPEG, PNG or HEIC) or a PDF",
        )
    suffix, content_type = _PROOF_TYPES[kind]
    name = Path(filename or "").name.strip()[:200] or f"proof{suffix}"
    return {"content": content, "suffix": suffix, "content_type": content_type, "filename": name}


def check_not_own(owner_user_id: int, actor_id: int, what: str) -> None:
    if owner_user_id == actor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You can't edit your own {what} — another IT admin has to.",
        )


def trip_last_date(req: TravelRequest, legs: list[TravelRequestLeg] | None = None) -> date | None:
    """The trip's last travel date: its latest leg's, or its return (else travel) date. `legs`: the
    trip's leg rows when they aren't loaded on it (the All Requests list)."""
    dates = [leg.travel_date for leg in (req.legs if legs is None else legs) if leg.travel_date]
    if dates:
        return max(dates)
    return req.return_date or req.travel_date


def travel_edit_blocked(
    req: TravelRequest, legs: list[TravelRequestLeg] | None = None, today: date | None = None
) -> str | None:
    """Why IT admin can't edit this trip ("was rejected", "ended on …"), or None when they can."""
    if req.status not in TRAVEL_EDITABLE_STATUSES:
        return _NOT_EDITABLE_TRAVEL.get(req.status, f"is {str(req.status).replace('_', ' ').lower()}")
    last = trip_last_date(req, legs)
    if last is not None and (today or today_ist()) > last + timedelta(days=TRAVEL_EDIT_DAYS_AFTER_TRIP):
        return f"ended on {format_date(last)}, more than {TRAVEL_EDIT_DAYS_AFTER_TRIP} days ago"
    return None


def check_travel_editable(req: TravelRequest | None, actor_id: int) -> TravelRequest:
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Travel request not found")
    check_not_own(req.employee_user_id, actor_id, "travel request")
    why = travel_edit_blocked(req)
    if why:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{travel_reference(req)} {why}, so it can't be edited any more.",
        )
    return req


async def check_no_open_change(req: TravelRequest, db: AsyncSession) -> None:
    """A trip with a change waiting for approval (travel_change_service) isn't edited here until
    that's decided — the change was worked out against the trip as it is."""
    from app.services.travel_change_service import open_change_for

    change = await open_change_for(req.id, db)
    if change is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{change.reference} is waiting for approval, so {travel_reference(req)} can't be edited "
            "until it's decided.",
        )


def check_claim_editable(claim: ClaimDraft | None, actor_id: int) -> ClaimDraft:
    if claim is None or claim.is_exception_shell:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Claim not found")
    check_not_own(claim.employee_user_id, actor_id, "claim")
    if claim.status not in CLAIM_EDITABLE_STATUSES:
        why = _NOT_EDITABLE_CLAIM.get(claim.status, f"is {claim.status.value.replace('_', ' ').lower()}")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{claim_reference(claim)} {why}, so it can't be edited.",
        )
    return claim


# ------------------------------------------------------------------ changes


def _shown(value) -> str | None:
    """A value as everyone sees it: dates DD/MM/YYYY, blanks as None."""
    if value is None:
        return None
    if isinstance(value, date):
        return format_date(value)
    if isinstance(value, Decimal):
        return f"₹{value:,.2f}"
    text = " ".join(str(value).split())
    return text or None


def entry(key: str, label: str, value, *, modes: list[str] | None = None, agent: bool = True) -> dict:
    """One field of a snapshot. `modes`: the travel modes of the leg it belongs to (an agent sees a
    leg's changes when it's, or was, theirs); None for something about the whole trip. `agent`:
    whether the travel agents may see it (not purpose or project — they're the company's own)."""
    return {"key": key, "label": label, "value": _shown(value), "modes": modes, "agent": agent}


def diff(before: list[dict], after: list[dict]) -> list[dict]:
    """What changed between two snapshots, in the after snapshot's order (then anything only in the
    before one, i.e. removed): [{"field", "label", "before", "after", "modes", "agent"}]."""
    old = {e["key"]: e for e in before}
    new = {e["key"]: e for e in after}
    changes = []
    for key in [*new, *(k for k in old if k not in new)]:
        a, b = old.get(key), new.get(key)
        was = a["value"] if a else None
        now = b["value"] if b else None
        if was == now:
            continue
        ref = b or a
        modes = sorted({*(a.get("modes") or [] if a else []), *(b.get("modes") or [] if b else [])}) or None
        changes.append(
            {
                "field": key,
                "label": ref["label"],
                "before": was,
                "after": now,
                "modes": modes,
                "agent": bool(ref.get("agent", True)),
            }
        )
    return changes


def changes_for_agent(changes: list[dict], agent_mode: str | None) -> list[dict]:
    """The changes a travel agent sees on their link: nothing internal (purpose, project), and of
    the legs' changes only those of legs that are, or were, theirs. None/ALL: every agent-visible
    change (a link from before agents were split covers every leg)."""
    from app.services.travel_request_service import LEGACY_ALL_LEGS

    shown = []
    for change in changes or []:
        if not change.get("agent", True):
            continue
        modes = change.get("modes")
        if agent_mode and agent_mode != LEGACY_ALL_LEGS and modes and agent_mode not in modes:
            continue
        shown.append(change)
    return shown


def changes_text(changes: list[dict], limit: int = 6) -> str:
    labels = []
    for change in changes:
        if change["label"] not in labels:
            labels.append(change["label"])
    text = ", ".join(labels[:limit])
    return text + (f" and {len(labels) - limit} more" if len(labels) > limit else "")


# ------------------------------------------------------------------ saving an edit


async def _save_proof(entity_type: str, entity_id: int, proof: dict | None) -> str | None:
    if proof is None:
        return None
    folder = Path(settings.admin_edit_proof_storage_dir) / entity_type.lower() / str(entity_id)
    path = folder / f"{uuid.uuid4().hex}{proof['suffix']}"
    await file_storage.save(path, proof["content"], proof["content_type"])
    return str(path)


async def _record(
    *,
    entity_type: str,
    entity_id: int,
    audit_entity_type: str,
    actor_id: int,
    reason: str,
    changes: list[dict],
    proof: dict | None,
    proof_path: str | None,
    switched_to_self: bool = False,
    switched_to_company: bool = False,
    db: AsyncSession,
) -> RequestAdminEdit:
    """The edit's row and its audit entry (not committed)."""
    row = RequestAdminEdit(
        entity_type=entity_type,
        entity_id=entity_id,
        actor_user_id=actor_id,
        reason=reason,
        changes=changes,
        switched_to_self=switched_to_self,
        switched_to_company=switched_to_company,
        proof_storage_path=proof_path,
        proof_filename=proof["filename"] if proof else None,
        proof_content_type=proof["content_type"] if proof else None,
        proof_size_bytes=len(proof["content"]) if proof else None,
    )
    db.add(row)
    await db.flush()
    await log_event(
        entity_type=audit_entity_type,
        entity_id=str(entity_id),
        action=EDIT_ACTION,
        actor_id=actor_id,
        old={key: change["before"] for key, change in _audit_keys(changes)},
        new={
            **{key: change["after"] for key, change in _audit_keys(changes)},
            # Shown above the changes on Audit Logs, with the proof to open.
            "admin_edit": {
                "edit_id": row.id,
                "permission": EDIT_PERMISSION,
                "reason": reason,
                "proof_filename": row.proof_filename,
                "switched_to_self": switched_to_self,
                "switched_to_company": switched_to_company,
                # In the edit's order (the database may reorder the keys above).
                "fields": row.changed_fields,
            },
        },
        db=db,
    )
    return row


def _audit_keys(changes: list[dict]) -> list[tuple[str, dict]]:
    """Each change under its label, numbered when two share one (two bills with the same name)."""
    seen: dict[str, int] = {}
    out = []
    for change in changes:
        label = change["label"]
        seen[label] = seen.get(label, 0) + 1
        out.append((label if seen[label] == 1 else f"{label} ({seen[label]})", change))
    return out


async def edits_for(entity_type: str, entity_id: int, db: AsyncSession) -> list[RequestAdminEdit]:
    return list(
        (
            await db.execute(
                select(RequestAdminEdit)
                .where(RequestAdminEdit.entity_type == entity_type, RequestAdminEdit.entity_id == entity_id)
                .order_by(RequestAdminEdit.id)
            )
        )
        .scalars()
        .all()
    )


async def edits_for_many(entity_type: str, entity_ids, db: AsyncSession) -> dict[int, list[RequestAdminEdit]]:
    """The edits of several requests at once: {entity_id: [edits, oldest first]}."""
    ids = sorted({int(i) for i in entity_ids or [] if i is not None})
    out: dict[int, list[RequestAdminEdit]] = {}
    if not ids:
        return out
    rows = (
        await db.execute(
            select(RequestAdminEdit)
            .where(RequestAdminEdit.entity_type == entity_type, RequestAdminEdit.entity_id.in_(ids))
            .order_by(RequestAdminEdit.id)
        )
    ).scalars()
    for row in rows:
        out.setdefault(row.entity_id, []).append(row)
    return out


def public_note(edit: RequestAdminEdit) -> dict:
    """What everyone else who sees the request is shown about an edit."""
    return {
        "edited_at": edit.created_at,
        "edited_by": EDITOR_LABEL,
        "changed_fields": edit.changed_fields,
        "switched_to_self": bool(edit.switched_to_self),
        "switched_to_company": bool(getattr(edit, "switched_to_company", False)),
    }


async def admin_history(entity_type: str, entity_id: int, db: AsyncSession) -> list[dict]:
    """Every edit in full, for the IT admin's edit panel: who, when, what, why and the proof."""
    rows = await edits_for(entity_type, entity_id, db)
    names: dict[int, str] = {}
    out = []
    for row in rows:
        if row.actor_user_id not in names:
            user = await db.get(User, row.actor_user_id)
            names[row.actor_user_id] = (user.full_name or user.email) if user else "IT Admin"
        out.append(
            {
                "id": row.id,
                "edited_at": row.created_at,
                "edited_by": names[row.actor_user_id],
                "reason": row.reason,
                "changes": row.changes or [],
                "switched_to_self": bool(row.switched_to_self),
                "switched_to_company": bool(row.switched_to_company),
                "proof_filename": row.proof_filename,
            }
        )
    return out


async def read_proof(edit_id: int, db: AsyncSession) -> tuple[bytes, str, str]:
    row = await db.get(RequestAdminEdit, edit_id)
    if row is None or not row.proof_storage_path:
        raise HTTPException(status_code=404, detail="No proof was attached to this change")
    content = await file_storage.read(row.proof_storage_path)
    if content is None:
        raise HTTPException(status_code=404, detail="The proof file is missing")
    return content, row.proof_content_type or "application/octet-stream", row.proof_filename or "proof"


async def erase_edits(entity_type: str, entity_id: int, db: AsyncSession) -> list[str]:
    """For deleting a request / claim for good: removes its edits (not committed) and returns their
    proofs' paths, to delete once the deletion is committed."""
    rows = await edits_for(entity_type, entity_id, db)
    paths = [row.proof_storage_path for row in rows if row.proof_storage_path]
    if rows:
        await db.execute(
            delete(RequestAdminEdit).where(
                RequestAdminEdit.entity_type == entity_type, RequestAdminEdit.entity_id == entity_id
            )
        )
    return paths


async def delete_files(paths: list[str]) -> None:
    for path in paths:
        try:
            await file_storage.delete(path)
        except Exception:  # noqa: BLE001 — a leftover file mustn't undo what was committed
            logger.exception("Couldn't delete %s", path)


# ================================================================== travel requests

TRIP_TYPE_LABELS = {"ONE_WAY": "One way", "ROUND_TRIP": "Round trip", "MULTI_CITY": "Multi-city"}
MODE_LABELS = {"FLIGHT": "Flight", "TRAIN": "Train", "BUS": "Bus"}
BOOKED_BY_LABELS = {
    "COMPANY": "The company (travel agent)",
    "SELF": "The employee (self booking)",
    "MIXED": "Some legs each (the company and the employee)",
}
TRAVEL_TYPE_LABELS = {"PROJECT": "Project", "NON_PROJECT": "Non-project"}


def _mode(value) -> str:
    return str(getattr(value, "value", value) or "").strip().upper()


def _leg_value(leg, key):
    return leg.get(key) if isinstance(leg, dict) else getattr(leg, key, None)


def trip_segments(*, trip_type: str, mode: str, from_city, to_city, travel_date, return_date, legs) -> list[dict]:
    """The ticketable legs of a trip shape (as travel_request_service._segments_for_request does for
    a saved request): [{"seq", "mode", "from_city", "to_city", "travel_date"}]."""
    from app.services.travel_request_service import _segments_for_request

    shape = SimpleNamespace(
        trip_type=trip_type,
        travel_mode=mode,
        from_city=from_city,
        to_city=to_city,
        travel_date=travel_date,
        return_date=return_date,
        legs=[
            SimpleNamespace(
                leg_sequence=i,
                travel_mode=_mode(_leg_value(leg, "travel_mode")) or mode,
                from_city=_leg_value(leg, "from_city"),
                to_city=_leg_value(leg, "to_city"),
                travel_date=_leg_value(leg, "travel_date"),
            )
            for i, leg in enumerate((legs or []) if trip_type == TripType.MULTI_CITY.value else [], start=1)
        ],
    )
    return [
        {k: s[k] for k in ("seq", "mode", "from_city", "to_city", "travel_date")} for s in _segments_for_request(shape)
    ]


def _same_segment(a: dict, b: dict) -> bool:
    norm = lambda v: " ".join(str(v or "").split()).lower()  # noqa: E731
    return (
        _mode(a["mode"]) == _mode(b["mode"])
        and norm(a["from_city"]) == norm(b["from_city"])
        and norm(a["to_city"]) == norm(b["to_city"])
        and a["travel_date"] == b["travel_date"]
    )


def pick_text(pick: dict | None) -> str | None:
    from app.services.agent_booking_email import pick_lines

    lines = pick_lines(pick)
    return "; ".join(lines) if lines else None


def travel_snapshot(state: SimpleNamespace) -> list[dict]:
    """A trip as its fields, for comparing before and after an edit. `state` has the request's
    columns plus `segments` (trip_segments) and `picks` ({seq: pick})."""
    multi = state.trip_type == TripType.MULTI_CITY.value
    segments = state.segments
    trip_modes = sorted({_mode(s["mode"]) for s in segments}) or None
    out = [
        entry(
            "booked_by", "Who books the tickets", BOOKED_BY_LABELS.get(state.booked_by, state.booked_by), agent=False
        ),
        entry("trip_type", "Trip type", TRIP_TYPE_LABELS.get(state.trip_type, state.trip_type), modes=trip_modes),
    ]
    if multi:
        for n, s in enumerate(segments, start=1):
            key, modes = s["seq"], [_mode(s["mode"])]
            out += [
                entry(f"leg_{key}_mode", f"Leg {n}: travel mode", MODE_LABELS.get(_mode(s["mode"])), modes=modes),
                entry(
                    f"leg_{key}_route",
                    f"Leg {n}: route",
                    f"{s['from_city'] or '—'} → {s['to_city'] or '—'}",
                    modes=modes,
                ),
                entry(f"leg_{key}_date", f"Leg {n}: date", s["travel_date"], modes=modes),
            ]
    else:
        modes = [_mode(state.travel_mode)]
        out += [
            entry("travel_mode", "Travel mode", MODE_LABELS.get(_mode(state.travel_mode)), modes=trip_modes),
            entry("from_city", "From", state.from_city, modes=modes),
            entry("to_city", "To", state.to_city, modes=modes),
            entry("travel_date", "Travel date", state.travel_date, modes=modes),
            entry(
                "return_date",
                "Return date",
                state.return_date if state.trip_type == TripType.ROUND_TRIP.value else None,
                modes=modes,
            ),
        ]
    count = len(segments)
    if count > 1:
        # Who books each leg (chosen per leg since 14/12/2026). Like the trip's, never on an agent's link.
        for n, s in enumerate(segments, start=1):
            out.append(
                entry(
                    f"leg_{s['seq']}_booked_by",
                    f"Leg {n}: who books",
                    BOOKED_BY_LABELS.get(s.get("booked_by") or "COMPANY"),
                    modes=[_mode(s["mode"])],
                    agent=False,
                )
            )
    for n, s in enumerate(segments, start=1):
        label = "Choice of travel" if count == 1 else f"Leg {n}: choice of travel"
        out.append(entry(f"pick_{s['seq']}", label, pick_text(state.picks.get(s["seq"])), modes=[_mode(s["mode"])]))
    from app.services.travel_id_proof_service import id_type_label, meal_label

    out += [
        entry("purpose", "Trip purpose", state.purpose, agent=False),
        entry("travel_type", "Travel type", TRAVEL_TYPE_LABELS.get(state.travel_type, state.travel_type), agent=False),
        entry("project_code", "Project code", state.project_code, agent=False),
        entry("notes", "Notes", state.notes),
        entry("id_name", "Name as per ID", state.id_name),
        entry("id_type", "ID type", id_type_label(state.id_type)),
        entry("meal_preference", "Meal preference", meal_label(state.meal_preference)),
        entry("passport_number", "Passport number", state.passport_number),
        entry("passport_expiry", "Passport expiry", state.passport_expiry),
    ]
    return out


def picks_by_seq(picks) -> dict[int, dict]:
    out = {}
    for pick in picks or []:
        raw = pick.model_dump() if hasattr(pick, "model_dump") else dict(pick or {})
        try:
            seq = int(raw.get("seq"))
        except (TypeError, ValueError):
            continue
        out[seq] = raw
    return out


def request_state(req: TravelRequest) -> SimpleNamespace:
    from app.services.travel_request_service import _segments_for_request

    return SimpleNamespace(
        booked_by=req.booked_by or "COMPANY",
        trip_type=req.trip_type,
        travel_mode=req.travel_mode,
        from_city=req.from_city,
        to_city=req.to_city,
        travel_date=req.travel_date,
        return_date=req.return_date,
        segments=[
            {k: s[k] for k in ("seq", "mode", "from_city", "to_city", "travel_date", "booked_by")}
            for s in _segments_for_request(req)
        ],
        picks=picks_by_seq(req.leg_picks),
        purpose=req.purpose,
        travel_type=req.travel_type,
        project_code=req.project_code,
        notes=req.notes,
        id_name=req.id_name,
        id_type=req.id_type,
        meal_preference=req.meal_preference,
        passport_number=req.passport_number,
        passport_expiry=req.passport_expiry,
    )


def validate_one_pick(pick: dict, *, seq: int, mode: str, count: int, day=None, position: int | None = None) -> dict:
    """One leg's choice, checked as on the travel request form (validate_leg_picks). `day`: the
    leg's travel date (a train or bus leg's Leave after is on it or the day after). `position`: the
    leg's place in the trip, for messages ("leg 2"; its number when left out)."""
    from app.services.travel_request_service import validate_leg_picks

    try:
        cleaned = validate_leg_picks(
            [{**pick, "seq": 1}],
            trip_type=TripType.MULTI_CITY.value,
            return_date=None,
            legs=[{"travel_mode": mode, "travel_date": day}],
            mode=mode,
        )[0]
    except HTTPException as exc:
        if count > 1 and isinstance(exc.detail, str):
            exc.detail = exc.detail.replace("the trip", f"leg {position or seq}")
        raise
    return {**cleaned, "seq": seq}


async def _clean_option(option_type: TravelOptionType, value: str | None, current: str | None, label: str, db) -> str:
    """A dropdown value: kept as it is when unchanged (it may have been retired since), else it
    must be an available option."""
    from app.services.travel_request_service import _require_active_option

    text = (value or "").strip()
    if text == (current or "").strip() and text:
        return current
    if not text:
        raise HTTPException(status_code=422, detail=f"{label} is required")
    return await _require_active_option(option_type, text, label, db)


def _clean_id_name(value: str | None, current: str | None) -> str | None:
    name = " ".join((value or "").split())
    if not name:
        if current:
            raise HTTPException(status_code=422, detail="Enter the traveller's name exactly as it appears on their ID")
        return None
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Enter the traveller's name exactly as it appears on their ID")
    if len(name) > 255:
        raise HTTPException(status_code=422, detail="The name as per ID is too long")
    return name


def _clean_id_type(value: str | None, current: str | None) -> str | None:
    from app.services.travel_id_proof_service import ID_TYPES

    code = (value or "").strip().upper()
    if not code:
        if current:
            raise HTTPException(status_code=422, detail="Choose which ID the traveller has")
        return None
    if code not in ID_TYPES:
        raise HTTPException(status_code=422, detail="Choose which ID the traveller has")
    return code


async def load_travel_request(request_id: int, db: AsyncSession) -> TravelRequest | None:
    return (
        await db.execute(
            select(TravelRequest)
            .options(selectinload(TravelRequest.legs), selectinload(TravelRequest.tickets))
            .where(TravelRequest.id == request_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


TO_SELF = "TO_SELF"
TO_COMPANY = "TO_COMPANY"
# Some legs switched, and the trip ends up booked some legs each way (MIXED).
TO_MIXED = "TO_MIXED"


async def plan_travel_edit(
    req: TravelRequest, data, db: AsyncSession
) -> tuple[SimpleNamespace, list[dict], str | None]:
    """Checks the edited trip and works out what changes: (the new state, the changes, the switch
    of who books it — TO_SELF / TO_COMPANY when the whole trip now goes one way, TO_MIXED when some
    legs switched and it's booked both ways, or None). Changes nothing.

    The form numbers the legs 1..N in travel order; they're matched to the trip's own leg numbers
    in that order (numbers can have gaps once a trip has been changed), and a leg added past the
    last gets a new number (`after.seq_map`: form position → leg number)."""
    from app.services.leg_booking import BOOKED_BY_COMPANY, BOOKED_BY_SELF, clean_leg_booking, summary
    from app.services.travel_id_proof_service import clean_meal_preference, clean_passport
    from app.services.travel_request_service import leg_label, validate_trip_shape

    before = request_state(req)
    ticketed = {t.leg_sequence for t in (req.tickets or [])}

    mode = _mode(data.travel_mode)
    if mode not in MODE_LABELS:
        raise HTTPException(status_code=422, detail="Choose flight, train or bus")
    legs = list(data.legs or [])
    # An admin may need to correct a date that's already gone (a self-booked trip whose tickets are
    # late, say), so past dates are allowed here; the order of the dates still has to make sense.
    trip_type = validate_trip_shape(
        trip_type=data.trip_type,
        from_city=data.from_city,
        to_city=data.to_city,
        travel_date=data.travel_date,
        return_date=data.return_date,
        legs=legs,
        today=date.min,
    )
    multi = trip_type == TripType.MULTI_CITY.value
    if multi:
        for leg in legs:
            leg_mode = _mode(leg.travel_mode) or mode
            if leg_mode not in MODE_LABELS:
                raise HTTPException(status_code=422, detail="Choose flight, train or bus for every leg")
        mode = _mode(legs[0].travel_mode) or mode
    from_city = None if multi else " ".join((data.from_city or "").split())
    to_city = None if multi else " ".join((data.to_city or "").split())
    travel_date = None if multi else data.travel_date
    return_date = data.return_date if trip_type == TripType.ROUND_TRIP.value else None
    segments = trip_segments(
        trip_type=trip_type,
        mode=mode,
        from_city=from_city,
        to_city=to_city,
        travel_date=travel_date,
        return_date=return_date,
        legs=legs,
    )
    # Form positions → the trip's leg numbers (see above).
    existing = [s["seq"] for s in before.segments]
    next_seq = max(
        [int(getattr(req, "next_leg_seq", None) or 1), *(n + 1 for n in existing), *(n + 1 for n in ticketed)]
    )
    seq_map: dict[int, int] = {}
    for position in range(1, len(segments) + 1):
        if position <= len(existing):
            seq_map[position] = existing[position - 1]
        else:
            seq_map[position] = next_seq
            next_seq += 1
    for seg in segments:
        seg["seq"] = seq_map[seg["seq"]]

    # Who books each leg (COMPANY / SELF), and which legs that switches.
    by_position = clean_leg_booking(
        data.booked_by, getattr(data, "leg_booking", None), list(range(1, len(segments) + 1))
    )
    booking = {seq_map[position]: who for position, who in by_position.items()}
    for seg in segments:
        seg["booked_by"] = booking[seg["seq"]]
    booked_by = summary(booking.values())
    before_who = {seg["seq"]: seg.get("booked_by") or BOOKED_BY_COMPANY for seg in before.segments}
    to_self = sorted(seq for seq, who in booking.items() if who == BOOKED_BY_SELF and before_who.get(seq, who) != who)
    to_company = sorted(
        seq for seq, who in booking.items() if who == BOOKED_BY_COMPANY and before_who.get(seq, who) != who
    )
    switch = None
    if to_self or to_company:
        switch = TO_SELF if booked_by == BOOKED_BY_SELF else TO_COMPANY if booked_by == BOOKED_BY_COMPANY else TO_MIXED
    switched_booked = sorted(set(to_self + to_company) & ticketed)
    if switched_booked:
        if switch in (TO_SELF, TO_COMPANY) and before.booked_by not in (booked_by, "MIXED"):
            # The whole trip switched (as it could before legs were chosen one by one).
            to = "self booking" if switch == TO_SELF else "corporate booking"
            detail = f"Some of this trip's tickets are already booked, so it can't be switched to {to}."
        else:
            seg = next((x for x in before.segments if x["seq"] == switched_booked[0]), None)
            name = leg_label(seg["from_city"], seg["to_city"], seg["travel_date"]) if seg else "A leg"
            detail = f"{name} is already booked, so who books it can't change."
        raise HTTPException(status_code=409, detail=detail)

    # A booked leg stays as it was booked, and so does the trip's shape.
    if ticketed:
        if trip_type != before.trip_type or len(segments) != len(before.segments):
            raise HTTPException(
                status_code=409,
                detail="Some of this trip's tickets are already booked, so its trip type and legs can't change.",
            )
        old_by_seq = {s["seq"]: s for s in before.segments}
        for seq in sorted(ticketed):
            old, new = old_by_seq.get(seq), next((s for s in segments if s["seq"] == seq), None)
            if old is not None and new is not None and not _same_segment(old, new):
                raise HTTPException(
                    status_code=409,
                    detail=f"{leg_label(old['from_city'], old['to_city'], old['travel_date'])} is already booked, "
                    "so it can't be changed.",
                )

    # Choices of travel: none on a leg the employee books; otherwise one per leg, as on the form. A
    # leg that's booked keeps its choice; one whose route, date, mode and choice are unchanged keeps
    # what it had (even an older kind of choice the form no longer makes).
    picks: dict[int, dict] = {}
    sent = {seq_map[pos]: pick for pos, pick in picks_by_seq(data.leg_picks).items() if pos in seq_map}
    old_by_seq = {s["seq"]: s for s in before.segments}
    for position, s in enumerate(segments, start=1):
        if s["booked_by"] != BOOKED_BY_COMPANY:
            continue
        seq = s["seq"]
        old_pick = before.picks.get(seq)
        unchanged_leg = seq in old_by_seq and _same_segment(old_by_seq[seq], s)
        if seq in ticketed and old_pick is not None:
            picks[seq] = old_pick
            continue
        pick = sent.get(seq)
        if unchanged_leg and old_pick is not None and (pick is None or _pick_key(pick) == _pick_key(old_pick)):
            picks[seq] = old_pick
            continue
        if pick is None:
            leg_name = "the trip" if len(segments) == 1 else f"leg {position}"
            raise HTTPException(status_code=422, detail=f"Choose a flight, train or bus for {leg_name}")
        picks[seq] = validate_one_pick(
            pick, seq=seq, mode=_mode(s["mode"]), count=len(segments), day=s.get("travel_date"), position=position
        )

    travel_type = _mode(data.travel_type) or TravelRequestTravelType.NON_PROJECT.value
    if travel_type not in TRAVEL_TYPE_LABELS:
        raise HTTPException(status_code=422, detail="Invalid travel_type")
    project_code = None
    if travel_type == TravelRequestTravelType.PROJECT.value:
        project_code = await _clean_option(
            TravelOptionType.PROJECT_CODE, data.project_code, req.project_code, "Project code", db
        )
    if (data.purpose or "").strip().lower() == "relocation" and (data.purpose or "").strip() != (
        req.purpose or ""
    ).strip():
        raise HTTPException(status_code=422, detail="Relocation isn't a travel request purpose")
    purpose = await _clean_option(TravelOptionType.TRIP_PURPOSE, data.purpose, req.purpose, "Trip purpose", db)

    id_name = _clean_id_name(data.id_name, req.id_name)
    id_type = _clean_id_type(data.id_type, req.id_type)
    meal = (data.meal_preference or "").strip()
    meal = clean_meal_preference(meal) if meal else (None if not req.meal_preference else clean_meal_preference(None))
    passport_number = re.sub(r"[\s-]", "", data.passport_number or "").upper() or None
    passport = {"passport_number": req.passport_number, "passport_expiry": req.passport_expiry}
    if passport_number != req.passport_number or data.passport_expiry != req.passport_expiry:
        passport = clean_passport(passport_number, data.passport_expiry)
    notes = (data.notes or "").strip() or None

    after = SimpleNamespace(
        booked_by=booked_by,
        leg_booking=booking,
        seq_map=seq_map,
        next_leg_seq=next_seq,
        to_self=to_self,
        to_company=to_company,
        trip_type=trip_type,
        travel_mode=mode,
        from_city=from_city,
        to_city=to_city,
        travel_date=travel_date,
        return_date=return_date,
        segments=segments,
        legs=legs,
        picks=picks,
        purpose=purpose,
        travel_type=travel_type,
        project_code=project_code,
        notes=notes,
        id_name=id_name,
        id_type=id_type,
        meal_preference=meal,
        **passport,
    )
    changes = diff(travel_snapshot(before), travel_snapshot(after))
    return after, changes, switch


def _pick_key(pick: dict | None) -> tuple:
    """What a choice says, to tell whether the form sent back the stored one unchanged."""
    from app.services.travel_request_service import clean_bus_types, clean_time_windows, pick_options

    if not pick:
        return ()
    options = tuple(
        (str(o.get("name") or ""), str(o.get("number") or ""), str(o.get("depart_time") or ""))
        for o in pick_options(pick)
    )
    return (
        pick.get("choice"),
        options,
        " ".join(str(pick.get("note") or "").split()),
        tuple(clean_time_windows(pick.get("time_windows"))),
        tuple(clean_bus_types(pick.get("bus_types"))),
        # "YYYY-MM-DDTHH:MM", whatever zone came with it (replies sent "+05:30" until 14/12/2026).
        str(pick.get("leave_after") or "")[:16],
        str(pick.get("reach_by") or "")[:16],
    )


def _apply_travel_edit(req: TravelRequest, after: SimpleNamespace, db: AsyncSession) -> None:
    req.booked_by = after.booked_by
    req.trip_type = after.trip_type
    req.travel_mode = after.travel_mode
    req.from_city = after.from_city
    req.to_city = after.to_city
    req.travel_date = after.travel_date
    req.return_date = after.return_date
    req.purpose = after.purpose
    req.travel_type = after.travel_type
    req.project_code = after.project_code
    req.notes = after.notes
    req.id_name = after.id_name
    req.id_type = after.id_type
    req.meal_preference = after.meal_preference
    req.passport_number = after.passport_number
    req.passport_expiry = after.passport_expiry
    req.leg_picks = [after.picks[s["seq"]] for s in after.segments if s["seq"] in after.picks] or None

    # Every trip's legs as rows (one-way and round trips too), changed in place by their number —
    # tickets, choices and agent messages refer to a leg by it — with who books each.
    from app.services.travel_request_service import leg_rows_for_shape

    rows = leg_rows_for_shape(
        trip_type=after.trip_type,
        mode=after.travel_mode,
        from_city=after.from_city,
        to_city=after.to_city,
        travel_date=after.travel_date,
        return_date=after.return_date,
        legs=after.legs,
    )
    existing = {leg.leg_sequence: leg for leg in req.legs or []}
    seq_map = getattr(after, "seq_map", None) or {}
    booking = getattr(after, "leg_booking", None) or {}
    kept = set()
    for row_values in rows:
        seq = seq_map.get(row_values["seq"], row_values["seq"])
        values = {
            "travel_mode": row_values["travel_mode"] or after.travel_mode,
            "from_city": row_values["from_city"],
            "to_city": row_values["to_city"],
            "travel_date": row_values["travel_date"],
            "preferred_time": row_values["preferred_time"],
            "booked_by": booking.get(seq, "COMPANY"),
        }
        kept.add(seq)
        row = existing.get(seq)
        if row is None:
            req.legs.append(TravelRequestLeg(travel_request_id=req.id, leg_sequence=seq, **values))
        else:
            for key, value in values.items():
                setattr(row, key, value)
    # Legs that are no longer part of the trip go (their numbers are never handed out again).
    for seq, row in existing.items():
        if seq not in kept:
            req.legs.remove(row)
    req.next_leg_seq = max(
        int(getattr(req, "next_leg_seq", None) or 1),
        int(getattr(after, "next_leg_seq", None) or 1),
        *(n + 1 for n in kept),
    )


def agent_modes_to_send(req: TravelRequest) -> list[str]:
    """After an edit of an approved trip: modes with an unbooked leg the company books whose agent
    has no link in force (a leg changed to a flight on a train-only trip, a leg switched to company
    booking). The Travel Desk sends those — the edit doesn't email the agents."""
    from app.services.travel_request_service import AGENT_MODES, LEGACY_ALL_LEGS, company_segments_of

    if req.status not in (
        TravelRequestStatus.APPROVED.value,
        TravelRequestStatus.PARTIALLY_BOOKED.value,
    ):
        return []
    links = {link.mode for link in req.live_agent_links}
    if LEGACY_ALL_LEGS in links:
        return []  # one link covering every leg
    ticketed = {t.leg_sequence for t in req.tickets or []}
    wanted = {
        _mode(s["mode"] or req.travel_mode)
        for s in company_segments_of(req)
        if s["seq"] not in ticketed and _mode(s["mode"] or req.travel_mode) in AGENT_MODES
    }
    return sorted(wanted - links)


def links_to_cancel(req: TravelRequest, links) -> list:
    """After legs switched to self booking: the agents' links with nothing left to book — a mode
    with no leg the company books (a link from before agents were split: no such leg at all)."""
    from app.services.travel_request_service import LEGACY_ALL_LEGS, company_segments_of

    company_modes = {_mode(s["mode"] or req.travel_mode) for s in company_segments_of(req)}
    return [
        link
        for link in links
        if (not company_modes if link.mode == LEGACY_ALL_LEGS else _mode(link.mode) not in company_modes)
    ]


async def edit_travel_request(
    *, request_id: int, data, reason: str, proof: dict | None, actor_id: int, db: AsyncSession
) -> dict:
    from app.core.timezone import now_ist
    from app.models.travel_request import TravelAgentLink
    from app.services.admin_travel_email import email_admins_booking_switched

    reason = clean_reason(reason)
    req = check_travel_editable(await load_travel_request(request_id, db), actor_id)
    await check_no_open_change(req, db)
    after, changes, switch = await plan_travel_edit(req, data, db)
    if not changes:
        raise HTTPException(status_code=422, detail="Nothing was changed")
    # The agents who had the trip, for the admins' email.
    agents_had_it = sorted({link.mode for link in req.live_agent_links})

    proof_path = await _save_proof(TRAVEL, req.id, proof)
    cancelled_modes: list[str] = []
    try:
        _apply_travel_edit(req, after, db)
        if after.to_self:
            # An agent left with nothing to book: their link now says the booking for this traveller
            # is no longer valid (all of them when the whole trip is now self booking).
            links = (
                (
                    await db.execute(
                        select(TravelAgentLink).where(
                            TravelAgentLink.travel_request_id == req.id, TravelAgentLink.voided_at.is_(None)
                        )
                    )
                )
                .scalars()
                .all()
            )
            for link in links_to_cancel(req, links):
                link.voided_at = now_ist()
                cancelled_modes.append(link.mode)
        edit = await _record(
            entity_type=TRAVEL,
            entity_id=req.id,
            audit_entity_type="travel_request",
            actor_id=actor_id,
            reason=reason,
            changes=changes,
            proof=proof,
            proof_path=proof_path,
            switched_to_self=switch == TO_SELF,
            switched_to_company=switch == TO_COMPANY,
            db=db,
        )
        await _tell_traveller(req, changes, reason, switch, db, after=after)
        await db.commit()
    except Exception:
        await db.rollback()
        if proof_path:
            await delete_files([proof_path])
        raise

    fresh = await load_travel_request(req.id, db)
    to_send = agent_modes_to_send(fresh)
    admins_emailed = 0
    if switch:
        if after.to_company:
            await _tell_travel_desk(fresh, to_send, db, seqs=after.to_company)
        # One email to every admin (never raises: the edit is saved either way).
        admins_emailed = await email_admins_booking_switched(
            fresh,
            to_self=switch == TO_SELF,
            mixed=switch == TO_MIXED,
            changes=changes,
            agents_had_it=sorted(cancelled_modes) if switch != TO_SELF else agents_had_it,
            db=db,
        )
        fresh = await load_travel_request(req.id, db)
    return {
        "edit_id": edit.id,
        "changes": changes,
        "switched_to_self": switch == TO_SELF,
        "switched_to_company": switch == TO_COMPANY,
        # Some legs switched, and the trip is now booked some legs each way.
        "switched_legs": switch == TO_MIXED,
        "admins_emailed": admins_emailed,
        "send_to_agents": to_send,
        "request": fresh,
    }


async def _tell_travel_desk(req: TravelRequest, to_send: list[str], db, seqs: list[int] | None = None) -> None:
    """Legs of an approved trip switched to corporate booking: the Travel Desk (HRBPs) sends them to
    the travel agent — in Travora only. `seqs`: the legs switched (all of them when left out).
    Never raises: the edit is saved either way."""
    from app.models.auth import Role
    from app.services.travel_request_service import AGENT_NAMES, company_segments_of, segment_mode

    if req.status not in (TravelRequestStatus.APPROVED.value, TravelRequestStatus.PARTIALLY_BOOKED.value):
        return
    try:
        ref = travel_reference(req)
        agents = " and the ".join(AGENT_NAMES.get(m, "travel agent") for m in to_send)
        ticketed = {t.leg_sequence for t in req.tickets or []}
        company = [s for s in company_segments_of(req) if s["seq"] not in ticketed]
        buses = any(segment_mode(req, s) == "BUS" for s in company)
        steps = [f"send it to the {agents}" if agents else None, "book its bus legs" if buses else None]
        todo = " and ".join(s for s in steps if s) or "book it"
        owner = await db.get(User, req.employee_user_id)
        who = (owner.full_name or owner.email) if owner else "the traveller"
        whole = (req.booked_by or "COMPANY") == "COMPANY" and (seqs is None or len(seqs) == len(company))
        if whole:
            title = f"{ref} is now booked by the company"
            body = f"IT Admin changed {who}'s approved trip {ref} from self booking to corporate booking. "
        else:
            switched = [s["label"] for s in company if seqs is None or s["seq"] in seqs]
            title = f"{ref}: the company now books {'a leg' if len(switched) == 1 else 'some legs'}"
            body = (
                f"IT Admin changed who books {who}'s approved trip {ref}: the company now books "
                f"{_and_list(switched)}; {who} books the rest themselves. "
            )
        hrbps = (
            (await db.execute(select(User).where(User.role == Role.HRBP_HR, User.is_active.is_(True)))).scalars().all()
        )
        for hrbp in hrbps:
            await create_notification(
                user_id=hrbp.id,
                title=title,
                body=f"{body}From the Travel Desk, {todo}.",
                link="/travel-desk",
                category="ACTION_REQUIRED",
                db=db,
                send_email=False,
            )
        await db.commit()
    except Exception:  # noqa: BLE001 — the edit is already saved
        await db.rollback()
        logger.exception("Couldn't tell the Travel Desk that TR-%s is now booked by the company", req.id)


def _and_list(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


async def _tell_traveller(
    req: TravelRequest, changes: list[dict], reason: str, switch: str | None, db, *, after=None
) -> None:
    """In Travora only — nobody is emailed about an edit (the admins are, separately, on a switch)."""
    ref = travel_reference(req)
    # On a switch, the choices of travel it drops or needs go without saying.
    others = [c for c in changes if not _switch_change(c, bool(switch))]
    also = f" Also changed: {changes_text(others)}." if others else ""
    under_way = req.status in (TravelRequestStatus.APPROVED.value, TravelRequestStatus.PARTIALLY_BOOKED.value)
    to_self = list(getattr(after, "to_self", None) or [])
    to_company = list(getattr(after, "to_company", None) or [])
    if switch == TO_MIXED:
        # Some legs switched, and it's booked both ways now: name them.
        labels = {seg["seq"]: _seg_label(seg) for seg in (getattr(after, "segments", None) or [])}
        yours = _and_list([labels.get(seq, "") for seq in to_self])
        theirs = _and_list([labels.get(seq, "") for seq in to_company])
        said = []
        if yours:
            said.append(f"you now book {yours} yourself")
        if theirs:
            said.append(f"the company now books {theirs}")
        what = _and_list(said)
        if under_way and to_self:
            from app.services.self_booked_travel_service import upload_link

            await create_notification(
                user_id=req.employee_user_id,
                title=f"{ref}: some legs are now yours to book",
                body=f"IT Admin changed who books {ref}: {what}. Book your legs, then upload their tickets "
                f"here. It stays approved.{also} Reason: {reason}",
                link=upload_link(req.id),
                category="ACTION_REQUIRED",
                db=db,
                send_email=False,
            )
            return
        when = "" if under_way else " once it's approved"
        await create_notification(
            user_id=req.employee_user_id,
            title=f"IT Admin changed your travel request {ref}",
            body=f"IT Admin changed who books {ref}{when}: {what}.{also} Reason: {reason}",
            link="/travel-requests",
            category="CLAIM_UPDATE",
            db=db,
            send_email=False,
        )
        return
    if switch == TO_SELF and under_way:
        from app.services.self_booked_travel_service import upload_link

        await create_notification(
            user_id=req.employee_user_id,
            title=f"{ref} is now yours to book",
            body=f"IT Admin changed {ref} to self booking: book your tickets yourself, then upload them "
            f"here. It stays approved.{also} Reason: {reason}",
            link=upload_link(req.id),
            category="ACTION_REQUIRED",
            db=db,
            send_email=False,
        )
        return
    if switch == TO_COMPANY and under_way:
        await create_notification(
            user_id=req.employee_user_id,
            title=f"{ref} is now booked by the company",
            body=f"IT Admin changed {ref} to corporate booking: the company books your tickets now, so you "
            f"don't need to book or upload them. It stays approved.{also} Reason: {reason}",
            link="/travel-requests",
            category="CLAIM_UPDATE",
            db=db,
            send_email=False,
        )
        return
    extra = {
        TO_SELF: " It's now self booking: once it's approved, you book and upload your tickets.",
        TO_COMPANY: " It's now corporate booking: once it's approved, the company books your tickets.",
    }.get(switch, "")
    await create_notification(
        user_id=req.employee_user_id,
        title=f"IT Admin changed your travel request {ref}",
        body=f"Changed: {changes_text(changes)}.{extra} Reason: {reason}",
        link="/travel-requests",
        category="CLAIM_UPDATE",
        db=db,
        send_email=False,
    )


async def travel_edit_form(request_id: int, actor_id: int, db: AsyncSession) -> dict:
    """What the IT admin's edit form starts from: the request as it is, which legs are booked
    (locked), whether it may switch to self booking, the agents it's with, and its earlier edits
    in full."""
    from app.services.travel_request_service import AGENT_NAMES, _segments_for_request

    req = check_travel_editable(await load_travel_request(request_id, db), actor_id)
    await check_no_open_change(req, db)
    owner = await db.get(User, req.employee_user_id)
    # The form numbers the legs 1..N in travel order (plan_travel_edit maps them back to the trip's
    # own leg numbers, which can have gaps).
    segments = _segments_for_request(req)
    position = {s["seq"]: n for n, s in enumerate(segments, start=1)}
    ticketed = sorted(position[t.leg_sequence] for t in req.tickets or [] if t.leg_sequence in position)
    multi = req.trip_type == TripType.MULTI_CITY.value
    legs = sorted(req.legs or [], key=lambda leg: position.get(leg.leg_sequence, 999))
    picks = []
    for pick in req.leg_picks or []:
        if isinstance(pick, dict) and pick.get("seq") in position:
            picks.append({**pick, "seq": position[pick["seq"]]})
    return {
        "id": req.id,
        "reference": travel_reference(req),
        "status": req.status,
        "employee_name": (owner.full_name or owner.email) if owner else None,
        "trip_type": req.trip_type,
        "travel_mode": req.travel_mode,
        "from_city": req.from_city,
        "to_city": req.to_city,
        "travel_date": req.travel_date,
        "return_date": req.return_date,
        "legs": [
            {
                "leg_sequence": position.get(leg.leg_sequence),
                "travel_mode": leg.travel_mode,
                "from_city": leg.from_city,
                "to_city": leg.to_city,
                "travel_date": leg.travel_date,
                "preferred_time": leg.preferred_time,
            }
            for leg in legs
        ]
        if multi
        else [],
        "segments": [
            {
                **{k: s[k] for k in ("label", "mode", "from_city", "to_city", "travel_date", "booked_by")},
                "seq": position[s["seq"]],
            }
            for s in segments
        ],
        "leg_picks": picks,
        "purpose": req.purpose,
        "travel_type": req.travel_type,
        "project_code": req.project_code,
        "notes": req.notes,
        "id_name": req.id_name,
        "id_type": req.id_type,
        "meal_preference": req.meal_preference,
        "passport_number": req.passport_number,
        "passport_expiry": req.passport_expiry,
        "booked_by": req.booked_by or "COMPANY",
        # Who books each leg, by its place in the form.
        "leg_booking": [{"seq": position[s["seq"]], "booked_by": s["booked_by"]} for s in segments],
        "booked_legs": ticketed,
        # Company <-> self booking, either way, for every leg not booked yet (the whole trip while
        # nothing is booked).
        "can_switch_booking": not ticketed,
        "with_agents": [AGENT_NAMES.get(link.mode, "travel agent") for link in req.live_agent_links],
        "edits": await admin_history(TRAVEL, req.id, db),
    }


# ------------------------------------------------------------------ the agents' and admins' links


def _seg_label(segment: dict) -> str:
    from app.services.travel_request_service import leg_label

    return leg_label(segment.get("from_city"), segment.get("to_city"), segment.get("travel_date"))


def _switch_change(change: dict, switched: bool, switched_legs: set[str] | None = None) -> bool:
    """Who books the trip (or a leg of it), and the choices of travel a switch dropped or asked for
    — on every leg when the whole trip switched, else on the legs switched (`switched_legs`: their
    numbers, as text)."""
    field = str(change.get("field") or "")
    if field == "booked_by" or field.endswith("_booked_by"):
        return True
    if not field.startswith("pick_"):
        return False
    return switched or field.removeprefix("pick_") in (switched_legs or set())


def _switched_legs(changes: list[dict]) -> set[str]:
    """The legs an edit switched between company and self booking ("leg_7_booked_by" → "7")."""
    out = set()
    for c in changes or []:
        field = str(c.get("field") or "")
        if field.startswith("leg_") and field.endswith("_booked_by"):
            out.add(field[len("leg_") : -len("_booked_by")])
    return out


async def trip_changes(request_id: int, db: AsyncSession, *, agent_mode: str | None = None) -> list[dict]:
    """The changes IT admins made to a trip, newest first, for the travel agent's link (only theirs:
    changes_for_agent) and the admins' links (agent_mode None: all of them). A switch between
    company and self booking is never listed on an agent's link (the user, 08/12/2026): a cancelled
    link only says the booking is no longer valid, and a fresh one is just the trip as it is now."""
    out = []
    for edit in reversed(await edits_for(TRAVEL, request_id, db)):
        if agent_mode:
            switched = bool(edit.switched_to_self or edit.switched_to_company)
            legs = _switched_legs(edit.changes)
            changes = [
                c for c in changes_for_agent(edit.changes, agent_mode) if not _switch_change(c, switched, legs)
            ]
            if not changes:
                continue
            out.append(
                {
                    "changed_at": edit.created_at,
                    "switched_to_self": False,
                    "switched_to_company": False,
                    "changes": [{k: c.get(k) for k in ("label", "before", "after")} for c in changes],
                }
            )
            continue
        changes = list(edit.changes or [])
        if not changes and not edit.switched_to_self and not edit.switched_to_company:
            continue
        out.append(
            {
                "changed_at": edit.created_at,
                "switched_to_self": bool(edit.switched_to_self),
                "switched_to_company": bool(edit.switched_to_company),
                "changes": [{k: c.get(k) for k in ("label", "before", "after")} for c in changes],
            }
        )
    return out


async def switched_to_self_at(request_id: int, db: AsyncSession):
    for edit in reversed(await edits_for(TRAVEL, request_id, db)):
        if edit.switched_to_self:
            return edit.created_at
    return None


def _traveller_name(owner) -> str:
    return ((owner.full_name or owner.email) if owner else None) or "the traveller"


def booking_invalid_notice(owner, req) -> str:
    """What a travel agent's cancelled link says (travel_request_service.link_cancelled) — only
    that, not why or what changed (the user, 08/12/2026: "we don't need to tell the agents so much")."""
    return (
        f"The booking for {_traveller_name(owner)} ({travel_reference(req)}) is no longer valid. "
        "Please don't book any tickets for it."
    )


def admin_switch_notice(owner) -> str:
    """What the admins' link says of a trip switched to self booking."""
    name = _traveller_name(owner)
    return (
        f"This trip has been changed to self booking: {name} is booking their own tickets, so the "
        "travel agent's booking is no longer valid and there's nothing more to book here."
    )


# ================================================================== claims

# The bill fields an IT admin may correct (as on the employee's bill review; the amount is the
# rupee total — grand_total, or grand_total_inr_estimate on a foreign bill).
BILL_FIELD_LABELS = {
    "vendor_name": "Vendor",
    "invoice_number": "Invoice number",
    "invoice_date": "Invoice date",
    "grand_total": "Total",
    "grand_total_inr_estimate": "Rupee amount",
    "nights": "Nights",
}
CLAIM_DETAIL_LABELS = {
    "trip_purpose": "Trip purpose",
    "travel_type": "Travel type",
    "project_code": "Project code",
    "office_location": "Office location",
    "from_city": "From city",
    "destination_city": "Destination city",
    "departure_date": "Departure date",
    "return_date": "Return date",
    "description": "Purpose",
    "remarks": "Remarks",
}


def _field_value(field: InvoiceField | None) -> str | None:
    if field is None:
        return None
    raw = field.final_value if field.final_value not in (None, "") else field.original_value
    return None if raw is None else str(raw)


def _is_foreign(fields: dict) -> bool:
    from app.services.reimbursement_service import _is_non_inr_currency

    return _is_non_inr_currency(_field_value(fields.get("currency")) or "")


def _bill_amount_key(fields: dict) -> str:
    return "grand_total_inr_estimate" if _is_foreign(fields) else "grand_total"


async def _bill_bundle(invoice_ids: list[int], db: AsyncSession) -> dict[int, dict]:
    """Each bill with its reviewed fields and line items."""
    if not invoice_ids:
        return {}
    invoices = {i.id: i for i in (await db.execute(select(Invoice).where(Invoice.id.in_(invoice_ids)))).scalars()}
    fields: dict[int, dict] = {iid: {} for iid in invoice_ids}
    for f in (await db.execute(select(InvoiceField).where(InvoiceField.invoice_id.in_(invoice_ids)))).scalars():
        fields.setdefault(f.invoice_id, {})[f.field_key] = f
    lines: dict[int, list] = {iid: [] for iid in invoice_ids}
    for line in (
        await db.execute(
            select(InvoiceLineItem).where(InvoiceLineItem.invoice_id.in_(invoice_ids)).order_by(InvoiceLineItem.id)
        )
    ).scalars():
        lines.setdefault(line.invoice_id, []).append(line)
    return {
        iid: {"invoice": invoices[iid], "fields": fields.get(iid, {}), "lines": lines.get(iid, [])}
        for iid in invoice_ids
        if iid in invoices
    }


def _bill_name(invoice: Invoice) -> str:
    return invoice.original_filename or f"Bill {invoice.id}"


def _claim_snapshot(
    claim: ClaimDraft, bills: dict[int, dict], invoice_ids: list[int], trip_label: str | None, total: Decimal | None
) -> list[dict]:
    cat = claim.reimbursement_category
    out = []
    if cat == ReimbursementCategory.TRAVEL:
        for key in (
            "trip_purpose",
            "travel_type",
            "project_code",
            "office_location",
            "from_city",
            "destination_city",
            "departure_date",
            "return_date",
        ):
            value = getattr(claim, key)
            if key == "travel_type":
                value = TRAVEL_TYPE_LABELS.get(value, value)
            out.append(entry(key, CLAIM_DETAIL_LABELS[key], value))
        out.append(entry("trip", "Linked trip", trip_label))
    elif cat == ReimbursementCategory.GENERAL:
        out += [entry("description", "Purpose", claim.description), entry("remarks", "Remarks", claim.remarks)]
    out.append(entry("bills", "Bills", ", ".join(_bill_name(bills[i]["invoice"]) for i in invoice_ids if i in bills)))
    for iid in invoice_ids:
        bill = bills.get(iid)
        if bill is None:
            continue
        name = _bill_name(bill["invoice"])
        for key, label in BILL_FIELD_LABELS.items():
            if key not in bill["fields"] and key not in ("vendor_name", "invoice_number", "invoice_date"):
                continue
            value = _field_value(bill["fields"].get(key))
            if key == "invoice_date" and value:
                try:
                    value = date.fromisoformat(value[:10])
                except ValueError:
                    pass
            elif key in ("grand_total", "grand_total_inr_estimate") and value:
                value = _bill_amount_shown(value, key, bill["fields"])
            out.append(entry(f"bill_{iid}_{key}", f"{name}: {label}", value))
        for n, line in enumerate(bill["lines"], start=1):
            out.append(entry(f"bill_{iid}_line_{line.id}", f"{name}: item {n} category", line.category_name))
    out.append(entry("total_claimed", "Total claimed", total))
    return out


def _trips_label(trips: list[TravelTrip]) -> str | None:
    """A claim's trip as one line: the travel request it was booked from (or the booking), where it
    went and when — "TR-0012 · Delhi → Goa → Delhi · 04/12/2026 – 07/12/2026"."""
    trips = sorted((t for t in trips if t is not None), key=lambda t: (t.travel_date, t.id))
    if not trips:
        return None
    first = trips[0]
    name = (
        trip_ref(first.travel_request_id, getattr(first, "travel_request_reference", None))
        if first.travel_request_id
        else (first.reference_id or f"Trip {first.id}")
    )
    stops = [first.from_city or "—", *[t.to_city or "—" for t in trips]]
    start, end = trips[0].travel_date, trips[-1].travel_date
    when = format_date(start) if start == end else f"{format_date(start)} – {format_date(end)}"
    return " · ".join(x for x in (name, " → ".join(stops), when) if x)


async def _trip_label(trip_ids: list[int], db: AsyncSession) -> str | None:
    if not trip_ids:
        return None
    rows = (await db.execute(select(TravelTrip).where(TravelTrip.id.in_(trip_ids)))).scalars().all()
    return _trips_label(list(rows))


async def _claim_links(claim_id: int, db: AsyncSession) -> tuple[list[int], list[int]]:
    invoice_ids = list(
        (
            await db.execute(
                select(ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id == claim_id).order_by(ClaimInvoice.id)
            )
        ).scalars()
    )
    trip_ids = list(
        (
            await db.execute(select(ClaimTrip.trip_id).where(ClaimTrip.claim_id == claim_id).order_by(ClaimTrip.id))
        ).scalars()
    )
    return invoice_ids, trip_ids


def _total(claim: ClaimDraft) -> Decimal | None:
    try:
        return Decimal(str((claim.compliance_report or {}).get("total_claimed"))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return None


async def _categories_for(claim: ClaimDraft, db: AsyncSession) -> list[ExpenseCategory]:
    """The expense categories a bill line can be put under: the active ones of the policy version in
    effect for the claim's trip (today's for a claim without one)."""
    from app.core.timezone import today_ist
    from app.services.policy_engine import get_active_policy_version

    when = claim.departure_date or today_ist()
    try:
        version = await get_active_policy_version(when, db)
    except HTTPException:
        version = await get_active_policy_version(today_ist(), db)
    return list(
        (
            await db.execute(
                select(ExpenseCategory)
                .where(ExpenseCategory.is_active.is_(True), ExpenseCategory.policy_version_id == version.id)
                .order_by(ExpenseCategory.name)
            )
        ).scalars()
    )


def _bill_amount_shown(value: str, key: str, fields: dict):
    """A bill's total the same way before and after an edit ("55224" and "55224.00" are one
    amount): rupees as ₹, a foreign bill's own total in its currency."""
    try:
        amount = Decimal(value.replace(",", "").replace("₹", "").strip())
    except InvalidOperation:
        return value
    if not amount.is_finite():
        return value
    if key == "grand_total" and _is_foreign(fields):
        currency = (_field_value(fields.get("currency")) or "").strip().upper()
        return f"{currency} {amount:,.2f}".strip()
    return amount


def _clean_bill_value(key: str, value) -> str | None:
    text = " ".join(str(value).split()) if value is not None else ""
    if key in ("grand_total", "grand_total_inr_estimate"):
        if not text:
            raise HTTPException(status_code=422, detail=f"{BILL_FIELD_LABELS[key]} can't be empty")
        try:
            amount = Decimal(text.replace(",", "").replace("₹", ""))
        except InvalidOperation:
            raise HTTPException(status_code=422, detail=f"{BILL_FIELD_LABELS[key]} must be a number") from None
        if not amount.is_finite() or amount <= 0:
            raise HTTPException(status_code=422, detail=f"{BILL_FIELD_LABELS[key]} must be greater than zero")
        return str(amount.quantize(Decimal("0.01")))
    if key == "invoice_date":
        if not text:
            raise HTTPException(status_code=422, detail="The invoice date can't be empty")
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            raise HTTPException(status_code=422, detail="Invoice date must be a real date") from None
    if key == "nights":
        if not text:
            return None
        if not text.isdigit():
            raise HTTPException(status_code=422, detail="Nights must be a whole number")
        return str(int(text))
    if key == "vendor_name" and not text:
        raise HTTPException(status_code=422, detail="The vendor can't be empty")
    if len(text) > 255:
        raise HTTPException(status_code=422, detail=f"{BILL_FIELD_LABELS[key]} is too long")
    return text or None


async def load_claim(claim_id: int, db: AsyncSession) -> ClaimDraft | None:
    return await db.get(ClaimDraft, claim_id, populate_existing=True)


async def edit_claim(*, claim_id: int, data, reason: str, proof: dict | None, actor_id: int, db: AsyncSession) -> dict:
    """Applies an IT admin's corrections to a claim (its details, its bills and their amounts, and
    which expense category each bill line falls under), works its expenses and totals out again,
    and records the edit. Its status, approval steps and exceptions stay as they are."""
    from app.services.reimbursement_service import (
        MAX_INVOICES_PER_CLAIM,
        _now,
        _rebuild_claim_expenses,
        _rescale_line_items_to_total,
        assert_invoices_eligible_for_claim,
        assert_one_trip_per_claim,
        assert_trips_claimable,
        claim_vehicle_trips,
        clean_general_details,
        resolve_city_group,
        user_may_attach_trip_to_claim,
    )

    reason = clean_reason(reason)
    claim = check_claim_editable(await load_claim(claim_id, db), actor_id)
    employee = await db.get(User, claim.employee_user_id)
    if employee is None:
        raise HTTPException(status_code=404, detail="The claim's employee no longer exists")
    category = claim.reimbursement_category

    old_invoice_ids, old_trip_ids = await _claim_links(claim.id, db)
    invoice_ids = list(dict.fromkeys(int(i) for i in (data.invoice_ids or [])))
    # A travel claim may have only trips without a bill (they stay as the employee entered them).
    if not invoice_ids and not await claim_vehicle_trips(claim.id, db):
        raise HTTPException(status_code=422, detail="A claim needs at least one bill")
    if len(invoice_ids) > MAX_INVOICES_PER_CLAIM:
        raise HTTPException(status_code=422, detail=f"A claim can include at most {MAX_INVOICES_PER_CLAIM} bills")
    added = [i for i in invoice_ids if i not in old_invoice_ids]
    if added:
        await assert_invoices_eligible_for_claim(
            added, claim.employee_user_id, db, exclude_claim_id=claim.id, claim_category=category
        )

    bills_before = await _bill_bundle(list(dict.fromkeys([*old_invoice_ids, *invoice_ids])), db)
    before = _claim_snapshot(
        claim,
        bills_before,
        old_invoice_ids,
        await _trip_label(old_trip_ids, db),
        _total(claim),
    )

    # --- the claim's own details
    trip_ids = old_trip_ids
    if category == ReimbursementCategory.TRAVEL:
        trip_ids = list(dict.fromkeys(int(t) for t in (data.trip_ids or [])))
        if sorted(trip_ids) != sorted(old_trip_ids):
            await assert_trips_claimable(trip_ids, claim.id, db)
            await assert_one_trip_per_claim(trip_ids, db)
            for trip_id in trip_ids:
                trip = await db.get(TravelTrip, trip_id)
                if trip is None:
                    raise HTTPException(status_code=404, detail="That trip wasn't found")
                if not user_may_attach_trip_to_claim(trip, employee):
                    raise HTTPException(status_code=403, detail="That trip isn't the employee's")
        purpose = await _clean_option(
            TravelOptionType.TRIP_PURPOSE, data.trip_purpose, claim.trip_purpose, "Trip purpose", db
        )
        travel_type = _mode(data.travel_type) or "NON_PROJECT"
        if travel_type not in TRAVEL_TYPE_LABELS:
            raise HTTPException(status_code=422, detail="Invalid travel_type")
        project = None
        if travel_type == TravelRequestTravelType.PROJECT.value:
            project = await _clean_option(
                TravelOptionType.PROJECT_CODE, data.project_code, claim.project_code, "Project code", db
            )
        details = {
            "trip_purpose": purpose,
            "travel_type": travel_type,
            "project_code": project,
            "office_location": " ".join((data.office_location or "").split()) or None,
            "from_city": " ".join((data.from_city or "").split()) or None,
            "destination_city": " ".join((data.destination_city or "").split()) or None,
            "departure_date": data.departure_date,
            "return_date": data.return_date,
        }
        missing = [
            CLAIM_DETAIL_LABELS[k]
            for k in ("office_location", "from_city", "destination_city", "departure_date", "return_date")
            if not details[k]
        ]
        if missing:
            raise HTTPException(status_code=422, detail=f"Fill in the trip details: {', '.join(missing)}")
        if details["return_date"] < details["departure_date"]:
            raise HTTPException(status_code=422, detail="Return date must be on or after the departure date")
        city_moved = (details["destination_city"], details["departure_date"]) != (
            claim.destination_city,
            claim.departure_date,
        )
        for key, value in details.items():
            setattr(claim, key, value)
        if city_moved:
            claim.destination_city_group = await resolve_city_group(
                details["destination_city"], details["departure_date"], db
            )
    elif category == ReimbursementCategory.GENERAL:
        claim.description, claim.remarks = clean_general_details(data.description or "", data.remarks or "")

    # --- the bills' corrections
    bills = await _bill_bundle(invoice_ids, db)
    allowed_categories = {c.id: c for c in await _categories_for(claim, db)}
    for bill_edit in data.invoices or []:
        bill = bills.get(int(bill_edit.invoice_id))
        if bill is None:
            raise HTTPException(status_code=422, detail="Only a bill on the claim can be corrected")
        invoice, fields = bill["invoice"], bill["fields"]
        amount_key = _bill_amount_key(fields)
        changed_amount = False
        for key, raw in (bill_edit.fields or {}).items():
            if key not in BILL_FIELD_LABELS:
                raise HTTPException(status_code=422, detail=f"{key} can't be edited here")
            if key in ("grand_total", "grand_total_inr_estimate") and key != amount_key:
                continue  # a foreign bill's amount is its rupee amount, an Indian one's its total
            value = _clean_bill_value(key, raw)
            if value == _field_value(fields.get(key)):
                continue
            field = fields.get(key)
            if field is None:
                field = InvoiceField(
                    invoice_id=invoice.id, field_key=key, original_value=None, confidence=Decimal("0.00")
                )
                db.add(field)
                fields[key] = field
            field.final_value = value
            field.confirmed_at = _now()
            field.confirmed_by = actor_id
            changed_amount = changed_amount or key == amount_key
        if changed_amount:
            await _rescale_line_items_to_total(invoice.id, fields, db)
        lines = {line.id: line for line in bill["lines"]}
        for line_id, category_id in (bill_edit.line_categories or {}).items():
            line = lines.get(int(line_id))
            if line is None:
                raise HTTPException(status_code=422, detail="That item isn't on this bill")
            if category_id is None or int(category_id) == (line.category_id or 0):
                continue
            chosen = allowed_categories.get(int(category_id))
            if chosen is None:
                raise HTTPException(status_code=422, detail="Choose one of the expense categories in the policy")
            line.category_id, line.category_name = chosen.id, chosen.name
    await db.flush()

    # --- which bills and trip are on it, and its expenses and totals again
    await db.execute(delete(ClaimInvoice).where(ClaimInvoice.claim_id == claim.id))
    for invoice_id in invoice_ids:
        db.add(ClaimInvoice(claim_id=claim.id, invoice_id=invoice_id))
    if category == ReimbursementCategory.TRAVEL and sorted(trip_ids) != sorted(old_trip_ids):
        await db.execute(delete(ClaimTrip).where(ClaimTrip.claim_id == claim.id))
        for trip_id in trip_ids:
            db.add(ClaimTrip(claim_id=claim.id, trip_id=trip_id))
    await db.flush()
    expenses = await _rebuild_claim_expenses(claim, invoice_ids, db)
    total = sum((Decimal(str(e.amount or 0)) for e in expenses), Decimal("0"))
    if total <= 0:
        raise HTTPException(status_code=422, detail="The bills on this claim would add up to ₹0")

    approved_before = claim.approved_amount
    try:
        net = Decimal(str((claim.compliance_report or {}).get("net_payable"))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        net = total
    # An approver's lowered amount can't be more than the claim now asks for.
    if claim.approved_amount is not None and claim.approved_amount > net:
        claim.approved_amount = max(net, Decimal("0.00"))

    bills_after = await _bill_bundle(invoice_ids, db)
    after = _claim_snapshot(claim, bills_after, invoice_ids, await _trip_label(trip_ids, db), _total(claim))
    if claim.approved_amount != approved_before:
        before.append(entry("approved_amount", "Approved amount", approved_before))
        after.append(entry("approved_amount", "Approved amount", claim.approved_amount))
    changes = diff(before, after)
    # Removed bills' own fields aren't changes to the claim — "Bills" already says they went.
    changes = [c for c in changes if not (c["after"] is None and _removed_bill_field(c["field"], invoice_ids))]
    if not changes:
        await db.rollback()
        raise HTTPException(status_code=422, detail="Nothing was changed")

    proof_path = await _save_proof(CLAIM, claim.id, proof)
    try:
        edit = await _record(
            entity_type=CLAIM,
            entity_id=claim.id,
            audit_entity_type="claim_draft",
            actor_id=actor_id,
            reason=reason,
            changes=changes,
            proof=proof,
            proof_path=proof_path,
            db=db,
        )
        ref = claim_reference(claim)
        await create_notification(
            user_id=claim.employee_user_id,
            title=f"IT Admin changed your claim {ref}",
            body=f"Changed: {changes_text(changes)}. Reason: {reason}",
            link=f"/claims/{claim.id}",
            category="CLAIM_UPDATE",
            db=db,
            send_email=False,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        if proof_path:
            await delete_files([proof_path])
        raise
    return {"edit_id": edit.id, "changes": changes}


def _removed_bill_field(field: str, invoice_ids: list[int]) -> bool:
    match = re.match(r"^bill_(\d+)_", field)
    return bool(match) and int(match.group(1)) not in invoice_ids


async def claim_edit_form(claim_id: int, actor_id: int, db: AsyncSession) -> dict:
    """What the IT admin's claim edit form starts from: the claim's details, each bill with the
    fields that can be corrected and its lines' categories, the employee's other bills that could be
    added, their trips that could be linked, the expense categories, and the earlier edits."""
    from app.models.reimbursement import InvoiceStatus
    from app.schemas.reimbursement import VehicleTripOut
    from app.services.reimbursement_service import claim_vehicle_trips

    claim = check_claim_editable(await load_claim(claim_id, db), actor_id)
    employee = await db.get(User, claim.employee_user_id)
    invoice_ids, trip_ids = await _claim_links(claim.id, db)
    bills = await _bill_bundle(invoice_ids, db)
    # Trips without a bill: shown, not edited here; they count toward the total.
    vehicle_trips = [
        VehicleTripOut.model_validate(t).model_dump(mode="json") for t in await claim_vehicle_trips(claim.id, db)
    ]

    def bill_out(bill: dict) -> dict:
        invoice, fields = bill["invoice"], bill["fields"]
        amount_key = _bill_amount_key(fields)
        return {
            "id": invoice.id,
            "filename": _bill_name(invoice),
            "content_type": invoice.content_type,
            "currency": _field_value(fields.get("currency")) or "INR",
            "amount_key": amount_key,
            "fields": {
                key: _field_value(fields.get(key))
                for key in ("vendor_name", "invoice_number", "invoice_date", amount_key, "nights")
            },
            "has_nights": "nights" in fields,
            "lines": [
                {
                    "id": line.id,
                    "description": line.description,
                    "amount": line.total_amount,
                    "category_id": line.category_id,
                    "category_name": line.category_name,
                }
                for line in bill["lines"]
            ],
        }

    # Bills the employee could still put on a claim: reviewed, of this claim's type, not on any claim.
    on_claims = set(
        (
            await db.execute(select(ClaimInvoice.invoice_id).join(ClaimDraft, ClaimDraft.id == ClaimInvoice.claim_id))
        ).scalars()
    )
    spare_rows = (
        (
            await db.execute(
                select(Invoice)
                .where(
                    Invoice.uploader_user_id == claim.employee_user_id,
                    Invoice.status == InvoiceStatus.REVIEWED,
                    Invoice.reimbursement_category == claim.reimbursement_category,
                )
                .order_by(Invoice.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    spare_ids = [
        i.id
        for i in spare_rows
        if i.id not in on_claims and not (i.duplicate_invoice_id and not i.duplicate_acknowledged)
    ]
    spare = [bill_out(b) for b in (await _bill_bundle(spare_ids[:50], db)).values()]

    # The employee's trips it could be linked to instead: every leg booked from one travel request
    # goes together (one trip per claim); a booking made without a request is a trip of its own.
    trips = []
    if claim.reimbursement_category == ReimbursementCategory.TRAVEL and employee is not None:
        mine = TravelTrip.employee_user_id == employee.id
        if employee.employee_id:
            mine = or_(
                mine,
                and_(
                    TravelTrip.booked_by_travel_desk.is_(True),
                    TravelTrip.assigned_to_employee_id == employee.employee_id,
                ),
            )
        rows = (
            (await db.execute(select(TravelTrip).where(mine, TravelTrip.status != TripStatus.CANCELLED)))
            .scalars()
            .all()
        )
        groups: dict[str, list[TravelTrip]] = {}
        for trip in rows:
            key = f"tr-{trip.travel_request_id}" if trip.travel_request_id else f"trip-{trip.id}"
            groups.setdefault(key, []).append(trip)
        current = set(trip_ids)
        for key, group in groups.items():
            ids = sorted(t.id for t in group)
            trips.append(
                {
                    "key": key,
                    "label": _trips_label(group),
                    "trip_ids": ids,
                    "start": min(t.travel_date for t in group),
                    "linked": bool(current & set(ids)),
                }
            )
        trips.sort(key=lambda t: (not t["linked"], -t["start"].toordinal()))

    return {
        "id": claim.id,
        "reference": claim_reference(claim),
        "status": claim.status.value,
        "category": claim.reimbursement_category.value,
        "employee_name": (employee.full_name or employee.email) if employee else None,
        "details": {
            "trip_purpose": claim.trip_purpose,
            "travel_type": claim.travel_type,
            "project_code": claim.project_code,
            "office_location": claim.office_location,
            "from_city": claim.from_city,
            "destination_city": claim.destination_city,
            "departure_date": claim.departure_date,
            "return_date": claim.return_date,
            "description": claim.description,
            "remarks": claim.remarks,
        },
        "trip_ids": trip_ids,
        "trips": trips,
        "bills": [bill_out(bills[i]) for i in invoice_ids if i in bills],
        "vehicle_trips": vehicle_trips,
        "spare_bills": spare,
        "categories": [{"id": c.id, "name": c.name} for c in await _categories_for(claim, db)],
        "total_claimed": _total(claim),
        "approved_amount": claim.approved_amount,
        "edits": await admin_history(CLAIM, claim.id, db),
    }
