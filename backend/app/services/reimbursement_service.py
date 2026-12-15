import asyncio
import hashlib
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.config import settings
from app.core.policy_defaults import (
    CATEGORY_CONVEYANCE,
    CATEGORY_DAY_VISIT,
    CONVEYANCE_MODES,
    EXPENSE_CATEGORIES,
    MODE_AUTO,
    MODE_PERSONAL_VEHICLE,
    MODE_PUBLIC_TRANSPORT,
    MODE_RIDE_ECONOMY,
)
from app.core.references import trip_ref
from app.core.timezone import format_date, now_ist, today_ist
from app.models.auth import User
from app.models.claim_workflow import NotificationCategory
from app.models.employee import Employee
from app.models.expense_category import ExpenseCategory
from app.models.policy import AirEligibility, ExpenseLimit, ImpactLevel
from app.models.reimbursement import (
    OWN_VEHICLES,
    VEHICLE_AUTO,
    VEHICLE_CAB,
    VEHICLE_FOUR_WHEELER,
    VEHICLE_PUBLIC_TRANSPORT,
    VEHICLE_TWO_WHEELER,
    ClaimDraft,
    ClaimExpense,
    ClaimInvoice,
    ClaimStatus,
    ClaimTrip,
    ClaimVehicleTrip,
    GstinValidationCache,
    GstinValidationStatus,
    Invoice,
    InvoiceField,
    InvoiceLineItem,
    InvoiceStatus,
    ReimbursementCategory,
)
from app.models.travel_booking import TravelMode, TravelTrip, TripStatus
from app.models.travel_request import TravelOptionType, TravelRequest, TravelRequestTravelType
from app.schemas.reimbursement import ClaimDraftIn, InvoiceFieldsUpdateRequest, VehicleTripIn
from app.services.budget_alert_service import check_and_notify_budget_threshold
from app.services.claim_submission_rules import (
    CLAIM_ARCHIVED,
    CLAIM_LATE,
    CLAIM_ON_TIME,
    claim_lateness,
    claim_windows,
)
from app.services.expense_category_service import check_blacklist
from app.services.expense_classifier import OTHER_CATEGORIES, classify_line, conveyance_mode_of, is_truthy
from app.services.invoice_gemini_extraction import extract_invoice_with_gemini_sync
from app.services.notification_service import create_notification
from app.services.policy_engine import (
    check_cap,
    get_active_policy_version,
    get_expense_limits,
    policy_level,
    resolve_city_group,
)
from app.services.workflow_service import (
    CLAIM_EXCEPTION_REASON_MIN_CHARS,
    EXCEPTION_SUBMISSION_BLOCK,
    assert_user_can_view_claim_workflow,
    cancel_pending_claim_exceptions,
    claim_exception_request_awaiting_resubmit,
    close_claim_exception_request,
    exception_submission_mode,
    get_workflow_config,
    init_claim_approval_chain,
    init_claim_exception_route,
    is_exception_enabled,
    plan_claim_exception_resume,
    raise_claim_exception_request,
    resume_claim_exception_request,
)

logger = logging.getLogger(__name__)

MAX_INVOICE_SIZE_BYTES = 10 * 1024 * 1024
MAX_INVOICES_PER_CLAIM = 50

# What review asks for (since 10/12/2026): the bill's total — and on a foreign bill, the rupee
# amount being claimed — plus its expense category (each line's, see _apply_line_categories); on
# a travel bill for hotel room rent its nights (_asks_nights); and under Others, remarks saying
# what it was for (_needs_remarks). Every other value read off the bill (vendor, date, GSTINs,
# taxes, …) is optional: it can be corrected but never holds the review back. Must match
# frontend's InvoiceReview.jsx (REQUIRED_FIELD_KEYS, asksNights, remarksRequired), or review can
# look complete in the UI while the backend still refuses to mark it REVIEWED.
REQUIRED_INVOICE_FIELD_KEYS = {"grand_total", "grand_total_inr_estimate"}
# Bill fields no longer asked for (03/12/2026: "Tatkal ticket" removed from review). New bills don't
# get them; on bills that already have one it's not shown and never holds the review back. A
# tatkal already confirmed on an older bill still counts where claims check for it.
RETIRED_INVOICE_FIELD_KEYS = {"is_tatkal"}
GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

# A claim in any of these states moves its invoices to the Archived Invoices view
# (app/api/v1/invoices.py), off the Upload Invoices page and out of its 50-invoice count.
# Until then — submitted, in exception review, in approval, approved — they stay on the Upload
# Invoices page under "On a claim", so the employee can follow them until they're paid.
INVOICE_ARCHIVING_CLAIM_STATUSES = {
    ClaimStatus.PAID,
    ClaimStatus.REJECTED,
}

# A claim in any of these states blocks further edits to its invoices' extracted fields
# (below), so a receipt that's already been submitted can't quietly change
# afterwards. Every post-submit status belongs here. Only DRAFT and SENT_BACK leave them editable.
INVOICE_LOCKING_CLAIM_STATUSES = {
    ClaimStatus.SUBMITTED,
    ClaimStatus.PENDING_EXCEPTION,
    ClaimStatus.ON_HOLD,
    ClaimStatus.IN_APPROVAL,
    ClaimStatus.READY_FOR_PAYMENT,
    ClaimStatus.PAID,
    ClaimStatus.REJECTED,
}


async def get_invoice_claim_link(
    invoice_id: int, db: AsyncSession
) -> tuple[int | None, str | None, ClaimStatus | None]:
    """The single most relevant claim link for an invoice: its current non-rejected
    claim if one holds it, otherwise its most recent rejected one, otherwise none."""
    rows = (
        await db.execute(
            select(ClaimInvoice.claim_id, ClaimDraft.claim_reference, ClaimDraft.status)
            .join(ClaimDraft, ClaimDraft.id == ClaimInvoice.claim_id)
            .where(ClaimInvoice.invoice_id == invoice_id)
            .order_by(ClaimInvoice.id.desc())
        )
    ).all()
    if not rows:
        return None, None, None
    non_rejected = next((row for row in rows if row[2] != ClaimStatus.REJECTED), None)
    chosen = non_rejected or rows[0]
    return chosen[0], chosen[1], chosen[2]


def _now() -> datetime:
    return now_ist()


def user_may_attach_trip_to_claim(trip: TravelTrip, user: User) -> bool:
    """Self-booked employee trip, or travel-desk trip assigned to this user's employee id."""
    if trip.employee_user_id == user.id:
        return True
    if (
        user.employee_id
        and trip.booked_by_travel_desk
        and trip.assigned_to_employee_id == user.employee_id
    ):
        return True
    return False


# What a bill really is (travel_booking_service._file_kind) -> the extension and type it's kept as.
_BILL_KINDS = {
    "pdf": (".pdf", "application/pdf"),
    "jpeg": (".jpg", "image/jpeg"),
    "png": (".png", "image/png"),
    "heic": (".heic", "image/heic"),
}


def _validate_upload(filename: str, content_type: str, content: bytes) -> tuple[str, str]:
    """A bill's (extension, content type), from what the file really is — a PDF, JPEG, PNG or HEIC
    up to 10 MB. Its bytes decide, never the name or the type the browser reports: browsers
    report these inconsistently ("image/jpg", "image/pjpeg", or nothing for a HEIC photo on
    Windows) and phones send photos without an extension, so neither may turn a real bill away."""
    from app.services.travel_booking_service import _file_kind

    if not content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The file is empty"
        )
    if len(content) > MAX_INVOICE_SIZE_BYTES:
        raise HTTPException(status_code=413, detail="The file is over 10 MB — make it smaller and upload it again")
    kind = _file_kind(content)
    if kind is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="This isn't a PDF, JPG, PNG or HEIC file — upload the bill as one of those",
        )
    return _BILL_KINDS[kind]


def _ensure_invoice_owner(invoice: Invoice | None, user_id: int) -> Invoice:
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    if invoice.uploader_user_id != user_id:
        raise HTTPException(status_code=403, detail="Not allowed to access this invoice")
    return invoice


@dataclass
class GstinValidationResult:
    cache: GstinValidationCache
    source: str
    is_pending: bool


def _parse_gstn_legal_name(data: Any) -> str | None:
    if isinstance(data, dict):
        for key in ("tradeNam", "tradNam", "lgnm", "legalName", "legal_name"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for nested in ("taxpayer", "result", "data", "response"):
            sub = data.get(nested)
            name = _parse_gstn_legal_name(sub)
            if name:
                return name
    return None


async def _fetch_gstin_live(gstin: str) -> dict[str, Any] | None:
    base = settings.gstn_public_api_base
    if not base:
        return None
    url = f"{base.rstrip('/')}/{gstin}"
    try:
        async with httpx.AsyncClient(timeout=settings.gstn_http_timeout_seconds) as client:
            response = await client.get(url)
    except (httpx.HTTPError, OSError):
        return None
    if response.status_code != 200:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    legal = _parse_gstn_legal_name(body)
    valid_flag = body.get("valid") if isinstance(body, dict) else None
    if isinstance(valid_flag, bool):
        valid = valid_flag
    elif isinstance(body, dict) and body.get("error_code"):
        valid = False
    else:
        valid = legal is not None
    return {"valid": valid, "legal_name": legal, "raw": body}


async def _fetch_fx_rate_to_inr(currency: str) -> Decimal | None:
    """Look up a real, current published exchange rate to convert a foreign-currency
    invoice total to INR — replaces asking Gemini to guess a rate from "general knowledge,"
    which is frequently stale or simply wrong since the model has no live market data.
    Returns None on any failure (unsupported currency, network error, bad response) so the
    caller can fall back to Gemini's own estimate rather than risk a confidently-wrong
    number with no signal that it's unreliable."""
    base = settings.fx_rate_api_base
    token = currency.strip().upper()
    if not base or not token or token in _INR_CURRENCY_TOKENS:
        return None
    url = f"{base.rstrip('/')}/{token}"
    try:
        async with httpx.AsyncClient(timeout=settings.fx_http_timeout_seconds) as client:
            response = await client.get(url)
    except (httpx.HTTPError, OSError):
        return None
    if response.status_code != 200:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("result") != "success":
        return None
    rate = (body.get("rates") or {}).get("INR")
    if rate is None:
        return None
    try:
        return Decimal(str(rate))
    except Exception:
        return None


async def validate_gstin(gstin: str, db: AsyncSession) -> GstinValidationResult:
    normalized = gstin.strip().upper()[:15]
    now = _now()
    ttl_start = now - timedelta(hours=24)
    cached = await db.get(GstinValidationCache, normalized)

    if not GSTIN_PATTERN.match(normalized):
        if cached is None:
            cached = GstinValidationCache(gstin=normalized, status=GstinValidationStatus.INVALID)
            db.add(cached)
        cached.status = GstinValidationStatus.INVALID
        cached.legal_name = None
        cached.raw_response = {"source": "regex_only", "live_attempted": bool(settings.gstn_public_api_base)}
        cached.checked_at = now
        await db.flush()
        return GstinValidationResult(cache=cached, source="regex_only", is_pending=False)

    live = await _fetch_gstin_live(normalized)
    if live is not None:
        gst_status = GstinValidationStatus.VALID if live.get("valid") else GstinValidationStatus.INVALID
        legal = live.get("legal_name") if gst_status == GstinValidationStatus.VALID else None
        if cached is None:
            cached = GstinValidationCache(gstin=normalized, status=gst_status)
            db.add(cached)
        cached.status = gst_status
        cached.legal_name = legal
        raw = dict(live.get("raw") or {})
        raw["source"] = "gstn_live"
        cached.raw_response = raw
        cached.checked_at = now
        await db.flush()
        return GstinValidationResult(cache=cached, source="gstn_live", is_pending=False)

    if cached is not None and cached.checked_at >= ttl_start:
        pending = cached.status == GstinValidationStatus.PENDING
        return GstinValidationResult(cache=cached, source="cache", is_pending=pending)

    if cached is None:
        cached = GstinValidationCache(gstin=normalized, status=GstinValidationStatus.PENDING)
        db.add(cached)
    cached.status = GstinValidationStatus.PENDING
    cached.legal_name = None
    cached.raw_response = {
        "source": "pending_fallback",
        "reason": "gstn_live_unavailable_or_unconfigured",
    }
    cached.checked_at = now
    await db.flush()
    return GstinValidationResult(cache=cached, source="pending_fallback", is_pending=True)


async def _reclaim_existing_invoice_upload(
    existing: Invoice, db: AsyncSession, *, reimbursement_category: ReimbursementCategory | None = None
) -> Invoice:
    """Hands back an invoice that's already been uploaded by this employee (same file
    hash). A rejected claim retires its invoices from direct reuse (see
    assert_invoices_eligible_for_claim) — re-uploading the exact same file is how an
    employee reclaims one. If nothing but rejected claims still reference it, drop those
    dead links so it goes back to being a fresh, pickable invoice; if an active
    (non-rejected) claim holds it, leave it locked and just hand back the same row."""
    still_locked = (
        await db.execute(
            select(ClaimInvoice.id)
            .join(ClaimDraft, ClaimDraft.id == ClaimInvoice.claim_id)
            .where(ClaimInvoice.invoice_id == existing.id, ClaimDraft.status != ClaimStatus.REJECTED)
        )
    ).first()
    if still_locked is None:
        await db.execute(delete(ClaimInvoice).where(ClaimInvoice.invoice_id == existing.id))
        # A fresh re-upload is a new "current intent" — let it correct the category rather
        # than being stuck with whatever was picked the first time this file was uploaded.
        if reimbursement_category is not None:
            existing.reimbursement_category = reimbursement_category
        await db.commit()
    return existing


async def store_invoice_upload(
    *,
    user_id: int,
    filename: str,
    content_type: str,
    content: bytes,
    db: AsyncSession,
    reimbursement_category: ReimbursementCategory = ReimbursementCategory.TRAVEL,
) -> Invoice:
    safe_suffix, content_type = _validate_upload(filename, content_type, content)
    file_hash = hashlib.sha256(content).hexdigest()
    existing = (
        await db.execute(
            select(Invoice).where(
                Invoice.uploader_user_id == user_id,
                Invoice.file_sha256 == file_hash,
            )
        )
    ).scalar_one_or_none()
    if existing:
        return await _reclaim_existing_invoice_upload(existing, db, reimbursement_category=reimbursement_category)

    storage_path = Path(settings.invoice_storage_dir) / str(user_id) / f"{file_hash}{safe_suffix}"
    await file_storage.save(storage_path, content, content_type)
    
    # Compute perceptual hash if it is an image
    im_hash_str = None
    if content_type.startswith("image/"):
        try:
            import io

            import imagehash
            from PIL import Image
            img = Image.open(io.BytesIO(content))
            im_hash_str = str(imagehash.phash(img))
        except Exception as e:
            print(f"Failed to compute image hash: {e}")
            
    duplicate_invoice_id = None
    if im_hash_str:
        import imagehash
        # Find if a perceptually similar invoice exists
        existing_hashes = (
            await db.execute(
                select(Invoice.id, Invoice.image_hash).where(
                    Invoice.uploader_user_id == user_id,
                    Invoice.image_hash.isnot(None),
                )
            )
        ).all()
        
        target_hash = imagehash.hex_to_hash(im_hash_str)
        for inv_id, h_str in existing_hashes:
            if h_str:
                try:
                    h = imagehash.hex_to_hash(h_str)
                    if target_hash - h < 5:  # Hamming distance < 5 means highly similar
                        duplicate_invoice_id = inv_id
                        break
                except Exception:
                    pass

    invoice = Invoice(
        uploader_user_id=user_id,
        file_sha256=file_hash,
        original_filename=filename,
        content_type=content_type,
        file_size_bytes=len(content),
        storage_path=str(storage_path),
        image_hash=im_hash_str,
        duplicate_invoice_id=duplicate_invoice_id,
        status=InvoiceStatus.PROCESSING,
        reimbursement_category=reimbursement_category,
    )
    db.add(invoice)
    try:
        await db.flush()
    except IntegrityError:
        # Two near-simultaneous uploads of the same file (double-click, a dropped file
        # processed twice, ...) can both pass the existence check above before either
        # commits — the loser hits this unique constraint instead of crashing.
        await db.rollback()
        existing = (
            await db.execute(
                select(Invoice).where(
                    Invoice.uploader_user_id == user_id,
                    Invoice.file_sha256 == file_hash,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            raise
        return await _reclaim_existing_invoice_upload(existing, db, reimbursement_category=reimbursement_category)
    await run_invoice_extraction(invoice, db)
    await db.commit()
    await db.refresh(invoice)
    return invoice


async def _find_category(
    names: str | tuple[str, ...],
    db: AsyncSession,
    *,
    policy_version_id: int | None = None,
    travel_date: date | None = None,
) -> ExpenseCategory | None:
    """The active category of the policy version in effect (on travel_date) with one of these
    names, the first name that exists winning (see LineCategory.lookup_names: a ride's mode, then
    Local Conveyance). Names match exactly, ignoring case: "contains" used to let a fragment like
    "train" pick up an unrelated category such as "Training"."""
    wanted = (names,) if isinstance(names, str) else tuple(names)
    resolved_policy_version_id = policy_version_id
    if resolved_policy_version_id is None:
        try:
            version = await get_active_policy_version(travel_date or today_ist(), db)
        except HTTPException:
            version = await get_active_policy_version(today_ist(), db)
        resolved_policy_version_id = version.id
    result = await db.execute(
        select(ExpenseCategory)
        .where(
            ExpenseCategory.is_active.is_(True),
            ExpenseCategory.policy_version_id == resolved_policy_version_id,
            func.lower(ExpenseCategory.name).in_([name.lower() for name in wanted]),
        )
        .order_by(ExpenseCategory.id)
    )
    by_name = {category.name.lower(): category for category in result.scalars().all()}
    return next((by_name[name.lower()] for name in wanted if name.lower() in by_name), None)


def _coerce_confidence(raw: Any) -> Decimal:
    try:
        c = Decimal(str(raw))
    except Exception:
        c = Decimal("70")
    return max(Decimal("0"), min(Decimal("100"), c))


def _parsed_field(block: Any) -> tuple[str, Decimal]:
    if isinstance(block, dict):
        val = block.get("value")
        conf = _coerce_confidence(block.get("confidence", 70))
    else:
        val = block
        conf = Decimal("70")
    s = "" if val is None else str(val).strip()
    return s, conf


def _parsed_money(s: Any) -> Decimal:
    if s is None or not str(s).strip():
        return Decimal("0.00")
    t = str(s).strip().replace(",", "")
    try:
        return Decimal(t).quantize(Decimal("0.01"))
    except Exception:
        return Decimal("0.00")


_INR_CURRENCY_TOKENS = {"INR", "RS", "RS.", "RUPEE", "RUPEES", "₹"}


def _is_non_inr_currency(currency_value: str) -> bool:
    """True only when extraction returned a currency we can positively identify as NOT
    INR — an empty/unrecognized value is treated as INR (today's long-standing default)
    rather than flagged, since Gemini doesn't always bother returning it for INR invoices."""
    token = currency_value.strip().upper()
    if not token:
        return False
    return token not in _INR_CURRENCY_TOKENS


def _normalize_place_of_supply(raw_value: str, supplier_gstin: str) -> tuple[str, Decimal | None]:
    """Gemini is asked to return a 2-digit GST state code, but receipts rarely print one
    literally — it often returns a state name, an unpadded single digit, or nothing at
    all. Recover a clean code where possible: (1) take the leading 1-2 digits of whatever
    was returned, zero-padded; (2) if that yields nothing usable, fall back to the first
    two digits of a valid supplier GSTIN, which *are* the state code by construction.
    Returns (value, forced_confidence) — forced_confidence is None when no fallback was
    needed (Gemini's own confidence stands), otherwise a capped value signalling the
    reviewer should double check a derived-not-extracted number."""
    digits = re.match(r"\s*(\d{1,2})", raw_value or "")
    if digits:
        return digits.group(1).zfill(2), None
    if GSTIN_PATTERN.match((supplier_gstin or "").strip().upper()):
        return supplier_gstin.strip().upper()[:2], Decimal("40.00")
    return "", None


async def _get_impact_level_id_for_user(user_id: int, db: AsyncSession) -> int | None:
    user = await db.get(User, user_id)
    if not user or not user.employee_id:
        return None
    employee = await db.get(Employee, user.employee_id)
    return employee.impact_level_id if employee else None


async def _persist_parsed_extraction(invoice: Invoice, parsed: dict, db: AsyncSession) -> None:
    raw_fields = parsed.get("fields") or {}
    keys = [
        "vendor_name",
        "supplier_gstin",
        "company_gstin",
        "invoice_number",
        "invoice_date",
        "place_of_supply",
        "payment_mode",
        "currency",
        "grand_total",
        "total_taxable_value",
        "cgst",
        "sgst",
        "igst",
        "other_tax",
        "expense_category",
        "nights",
    ]
    extracted: dict[str, tuple[str, Decimal]] = {
        key: _parsed_field(raw_fields.get(key)) for key in keys
    }
    # Bill-level "what is this for" classification (see EXTRACTION_PROMPT) — classify_line's
    # second signal, after each line's own category_hint, for both the synthetic single-line
    # fallback and each real line item.
    top_category_hint = extracted["expense_category"][0]
    # The vendor name is a fallback signal for classify_line (when Gemini gave no category) and
    # feeds the blacklist check further down.
    vendor_lower = (extracted.get("vendor_name", ("",))[0] or "").lower()
    # A kaccha (handwritten / informal) bill goes under Incidental Expenses, all of it (policy 2.2).
    # Read for classification only, not stored as a reviewed field.
    is_kaccha_bill = is_truthy(_parsed_field(raw_fields.get("is_kaccha_bill"))[0])
    pos_value, pos_forced_confidence = _normalize_place_of_supply(
        extracted["place_of_supply"][0], extracted["supplier_gstin"][0]
    )
    extracted["place_of_supply"] = (
        pos_value,
        pos_forced_confidence if pos_forced_confidence is not None else extracted["place_of_supply"][1],
    )
    currency_value = extracted.get("currency", ("",))[0]
    is_foreign_currency = _is_non_inr_currency(currency_value)
    # "grand_total" stays the raw original-currency figure Gemini read off the document
    # (kept for reference in the review UI) — converted_grand_total, computed below, is
    # what actually feeds the taxable/tax/line-item math for a foreign invoice.
    converted_grand_total = extracted.get("grand_total", ("0", Decimal(0)))
    original_foreign_total = Decimal("0.00")
    if is_foreign_currency:
        original_foreign_total = _parsed_money(extracted["grand_total"][0])
        # GST is an Indian tax — a foreign invoice legitimately has none, so the 18%
        # fabrication below must not run for it (it would otherwise invent CGST/SGST that
        # was never on the invoice). Flag it instead of silently treating the total as INR.
        invoice.extraction_error = (
            f"Non-INR currency detected ({currency_value} {original_foreign_total}) — the INR "
            "conversion below must be checked and confirmed before this invoice can be used on "
            "a claim."
        )
        # Prefer a real, currently-published exchange rate over Gemini's own guess (which was
        # only ever "best general knowledge," not a live rate, and was frequently off by a
        # meaningful margin). A live rate is trustworthy enough to only need a one-click
        # confirm (yellow tier, >=60) rather than forcing the reviewer to manually retype the
        # number before it can be confirmed (orange tier, <60 — see update_invoice_fields /
        # InvoiceReview.jsx's confirmOrangeCorrection, which requires an actual edit).
        live_rate = await _fetch_fx_rate_to_inr(currency_value)
        if live_rate is not None and original_foreign_total > 0:
            converted_value = str((original_foreign_total * live_rate).quantize(Decimal("0.01")))
            forced_confidence = Decimal("75.00")
        else:
            # Live lookup unavailable (unsupported currency, network error, zero total) —
            # fall back to Gemini's estimate, still capped low so a human must correct/confirm
            # it manually rather than trust an unverified guess.
            est_value, est_confidence = _parsed_field(raw_fields.get("grand_total_inr_estimate"))
            # No rate and no estimate: the rupee amount is left EMPTY (confidence 0), so review
            # can't finish until the employee types what they actually paid in INR. (Copying the
            # foreign number in as rupees used to pay "USD 60" as ₹60.)
            converted_value = est_value if est_value.strip() else ""
            forced_confidence = min(est_confidence, Decimal("40.00")) if est_value.strip() else Decimal("0.00")
        db.add(
            InvoiceField(
                invoice_id=invoice.id,
                field_key="grand_total_inr_estimate",
                original_value=converted_value or None,
                final_value=None,
                confidence=forced_confidence,
            )
        )
        # Downstream math (line-item synthesis, claim totals, policy caps) needs an actual
        # INR number to work with. With no INR figure yet, the line items keep the foreign
        # amounts' proportions; review rescales them to the INR total the employee enters
        # (_rescale_line_items_to_total), and the invoice can't go on a claim before that.
        converted_grand_total = (converted_value or str(original_foreign_total), forced_confidence)

    travel_date = today_ist()
    idate = extracted.get("invoice_date", ("", Decimal(0)))[0]
    if idate:
        try:
            travel_date = date.fromisoformat(str(idate)[:10])
        except ValueError:
            travel_date = today_ist()

    line_raw: list[dict] = list(parsed.get("line_items") or [])
    if is_foreign_currency and line_raw and original_foreign_total > 0:
        # Gemini gave real structured line items in the invoice's own currency — scale each
        # one by the same total-conversion ratio rather than leaving them unconverted (the
        # synthetic single-line fallback below already builds its numbers from the already-
        # converted total, so this branch only ever applies to genuine itemized extractions).
        scale = _parsed_money(converted_grand_total[0]) / original_foreign_total
        money_keys = ("unit_price", "taxable_value", "cgst", "sgst", "igst", "other_tax", "total_amount")
        line_raw = [
            {
                **raw,
                **{key: str((_parsed_money(raw.get(key)) * scale).quantize(Decimal("0.01"))) for key in money_keys},
            }
            for raw in line_raw
        ]
        # Gemini is asked not to put tax into cgst/sgst/igst on a non-INR invoice (see
        # EXTRACTION_PROMPT's other_tax rule), but it doesn't always follow that instruction —
        # a document with a generic "Tax"/"VAT" line can still get bucketed into igst out of
        # habit. Since GST literally cannot apply to a foreign vendor invoice, enforce this as
        # a hard server-side invariant rather than trust the model: reclassify any cgst/sgst/
        # igst Gemini reported here into other_tax. This must never be skipped — cgst/sgst/igst
        # feed Input Tax Credit eligibility, and crediting ITC on tax that was never Indian GST
        # is a real compliance error, not just a display nuance.
        for raw in line_raw:
            misclassified = (
                _parsed_money(raw.get("cgst")) + _parsed_money(raw.get("sgst")) + _parsed_money(raw.get("igst"))
            )
            if misclassified > 0:
                raw["other_tax"] = str((_parsed_money(raw.get("other_tax")) + misclassified).quantize(Decimal("0.01")))
                raw["cgst"] = "0.00"
                raw["sgst"] = "0.00"
                raw["igst"] = "0.00"
        # Gemini's itemized read frequently doesn't sum to the grand total it separately read
        # off the same document — a tax/fee/service-charge line it failed to itemize (e.g. a
        # foreign "Sales Tax" line, which isn't Indian GST and so has nowhere else to go) is
        # the usual cause. Rather than let that amount silently vanish from the line-item
        # breakdown, surface it as its own visible "other tax" line so a reviewer can see it
        # was there — kept out of taxable_value/cgst/sgst/igst so it never counts toward Input
        # Tax Credit eligibility (it was never Indian GST).
        line_items_total = sum((_parsed_money(r.get("total_amount")) for r in line_raw), Decimal("0.00"))
        gap = (_parsed_money(converted_grand_total[0]) - line_items_total).quantize(Decimal("0.01"))
        if gap > Decimal("0.01"):
            line_raw.append(
                {
                    "description": "Other taxes (not itemized on the document)",
                    "quantity": "1.00",
                    "unit": "EA",
                    "unit_price": "0.00",
                    "taxable_value": "0.00",
                    "tax_rate": "0.00",
                    "cgst": "0.00",
                    "sgst": "0.00",
                    "igst": "0.00",
                    "other_tax": str(gap),
                    "total_amount": str(gap),
                    "category_hint": line_raw[0].get("category_hint", "incidental") if line_raw else "incidental",
                    "conveyance_mode": line_raw[0].get("conveyance_mode", "") if line_raw else "",
                }
            )
        # The top-level total_taxable_value/cgst/sgst/igst/other_tax fields (shown/edited in
        # the review UI, separate from the per-line-item rows) must reflect the same converted
        # INR figures too — sum the now-converted line items (including the reconciliation
        # line above, if any) rather than leaving those fields at whatever Gemini originally
        # read off the document in its original currency.
        extracted["total_taxable_value"] = (
            str(sum((_parsed_money(r.get("taxable_value")) for r in line_raw), Decimal("0.00"))),
            converted_grand_total[1],
        )
        extracted["cgst"] = (
            str(sum((_parsed_money(r.get("cgst")) for r in line_raw), Decimal("0.00"))), converted_grand_total[1]
        )
        extracted["sgst"] = (
            str(sum((_parsed_money(r.get("sgst")) for r in line_raw), Decimal("0.00"))), converted_grand_total[1]
        )
        extracted["igst"] = (
            str(sum((_parsed_money(r.get("igst")) for r in line_raw), Decimal("0.00"))), converted_grand_total[1]
        )
        extracted["other_tax"] = (
            str(sum((_parsed_money(r.get("other_tax")) for r in line_raw), Decimal("0.00"))), converted_grand_total[1]
        )
    if not line_raw:
        total = _parsed_money(converted_grand_total[0])
        taxable = _parsed_money(extracted.get("total_taxable_value", ("0",))[0])
        cgst = _parsed_money(extracted.get("cgst", ("0",))[0])
        sgst = _parsed_money(extracted.get("sgst", ("0",))[0])
        igst = _parsed_money(extracted.get("igst", ("0",))[0])
        # Gemini's own top-level read of a non-Indian-GST tax (e.g. a foreign "Sales Tax"
        # line) even without full itemization — never fabricated for an INR invoice.
        other_tax = _parsed_money(extracted.get("other_tax", ("0",))[0]) if is_foreign_currency else Decimal("0.00")
        if is_foreign_currency and (cgst > 0 or sgst > 0 or igst > 0):
            # Same hard invariant as the real-line-items branch above: GST cannot apply to a
            # foreign invoice, so anything Gemini put in cgst/sgst/igst here (despite the
            # prompt instruction) is reclassified into other_tax rather than left to inflate
            # Input Tax Credit eligibility. Done before computing taxable below so the two
            # stay arithmetically consistent (taxable + cgst + sgst + igst + other_tax = total).
            other_tax = (other_tax + cgst + sgst + igst).quantize(Decimal("0.01"))
            cgst = sgst = igst = Decimal("0.00")
        if taxable <= 0 and total > 0:
            # The 18% GST back-calculation only makes sense for an INR invoice — for a
            # foreign one, treat the total minus any separately-identified non-GST tax as
            # taxable, with no fabricated Indian GST split.
            taxable = (
                (total - other_tax) if is_foreign_currency else (total / Decimal("1.18")).quantize(Decimal("0.01"))
            )
        tax = (total - taxable - other_tax).quantize(Decimal("0.01")) if total > 0 else Decimal("0.00")
        if not is_foreign_currency and cgst == 0 and sgst == 0 and igst == 0 and tax > 0:
            cgst = (tax / 2).quantize(Decimal("0.01"))
            sgst = (tax - cgst).quantize(Decimal("0.01"))
        bill_category = classify_line(
            bill_category=top_category_hint,
            vendor=vendor_lower,
            filename=invoice.original_filename,
            kaccha=is_kaccha_bill,
        )
        line_raw = [
            {
                "description": bill_category.name,
                "quantity": "1.00",
                "unit": "EA",
                "unit_price": str(taxable),
                "taxable_value": str(taxable),
                "tax_rate": "18.00" if total > 0 and not is_foreign_currency else "0.00",
                "cgst": str(cgst),
                "sgst": str(sgst),
                "igst": str(igst),
                "other_tax": str(other_tax),
                "total_amount": str(total) if total > 0 else str(taxable),
                "category_hint": bill_category.key,
                "conveyance_mode": bill_category.mode_key,
            }
        ]
        if is_foreign_currency:
            extracted["cgst"] = (str(cgst), converted_grand_total[1])
            extracted["sgst"] = (str(sgst), converted_grand_total[1])
            extracted["igst"] = (str(igst), converted_grand_total[1])
            extracted["other_tax"] = (str(other_tax), converted_grand_total[1])

    if is_foreign_currency:
        # GST doesn't apply to a foreign invoice — the full converted total, minus whatever
        # non-GST "other tax" was identified, is always the taxable value, by definition. Pin
        # it here (after both the real-line-items and synthetic branches above) so "Grand
        # Total" and "Total Taxable Value" always reconcile in the review UI, even when
        # Gemini's itemized read doesn't sum to the total it separately reported for the
        # document (a real extraction inconsistency — a missed line, discount, or rounding on
        # the source invoice) — the line-item-summed total_taxable_value the real-items
        # branch above computes would otherwise drift.
        cgst_amt = _parsed_money(extracted.get("cgst", ("0",))[0])
        sgst_amt = _parsed_money(extracted.get("sgst", ("0",))[0])
        igst_amt = _parsed_money(extracted.get("igst", ("0",))[0])
        other_tax_amt = _parsed_money(extracted.get("other_tax", ("0",))[0])
        taxable_amt = (
            _parsed_money(converted_grand_total[0]) - cgst_amt - sgst_amt - igst_amt - other_tax_amt
        ).quantize(Decimal("0.01"))
        extracted["total_taxable_value"] = (str(taxable_amt), converted_grand_total[1])

    for _key, (value, confidence) in extracted.items():
        db.add(
            InvoiceField(
                invoice_id=invoice.id,
                field_key=_key,
                original_value=value or None,
                final_value=value if confidence >= Decimal("90.00") else None,
                confidence=confidence,
            )
        )

    filename_lower = invoice.original_filename.lower()
    for raw in line_raw:
        description = str(raw.get("description") or "Line item").strip()[:255] or "Line item"
        qty = _parsed_money(raw.get("quantity"))
        if qty <= 0:
            qty = Decimal("1.00")
        unit = str(raw.get("unit") or "EA").strip()[:32] or "EA"
        unit_price = _parsed_money(raw.get("unit_price"))
        taxable = _parsed_money(raw.get("taxable_value"))
        tax_rate = _parsed_money(raw.get("tax_rate"))
        cgst = _parsed_money(raw.get("cgst"))
        sgst = _parsed_money(raw.get("sgst"))
        igst = _parsed_money(raw.get("igst"))
        other_tax = _parsed_money(raw.get("other_tax"))
        total_amt = _parsed_money(raw.get("total_amount"))
        # The policy category (expense_classifier): Gemini's answer for the line, else for the
        # bill, else the words on it — then the policy's own rules (laundry is room rent, a
        # kaccha bill is incidental, a ride goes under its mode).
        line_category = classify_line(
            line_hint=str(raw.get("category_hint") or ""),
            mode_hint=str(raw.get("conveyance_mode") or ""),
            bill_category=top_category_hint,
            description=description,
            vendor=vendor_lower,
            filename=filename_lower,
            kaccha=is_kaccha_bill,
        )
        category = await _find_category(line_category.lookup_names, db, travel_date=travel_date)
        # total_amount must always equal taxable_value + tax by definition — Gemini
        # sometimes reports a line item's own total_amount inconsistently with its own
        # taxable/cgst/sgst/igst fields (observed: taxable=99, cgst=sgst=8.91 each, but
        # total_amount also reported as 99 instead of 116.82 — silently undercounting the
        # claim by the tax amount). Whenever a taxable value or other_tax was extracted, the
        # components-derived total is arithmetically guaranteed correct and takes precedence;
        # the raw total_amount is only trusted as a last resort when neither exists.
        if taxable > 0 or other_tax > 0:
            total_amt = (taxable + cgst + sgst + igst + other_tax).quantize(Decimal("0.01"))
        bl_text = f"{description} {vendor_lower} {filename_lower}"
        impact_level_id = await _get_impact_level_id_for_user(invoice.uploader_user_id, db)
        configured_hit = False
        if category:
            configured_hit, _matched = await check_blacklist(
                bl_text, [category.id], db, impact_level_id=impact_level_id
            )
        # Alcohol and cigarettes are never reimbursed (policy 3.1): the category's list, Gemini's
        # own flag for the line, or the words themselves.
        is_blacklisted = (
            configured_hit
            or is_truthy(raw.get("restricted"))
            or any(t in bl_text for t in ("alcohol", "tobacco", "cigarette"))
        )
        db.add(
            InvoiceLineItem(
                invoice_id=invoice.id,
                description=description,
                quantity=qty,
                unit=unit,
                unit_price=unit_price if unit_price > 0 else None,
                taxable_value=taxable,
                tax_rate=tax_rate if tax_rate > 0 else None,
                cgst=cgst,
                sgst=sgst,
                igst=igst,
                other_tax=other_tax,
                total_amount=total_amt if total_amt > 0 else taxable,
                category_id=category.id if category else None,
                category_name=category.name if category else line_category.name,
                is_blacklisted=is_blacklisted,
            )
        )

    gstin = (extracted.get("supplier_gstin", ("",))[0] or "").strip().upper()
    if gstin:
        gstin_validation = await validate_gstin(gstin, db)
        invoice.gstin_validation_status = gstin_validation.cache.status
        invoice.gstin_validation_checked_at = gstin_validation.cache.checked_at
    else:
        invoice.gstin_validation_status = None
        invoice.gstin_validation_checked_at = None

    invoice.status = InvoiceStatus.READY_FOR_REVIEW
    invoice.duplicate_invoice_id = await find_duplicate_invoice(invoice.id, db)


async def run_invoice_extraction(invoice: Invoice, db: AsyncSession) -> None:
    invoice.extraction_error = None
    file_bytes = await file_storage.read(invoice.storage_path) if settings.gemini_api_key else None
    if file_bytes is not None:
        try:
            parsed = await asyncio.to_thread(
                extract_invoice_with_gemini_sync,
                file_bytes,
                invoice.content_type,
                api_key=settings.gemini_api_key,
                primary_model=settings.gemini_invoice_model_primary,
                fallback_model=settings.gemini_invoice_model_fallback,
            )
            await _persist_parsed_extraction(invoice, parsed, db)
            return
        except Exception as e:
            # The reason stays in the log; the employee is told plainly what to do.
            logger.warning("Invoice extraction: Gemini failed, leaving the fields to type in: %s", e)
            invoice.extraction_error = UNREAD_BILL_NOTE
            await db.execute(delete(InvoiceField).where(InvoiceField.invoice_id == invoice.id))
            await db.execute(
                delete(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice.id)
            )
    present = file_bytes is not None or (
        not settings.gemini_api_key and await file_storage.exists(invoice.storage_path)
    )
    if not present:
        invoice.extraction_error = (
            f"{invoice.extraction_error}; stored file missing"
            if invoice.extraction_error
            else "Stored invoice file missing"
        )
    elif not invoice.extraction_error:  # no Gemini key set up
        invoice.extraction_error = UNREAD_BILL_NOTE
    await run_unread_extraction(invoice, db)


# What the review page says about a bill that couldn't be read automatically.
UNREAD_BILL_NOTE = (
    "This bill couldn't be read automatically — type in its total from the bill and pick its expense category."
)
# The fields of a bill that couldn't be read: left blank (confidence 0, so review won't pass until
# they're typed in from the bill) — never made up. Only a few defaults that aren't read off the bill
# start filled, and each still needs a click to confirm (60): no tax, INR.
_UNREAD_BLANK = (
    "vendor_name", "supplier_gstin", "company_gstin", "invoice_number", "invoice_date",
    "place_of_supply", "payment_mode", "grand_total", "total_taxable_value",
)
_UNREAD_DEFAULTS = {
    "currency": "INR", "cgst": "0.00", "sgst": "0.00", "igst": "0.00", "other_tax": "0.00",
}


async def run_unread_extraction(invoice: Invoice, db: AsyncSession) -> None:
    """A bill Gemini couldn't read (it failed, or isn't set up): its fields are left for the
    employee to type in from the bill — they used to be filled with made-up values (an amount
    worked out from the file, sample GSTINs) that one click confirmed. Its one line item starts at
    ₹0 and takes the reviewed amounts when the review is saved (_rescale_line_items_to_total); its
    category is guessed from the file name, as before."""
    line_category = classify_line(filename=invoice.original_filename)
    category_name = line_category.name
    category = await _find_category(line_category.lookup_names, db, travel_date=today_ist())
    taxable = tax = total = Decimal("0.00")
    extracted_fields = {
        **{key: ("", Decimal("0.00")) for key in _UNREAD_BLANK},
        **{key: (value, Decimal("60.00")) for key, value in _UNREAD_DEFAULTS.items()},
        # Optional on review; only labels the bill.
        "expense_category": (line_category.bill_label, Decimal("20.00")),
    }
    for key, (value, confidence) in extracted_fields.items():
        db.add(
            InvoiceField(
                invoice_id=invoice.id,
                field_key=key,
                original_value=value,
                final_value=None,
                confidence=confidence,
            )
        )

    description = category_name
    impact_level_id = await _get_impact_level_id_for_user(invoice.uploader_user_id, db)
    configured_hit = False
    if category:
        configured_hit, _matched = await check_blacklist(
            f"{description} {invoice.original_filename.lower()}", [category.id], db, impact_level_id=impact_level_id
        )
    is_blacklisted = configured_hit or any(token in invoice.original_filename.lower() for token in ("alcohol", "tobacco"))
    db.add(
        InvoiceLineItem(
            invoice_id=invoice.id,
            description=description,
            quantity=Decimal("1.00"),
            unit="EA",
            unit_price=taxable,
            taxable_value=taxable,
            tax_rate=Decimal("0.00"),
            cgst=tax,
            sgst=tax,
            igst=tax,
            total_amount=total,
            category_id=category.id if category else None,
            category_name=category.name if category else category_name,
            is_blacklisted=is_blacklisted,
        )
    )

    # No GSTIN to check yet: it's typed in on review.
    invoice.gstin_validation_status = None
    invoice.gstin_validation_checked_at = None
    invoice.status = InvoiceStatus.READY_FOR_REVIEW
    invoice.duplicate_invoice_id = await find_duplicate_invoice(invoice.id, db)


async def get_invoice_extraction(
    invoice_id: int, user_id: int, db: AsyncSession
) -> tuple[Invoice, list, list]:
    invoice = await get_invoice_for_view(invoice_id, user_id, db)
    fields = (
        await db.execute(
            select(InvoiceField).where(
                InvoiceField.invoice_id == invoice_id, InvoiceField.field_key.not_in(RETIRED_INVOICE_FIELD_KEYS)
            )
        )
    ).scalars().all()
    line_items = (
        await db.execute(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))
    ).scalars().all()
    return invoice, fields, line_items


async def get_invoice_for_view(invoice_id: int, user_id: int, db: AsyncSession) -> Invoice:
    invoice = await db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    if invoice.uploader_user_id == user_id:
        return invoice
    linked_claim_ids = (
        await db.execute(
            select(ClaimInvoice.claim_id).where(ClaimInvoice.invoice_id == invoice_id)
        )
    ).scalars().all()
    for claim_id in linked_claim_ids:
        try:
            await assert_user_can_view_claim_workflow(int(claim_id), user_id, db)
            return invoice
        except HTTPException:
            continue
    raise HTTPException(status_code=403, detail="Not allowed to access this invoice")


_LINE_MONEY_FIELDS = ("unit_price", "taxable_value", "cgst", "sgst", "igst", "other_tax", "total_amount")
_LINE_TAX_FIELDS = ("cgst", "sgst", "igst", "other_tax")


def _reviewed_money(fields: dict, key: str) -> Decimal | None:
    """A money field as reviewed (its corrected value, else what was read), or None."""
    field = fields.get(key)
    if field is None:
        return None
    raw = field.final_value if field.final_value not in (None, "") else field.original_value
    try:
        value = Decimal(str(raw).replace(",", "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return value if value >= 0 else None


def _fill_line_from_review(line, total: Decimal, fields: dict, *, foreign: bool) -> None:
    """The one line of a bill typed in on review: its taxes as entered, and its taxable value
    whatever makes the line add up to the total exactly (a foreign bill has no GST, so it's all
    taxable)."""
    taxes = {name: Decimal("0.00") if foreign else (_reviewed_money(fields, name) or Decimal("0.00")) for name in _LINE_TAX_FIELDS}
    tax_total = sum(taxes.values(), Decimal("0.00"))
    if tax_total > total:  # taxes that don't fit the total can't be right: the total stands
        taxes = dict.fromkeys(_LINE_TAX_FIELDS, Decimal("0.00"))
        tax_total = Decimal("0.00")
    taxable = total - tax_total
    for name, value in taxes.items():
        setattr(line, name, value)
    line.taxable_value = line.unit_price = taxable
    line.total_amount = total
    line.tax_rate = (tax_total / taxable * 100).quantize(Decimal("0.01")) if taxable > 0 else Decimal("0.00")


async def _rescale_line_items_to_total(invoice_id: int, fields: dict, db: AsyncSession) -> None:
    """Claims are built from an invoice's line items, so when review corrects the invoice's total
    the line items must follow: each line (amount and its tax) is scaled in proportion so they add
    up to the corrected total, keeping its category and blacklisted flag. A foreign invoice's line
    items are in rupees, so they follow its INR total instead of the original-currency one."""
    currency_field = fields.get("currency")
    currency = (currency_field.final_value or currency_field.original_value) if currency_field else None
    key = "grand_total_inr_estimate" if _is_non_inr_currency(currency or "") else "grand_total"
    total_field = fields.get(key)
    if total_field is None:
        return
    raw = total_field.final_value if total_field.final_value not in (None, "") else total_field.original_value
    try:
        target = Decimal(str(raw).replace(",", "").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return  # not a number: left for review validation, line items untouched
    if target <= 0:
        return
    lines = (
        await db.execute(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id).order_by(InvoiceLineItem.id))
    ).scalars().all()
    current = sum((line.total_amount or Decimal("0") for line in lines), Decimal("0"))
    if not lines or abs(current - target) < Decimal("0.01"):
        return
    if current <= 0:
        # A bill that couldn't be read starts with one ₹0 line (run_unread_extraction) — nothing to
        # scale — so it takes the amounts typed in on review.
        _fill_line_from_review(lines[0], target, fields, foreign=_is_non_inr_currency(currency or ""))
        return
    ratio = target / current
    for line in lines:
        for name in _LINE_MONEY_FIELDS:
            value = getattr(line, name)
            if value is not None:
                setattr(line, name, (value * ratio).quantize(Decimal("0.01")))
    # Rounding: put any leftover paisa on the largest line so the lines add up exactly.
    residue = target - sum((line.total_amount or Decimal("0") for line in lines), Decimal("0"))
    if residue:
        largest = max(lines, key=lambda line: line.total_amount or Decimal("0"))
        largest.total_amount = (largest.total_amount or Decimal("0")) + residue
        largest.taxable_value = (largest.taxable_value or Decimal("0")) + residue


# Review edits are free text, so the values everything downstream does sums and date maths on
# are checked before they're saved. Labels match InvoiceReview.jsx's FIELD_LABELS.
_INVOICE_TOTAL_FIELD_LABELS = {"grand_total": "Total", "grand_total_inr_estimate": "Rupee amount"}
_INVOICE_MONEY_FIELD_LABELS = {
    "total_taxable_value": "Taxable value",
    "cgst": "CGST",
    "sgst": "SGST",
    "igst": "IGST",
    "other_tax": "Other tax",
}


def _validate_invoice_field_values(payload: InvoiceFieldsUpdateRequest) -> None:
    """Refuse (422) a review edit whose amount isn't a number (totals above zero, taxes zero or
    more), whose invoice date isn't a real date, or whose nights aren't a whole number. Blank
    values are left to the review-complete check."""
    for update in payload.fields:
        raw = str(update.final_value).strip() if update.final_value is not None else ""
        if not raw:
            continue
        key = update.field_key
        if key in _INVOICE_TOTAL_FIELD_LABELS or key in _INVOICE_MONEY_FIELD_LABELS:
            label = _INVOICE_TOTAL_FIELD_LABELS.get(key) or _INVOICE_MONEY_FIELD_LABELS[key]
            try:
                amount = Decimal(raw.replace(",", ""))
            except InvalidOperation:
                amount = None
            if amount is None or not amount.is_finite():
                raise HTTPException(status_code=422, detail=f"{label} must be a number")
            if key in _INVOICE_TOTAL_FIELD_LABELS and amount <= 0:
                raise HTTPException(status_code=422, detail=f"{label} must be greater than zero")
            if amount < 0:
                raise HTTPException(status_code=422, detail=f"{label} can't be negative")
        elif key == "invoice_date":
            try:
                date.fromisoformat(raw[:10])
                if raw[10:] and raw[10] not in "T ":
                    raise ValueError
            except ValueError:
                raise HTTPException(
                    status_code=422, detail="Invoice date must be a real date"
                ) from None
        elif key == "nights":
            try:
                nights = Decimal(raw)
            except InvalidOperation:
                nights = None
            if nights is None or not nights.is_finite() or nights < 0 or nights != nights.to_integral_value():
                raise HTTPException(status_code=422, detail="Nights must be a whole number")


# Review's level notes under Expense category: what a claim checks the category against at the
# uploader's level, each only while the Approval Matrix has its exception switched on (as
# _build_claim_expenses checks it).
_CAP_NOTE_UNITS = {
    "hotel": "a night, before tax",
    "food": "a day, before tax",
    "incidental": "a night of the trip",
    "day_visit": "a day, on a trip with no night stay",
}
_CAP_EXCEPTION_TYPES = {
    "hotel": "ROOM_RENT_DEVIATION",
    "food": "FOOD_DEVIATION",
    "incidental": "INCIDENTAL_DEVIATION",
    "day_visit": "DAY_VISIT_EXTERNAL_MEETING",
}
_NEEDS_EXCEPTION = "Not allowed at your level · needs an exception"
_POLICY_CATEGORY_ORDER = {row[0].lower(): index for index, row in enumerate(EXPENSE_CATEGORIES)}
# The last choice on every bill (10/12/2026): for an expense none of the categories fit. It has no
# limit, so the bill's remarks must say what it was for (_needs_remarks) — approvers and Finance
# see them. Any category already called Other(s) is treated the same.
OTHERS_CATEGORY = "Others"
_OTHERS_NAMES = {"other", "others"}


async def invoice_category_options(invoice: Invoice, db: AsyncSession, *, with_notes: bool = True) -> list[dict]:
    """The Expense category choices on review, in the policy's order: every active category of the
    policy version in effect on the bill's date (today when it has none), each mode of Local
    Conveyance carrying it as `parent`. A general or relocation bill also gets the categories
    outside the travel policy (Software/Subscription, …), which have no limits; every bill ends
    with Others (needs_remarks). `id` is None for those. With notes: what the uploader's level
    allows for each (see _add_level_notes)."""
    bill_dates, _ = await _invoice_dates_and_nights([invoice.id], db)
    on_date = bill_dates.get(invoice.id) or today_ist()
    version = None
    for day in (on_date, today_ist()):
        try:
            version = await get_active_policy_version(day, db)
            break
        except HTTPException:
            continue
    categories = []
    if version is not None:
        categories = (
            await db.execute(
                select(ExpenseCategory)
                .where(ExpenseCategory.policy_version_id == version.id, ExpenseCategory.is_active.is_(True))
                .order_by(ExpenseCategory.id)
            )
        ).scalars().all()
    names_by_id = {category.id: category.name for category in categories}

    def rank(name: str | None) -> int:
        return _POLICY_CATEGORY_ORDER.get((name or "").lower(), len(_POLICY_CATEGORY_ORDER))

    def place(category: ExpenseCategory) -> tuple:
        # The policy's own order, each mode right under Local Conveyance; any category an admin
        # added after it, last (oldest first).
        parent = names_by_id.get(category.parent_category_id)
        return (rank(parent or category.name), parent is not None, rank(category.name), category.id)

    is_travel = invoice.reimbursement_category == ReimbursementCategory.TRAVEL

    def option(name: str, category_id: int | None = None, parent: str | None = None) -> dict:
        return {
            "id": category_id,
            "name": name,
            "parent": parent,
            "note": None,
            "note_tone": None,
            "asks_nights": is_travel and _category_limit_field(name) == "hotel",
            "needs_remarks": name.lower() in _OTHERS_NAMES,
        }

    options = [option(c.name, c.id, names_by_id.get(c.parent_category_id)) for c in sorted(categories, key=place)]
    if not is_travel:
        taken = {o["name"].lower() for o in options}
        options += [option(name) for name in OTHER_CATEGORIES.values() if name.lower() not in taken]
    if not any(o["needs_remarks"] for o in options):
        options.append(option(OTHERS_CATEGORY))
    if with_notes and version is not None and is_travel:
        await _add_level_notes(options, invoice, version.id, on_date, db)
    for o in options:
        if o["needs_remarks"]:
            o["note"], o["note_tone"] = "Say what it was for in the remarks", "info"
    return options


async def _add_level_notes(
    options: list[dict], invoice: Invoice, version_id: int, on_date: date, db: AsyncSession
) -> None:
    """Fills each option's note with what the uploader's level allows: air travel and each ride
    mode allowed or not (Table 1), the room rent / food / incidentals limit (Table 2) — for the
    city of the claim the bill is on, else the range across cities. Nothing for the CEO (no
    limits) or someone without a level."""
    from app.services.relocation_service import format_inr
    from app.services.workflow_service import is_ceo_user

    if await is_ceo_user(invoice.uploader_user_id, db):
        return
    user = await db.get(User, invoice.uploader_user_id)
    employee = await db.get(Employee, user.employee_id) if user and user.employee_id else None
    level = await policy_level(employee.impact_level_id, on_date, db) if employee else None
    if level is None:
        return
    cfg = await get_workflow_config(db)
    limit_rows: list[ExpenseLimit] = []
    if level.policy_version_id == version_id:
        query = select(ExpenseLimit).where(
            ExpenseLimit.policy_version_id == version_id, ExpenseLimit.impact_level_id == level.id
        )
        claim_id, _, _ = await get_invoice_claim_link(invoice.id, db)
        claim = await db.get(ClaimDraft, claim_id) if claim_id else None
        if claim is not None and claim.destination_city_group:
            query = query.where(ExpenseLimit.city_group == claim.destination_city_group)
        limit_rows = list((await db.execute(query)).scalars().all())

    for option in options:
        name = option["name"]
        lowered = name.lower()
        field = _category_limit_field(name)
        if "air" in lowered or "flight" in lowered:
            if is_exception_enabled(cfg, "AIR_TRAVEL_L5_L6"):
                allowed = level.air_eligibility == AirEligibility.YES
                note = ("Allowed at your level", "ok") if allowed else (_NEEDS_EXCEPTION, "warn")
                option["note"], option["note_tone"] = note
        elif conveyance_mode_of(name) or "conveyance" in lowered or "taxi" in lowered:
            if is_exception_enabled(cfg, "HIRED_TAXI_UNAUTHORIZED") and _conveyance_not_allowed(name, level):
                option["note"], option["note_tone"] = _NEEDS_EXCEPTION, "warn"
            elif conveyance_mode_of(name):
                option["note"], option["note_tone"] = "Allowed at your level", "ok"
        elif "train" in lowered and level.train_classes_allowed:
            classes = ", ".join(level.train_classes_allowed)
            option["note"], option["note_tone"] = f"Classes at your level: {classes}", "info"
        elif field in _CAP_NOTE_UNITS and limit_rows and is_exception_enabled(cfg, _CAP_EXCEPTION_TYPES[field]):
            caps = [getattr(row, f"{field}_cap") for row in limit_rows]
            if any(cap is None for cap in caps):
                if all(cap is None for cap in caps):
                    option["note"], option["note_tone"] = "No limit at your level", "ok"
                continue
            low, high = min(caps), max(caps)
            amount = f"₹{format_inr(low)}" if low == high else f"₹{format_inr(low)}–₹{format_inr(high)}"
            by_city = "" if low == high else ", by city"
            option["note"] = f"Limit at your level: {amount} {_CAP_NOTE_UNITS[field]}{by_city}"
            option["note_tone"] = "info"


async def _apply_line_categories(invoice: Invoice, updates: list, db: AsyncSession) -> list[InvoiceLineItem]:
    """Moves bill lines to the expense categories picked on review — the policy bucket each one
    counts toward on a claim. A name must be one of invoice_category_options (or the line's own,
    unchanged). Returns the bill's lines."""
    lines = (
        await db.execute(
            select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice.id).order_by(InvoiceLineItem.id)
        )
    ).scalars().all()
    if not updates:
        return list(lines)
    options = {o["name"].lower(): o for o in await invoice_category_options(invoice, db, with_notes=False)}
    by_id = {line.id: line for line in lines}
    for update in updates:
        line = by_id.get(update.line_item_id)
        if line is None:
            raise HTTPException(status_code=422, detail="That line isn't on this bill. Refresh the page and try again.")
        wanted = update.category_name.strip()
        option = options.get(wanted.lower())
        if option is None:
            if line.category_name and wanted.lower() == line.category_name.lower():
                continue  # kept as it was
            raise HTTPException(
                status_code=422, detail=f"Pick the expense category from the list ('{wanted}' isn't one)"
            )
        line.category_id = option["id"]
        line.category_name = option["name"]
    return list(lines)


async def _uncategorised_lines(invoice: Invoice, lines: list[InvoiceLineItem], db: AsyncSession) -> bool:
    """Whether a travel bill still has a line (other than a flagged one) whose category isn't one
    of the policy's (or Others) — review can't finish until one is picked. Never when the policy
    has none."""
    if invoice.reimbursement_category != ReimbursementCategory.TRAVEL:
        return False
    options = await invoice_category_options(invoice, db, with_notes=False)
    if not any(o["id"] for o in options):
        return False
    names = {o["name"].lower() for o in options if o["id"] or o["needs_remarks"]}
    return any((line.category_name or "").lower() not in names for line in lines if not line.is_blacklisted)


def _asks_nights(invoice: Invoice, lines: list[InvoiceLineItem]) -> bool:
    """A travel bill with a line (other than a flagged one) in hotel room rent: its limit is per
    night (_hotel_nights), so review needs the nights stayed. Matches the options' asks_nights."""
    return invoice.reimbursement_category == ReimbursementCategory.TRAVEL and any(
        _category_limit_field(line.category_name or "") == "hotel" for line in lines if not line.is_blacklisted
    )


def _needs_remarks(invoice: Invoice, lines: list[InvoiceLineItem]) -> bool:
    """A bill with a line (other than a flagged one) under Others but no remarks saying what it was
    for: review can't finish until they're written."""
    return not (invoice.remarks or "").strip() and any(
        (line.category_name or "").lower() in _OTHERS_NAMES for line in lines if not line.is_blacklisted
    )


def _nights_reviewed(field: InvoiceField | None, update) -> bool:
    """A hotel bill's nights, as saved on review: a whole number, 1 or more, that was typed in or
    confirmed unless it was read clearly (as the total is checked)."""
    raw = update.final_value if update is not None else (field.final_value if field is not None else None)
    try:
        nights = Decimal(str(raw or "").strip())
    except InvalidOperation:
        return False
    if not nights.is_finite() or nights < 1 or nights != nights.to_integral_value():
        return False
    confidence = field.confidence if field is not None else Decimal("0.00")
    if Decimal("0.00") < confidence < Decimal("90.00"):
        return update is not None and update.confirmed
    return True


async def _rebuild_open_claims_with(invoice_id: int, db: AsyncSession) -> None:
    """A reviewed bill on a draft or sent-back claim: the claim's expense lines and totals are
    worked out again, so a corrected total or a moved category shows up there (and in its policy
    checks) straight away. Doesn't commit."""
    claims = (
        await db.execute(
            select(ClaimDraft)
            .join(ClaimInvoice, ClaimInvoice.claim_id == ClaimDraft.id)
            .where(ClaimInvoice.invoice_id == invoice_id, ClaimDraft.status.in_(EDITABLE_CLAIM_STATUSES))
        )
    ).scalars().all()
    for claim in claims:
        invoice_ids = (
            await db.execute(select(ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id == claim.id))
        ).scalars().all()
        await _rebuild_claim_expenses(claim, list(invoice_ids), db)


async def update_invoice_fields(
    invoice_id: int, payload: InvoiceFieldsUpdateRequest, user_id: int, db: AsyncSession
) -> Invoice:
    invoice = _ensure_invoice_owner(await db.get(Invoice, invoice_id), user_id)
    _validate_invoice_field_values(payload)
    _, claim_reference, claim_status = await get_invoice_claim_link(invoice_id, db)
    if claim_status in INVOICE_LOCKING_CLAIM_STATUSES:
        label = claim_reference or "its claim"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This invoice can no longer be edited — {label} is "
                f"{claim_status.value.replace('_', ' ').title()}. Re-upload the file to review it as a new invoice."
            ),
        )
    fields = {
        field.field_key: field
        for field in (
            await db.execute(select(InvoiceField).where(InvoiceField.invoice_id == invoice_id))
        ).scalars()
    }
    payload_map = {u.field_key: u for u in payload.fields}
    for update in payload.fields:
        field = fields.get(update.field_key)
        if field is None:
            field = InvoiceField(
                invoice_id=invoice_id,
                field_key=update.field_key,
                original_value=None,
                confidence=Decimal("0.00"),
            )
            db.add(field)
            fields[update.field_key] = field
        field.final_value = update.final_value
        if update.confirmed:
            field.confirmed_at = _now()
            field.confirmed_by = user_id
        elif not update.confirmed:
            field.confirmed_at = None
            field.confirmed_by = None

    invoice.duplicate_acknowledged = payload.duplicate_acknowledged
    if "remarks" in payload.model_fields_set:
        invoice.remarks = (payload.remarks or "").strip() or None
    lines = await _apply_line_categories(invoice, payload.line_categories, db)
    if payload.line_categories and fields.get("expense_category") is not None:
        # The bill-level label follows its lines (ClaimReviewModal lists it with the other fields).
        names = list(dict.fromkeys(line.category_name for line in lines if line.category_name))
        fields["expense_category"].final_value = ", ".join(names) or None
    await _rescale_line_items_to_total(invoice_id, fields, db)

    refreshed = (
        await db.execute(select(InvoiceField).where(InvoiceField.invoice_id == invoice_id))
    ).scalars().all()
    field_by_key = {f.field_key: f for f in refreshed}

    review_complete = True
    for field in field_by_key.values():
        if field.field_key not in REQUIRED_INVOICE_FIELD_KEYS:
            continue
        upd = payload_map.get(field.field_key)
        final_val = (upd.final_value if upd is not None else None)
        if final_val is None:
            final_val = field.final_value

        # Red tone (confidence <= 0) strictly requires a non-empty value
        if field.confidence <= Decimal("0.00"):
            if not final_val or not str(final_val).strip():
                review_complete = False
                break
                
        # Yellow/Orange fields (confidence < 90 but > 0) must be confirmed by the user
        if Decimal("0.00") < field.confidence < Decimal("90.00"):
            if upd is None or not upd.confirmed:
                review_complete = False
                break

    if review_complete and await _uncategorised_lines(invoice, lines, db):
        review_complete = False
    if review_complete and _asks_nights(invoice, lines):
        if not _nights_reviewed(field_by_key.get("nights"), payload_map.get("nights")):
            review_complete = False
    if review_complete and _needs_remarks(invoice, lines):
        review_complete = False

    if review_complete and invoice.duplicate_invoice_id and not invoice.duplicate_acknowledged:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate invoice flag must be acknowledged before review can be completed",
        )

    invoice.status = InvoiceStatus.REVIEWED if review_complete else InvoiceStatus.READY_FOR_REVIEW
    await _rebuild_open_claims_with(invoice_id, db)
    await db.commit()
    await db.refresh(invoice)
    return invoice


# Claims a bill can be taken off (and deleted from): a draft, one sent back to the employee, or a
# rejected one. Anything submitted and still in approval, approved or paid keeps its bills.
EDITABLE_CLAIM_STATUSES = (ClaimStatus.DRAFT, ClaimStatus.SENT_BACK)
INVOICE_REMOVABLE_CLAIM_STATUSES = (*EDITABLE_CLAIM_STATUSES, ClaimStatus.REJECTED)


async def _take_off_claims(invoice_id: int, db: AsyncSession, *, only_claim_id: int | None = None) -> None:
    """Takes the bill off its draft / sent-back / rejected claims (or just `only_claim_id`). A draft
    or sent-back claim's expense lines and totals are worked out again from the bills left on it;
    a rejected claim's record is kept as it was. Doesn't commit."""
    rows = (
        await db.execute(
            select(ClaimDraft)
            .join(ClaimInvoice, ClaimInvoice.claim_id == ClaimDraft.id)
            .where(ClaimInvoice.invoice_id == invoice_id, ClaimDraft.status.in_(INVOICE_REMOVABLE_CLAIM_STATUSES))
        )
    ).scalars().all()
    for claim in rows:
        if only_claim_id is not None and claim.id != only_claim_id:
            continue
        await db.execute(
            delete(ClaimInvoice).where(ClaimInvoice.claim_id == claim.id, ClaimInvoice.invoice_id == invoice_id)
        )
        if claim.status in EDITABLE_CLAIM_STATUSES:
            remaining = (
                await db.execute(select(ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id == claim.id))
            ).scalars().all()
            await _rebuild_claim_expenses(claim, list(remaining), db)


async def release_invoice_from_draft(invoice_id: int, user_id: int, db: AsyncSession) -> Invoice:
    """Takes an invoice off its claim, so it's back with the bills that can go on a new one: from a
    draft, a claim sent back to the employee (its totals are worked out again from the bills left
    on it), or a rejected claim (kept as it was — every rejected claim lets go of the bill). A
    claim that's submitted, in approval, approved or paid keeps its bills."""
    invoice = _ensure_invoice_owner(await db.get(Invoice, invoice_id), user_id)
    claim_id, claim_reference, claim_status = await get_invoice_claim_link(invoice_id, db)
    if claim_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This invoice isn't attached to any claim.")
    if claim_status not in INVOICE_REMOVABLE_CLAIM_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This invoice can only be taken off a draft, sent-back or rejected claim — "
                f"{claim_reference or f'claim #{claim_id}'} is {claim_status.value.replace('_', ' ').title()}."
            ),
        )
    if claim_status == ClaimStatus.REJECTED:
        await _take_off_claims(invoice_id, db)  # every rejected claim it was on
    else:
        await _take_off_claims(invoice_id, db, only_claim_id=claim_id)
    await db.commit()
    await db.refresh(invoice)
    return invoice


async def delete_invoice(invoice_id: int, user_id: int, db: AsyncSession) -> None:
    invoice = _ensure_invoice_owner(await db.get(Invoice, invoice_id), user_id)

    # A rejected or sent-back claim lets go of its invoices (a sent-back one has its totals worked
    # out again without it); a draft's must be taken off it first, and a claim that's submitted,
    # in approval, approved or paid keeps its invoices.
    blocking = (
        await db.execute(
            select(ClaimInvoice.claim_id, ClaimDraft.claim_reference, ClaimDraft.status)
            .join(ClaimDraft, ClaimDraft.id == ClaimInvoice.claim_id)
            .where(
                ClaimInvoice.invoice_id == invoice_id,
                ClaimDraft.status.not_in((ClaimStatus.REJECTED, ClaimStatus.SENT_BACK)),
            )
        )
    ).first()
    if blocking is not None:
        name = blocking[1] or f"claim #{blocking[0]}"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"This invoice is in the draft {name}. Remove it from the draft before deleting."
                if blocking[2] == ClaimStatus.DRAFT
                else f"This invoice is on {name}, which is {blocking[2].value.replace('_', ' ').lower()}. "
                "It can be deleted if the claim is sent back or rejected."
            ),
        )

    # Off its sent-back claims (totals worked out again) and rejected ones (kept as they were),
    # so the FK to this invoice doesn't block the delete below.
    await _take_off_claims(invoice_id, db)
    await db.execute(delete(ClaimInvoice).where(ClaimInvoice.invoice_id == invoice_id))

    # Clear other invoices' duplicate flag pointing at this one before it disappears.
    referring = (
        await db.execute(select(Invoice).where(Invoice.duplicate_invoice_id == invoice_id))
    ).scalars().all()
    for other in referring:
        other.duplicate_invoice_id = None

    await db.execute(delete(InvoiceField).where(InvoiceField.invoice_id == invoice_id))
    await db.execute(delete(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice_id))

    storage_path = invoice.storage_path
    await db.delete(invoice)
    await db.commit()

    try:
        await file_storage.delete(storage_path)
    except Exception:  # noqa: BLE001 — the invoice is gone either way; an orphaned file is only logged
        logger.warning("Could not remove invoice file %s from storage", storage_path, exc_info=True)


async def find_duplicate_invoice(invoice_id: int, db: AsyncSession) -> int | None:
    fields = {
        field.field_key: field.final_value or field.original_value
        for field in (
            await db.execute(select(InvoiceField).where(InvoiceField.invoice_id == invoice_id))
        ).scalars()
    }
    keys = ("vendor_name", "invoice_date", "grand_total")
    if not all(fields.get(key) for key in keys):
        return None

    candidate_ids = (
        await db.execute(select(Invoice.id).where(Invoice.id != invoice_id))
    ).scalars().all()
    for candidate_id in candidate_ids:
        candidate_fields = {
            field.field_key: field.final_value or field.original_value
            for field in (
                await db.execute(select(InvoiceField).where(InvoiceField.invoice_id == candidate_id))
            ).scalars()
        }
        if all(candidate_fields.get(key) == fields[key] for key in keys):
            return candidate_id
    return None


def _category_limit_field(category_name: str) -> str | None:
    normalized = category_name.lower()
    if "hotel" in normalized or "accommodation" in normalized or "stay" in normalized:
        return "hotel"
    if "food" in normalized or "meal" in normalized:
        return "food"
    if "incidental" in normalized:
        return "incidental"
    if "day" in normalized:
        return "day_visit"
    return None


def _dedicated_exception_type(category_name: str) -> str | None:
    """The one dedicated exception type a category has its own approval chain for, derived
    purely from the category name — the single place this mapping is computed. Both
    _build_claim_expenses (below) and ClaimExpenseOut.exception_type (read back by
    ExceptionRequestModal.jsx, which no longer re-derives its own guess) use this, so the
    frontend and backend can no longer disagree on which type an exception request should use.
    None means there's no dedicated chain — callers fall back to a generic f"{category}_DEVIATION".
    """
    normalized = (category_name or "").lower()
    if "hotel" in normalized or "accommodation" in normalized or "stay" in normalized:
        return "ROOM_RENT_DEVIATION"
    if "food" in normalized or "meal" in normalized:
        return "FOOD_DEVIATION"
    if "incidental" in normalized:
        return "INCIDENTAL_DEVIATION"
    if "train" in normalized:
        return "TRAIN_TATKAL"
    if "air" in normalized or "flight" in normalized:
        return "AIR_TRAVEL_L5_L6"
    if "taxi" in normalized or "conveyance" in normalized:
        return "HIRED_TAXI_UNAUTHORIZED"
    return None


async def _is_twin_sharing_active(claim: ClaimDraft, db: AsyncSession) -> bool:
    if not claim.destination_city or not claim.departure_date or not claim.return_date:
        return False
        
    user = await db.get(User, claim.employee_user_id)
    if not user or not user.employee_id:
        return False
    employee = await db.get(Employee, user.employee_id)
    if not employee or not employee.impact_level_id:
        return False
    # Both levels as the policy version governing the trip has them.
    impact = await policy_level(employee.impact_level_id, claim.departure_date, db)
    if not impact or not impact.twin_sharing_mandatory:
        return False

    # Only a colleague's stay can mean a shared room — the employee's own other claims for the
    # same trip (say food on one, the hotel on another) never halve their cap.
    query = select(ClaimDraft).where(
        and_(
            ClaimDraft.id != claim.id,
            ClaimDraft.employee_user_id != claim.employee_user_id,
            ClaimDraft.destination_city == claim.destination_city,
            ClaimDraft.departure_date <= claim.return_date,
            ClaimDraft.return_date >= claim.departure_date,
            ClaimDraft.status.in_([ClaimStatus.IN_APPROVAL, ClaimStatus.PAID, ClaimStatus.READY_FOR_PAYMENT])
        )
    )
    candidates = (await db.execute(query)).scalars().all()
    
    for cand in candidates:
        if cand.employee_user_id == claim.employee_user_id:
            continue
        cand_user = await db.get(User, cand.employee_user_id)
        if not cand_user or not cand_user.employee_id:
            continue
        cand_emp = await db.get(Employee, cand_user.employee_id)
        if not cand_emp or not cand_emp.impact_level_id:
            continue
        cand_impact = await policy_level(cand_emp.impact_level_id, claim.departure_date, db)
        if not cand_impact:
            continue
        if cand_impact.twin_sharing_mandatory:
            return True
            
    return False


# Mirrors the state-code table Gemini is instructed to use for place_of_supply (see
# invoice_gemini_extraction.EXTRACTION_PROMPT) — lets the policy-check screen show a readable
# state name instead of the raw 2-digit GST code.
_GST_STATE_NAMES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "25": "Daman & Diu", "26": "Dadra & Nagar Haveli", "27": "Maharashtra", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman & Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "97": "Other Territory",
}


async def _claim_invoice_breakdown(
    invoice_ids: list[int], db: AsyncSession, *, day_visit: bool = False
) -> dict[str, list[dict]]:
    """Per-category list of the invoices (vendor + place) behind a ClaimExpense's total.

    ClaimExpense rows are aggregated across every invoice sharing a category (see
    _build_claim_expenses below), so the policy-check screen needs this separately to show an
    employee which actual invoice/vendor/place a flagged category's amount came from. On a day
    visit, food and incidentals are listed under Day Visit Expenses, as they're grouped there.
    """
    if not invoice_ids:
        return {}

    line_items = (
        await db.execute(
            select(InvoiceLineItem).where(
                InvoiceLineItem.invoice_id.in_(invoice_ids),
                InvoiceLineItem.is_blacklisted.is_(False),
            )
        )
    ).scalars().all()
    if not line_items:
        return {}

    invoices = (await db.execute(select(Invoice).where(Invoice.id.in_(invoice_ids)))).scalars().all()
    filenames = {inv.id: inv.original_filename for inv in invoices}

    fields = (
        await db.execute(
            select(InvoiceField).where(
                InvoiceField.invoice_id.in_(invoice_ids),
                InvoiceField.field_key.in_(["vendor_name", "place_of_supply"]),
            )
        )
    ).scalars().all()
    vendor_names: dict[int, str] = {}
    places: dict[int, str] = {}
    for field in fields:
        value = (field.final_value or field.original_value or "").strip()
        if not value:
            continue
        if field.field_key == "vendor_name":
            vendor_names[field.invoice_id] = value
        elif field.field_key == "place_of_supply":
            places[field.invoice_id] = _GST_STATE_NAMES.get(value, value)

    totals: dict[tuple[str, int], Decimal] = defaultdict(lambda: Decimal("0.00"))
    line_item_rows: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for item in line_items:
        category = _policy_group_name(item.category_name, day_visit)
        key = (category, item.invoice_id)
        totals[key] += item.total_amount
        line_item_rows[key].append({"description": item.description, "amount": item.total_amount})

    breakdown: dict[str, list[dict]] = defaultdict(list)
    for (category, invoice_id), amount in totals.items():
        breakdown[category].append(
            {
                "invoice_id": invoice_id,
                "vendor_name": vendor_names.get(invoice_id),
                "original_filename": filenames.get(invoice_id, ""),
                "place_of_supply": places.get(invoice_id),
                "amount": amount,
                "line_items": line_item_rows[(category, invoice_id)],
            }
        )
    return breakdown


async def _invoice_dates_and_nights(
    invoice_ids: list[int], db: AsyncSession
) -> tuple[dict[int, date | None], dict[int, int]]:
    """Each invoice's bill date and (hotel bills) number of nights, as reviewed (final value, else
    what extraction read)."""
    if not invoice_ids:
        return {}, {}
    rows = (
        await db.execute(
            select(InvoiceField).where(
                InvoiceField.invoice_id.in_(invoice_ids), InvoiceField.field_key.in_(("invoice_date", "nights"))
            )
        )
    ).scalars().all()
    dates: dict[int, date | None] = {}
    nights: dict[int, int] = {}
    for row in rows:
        value = str(row.final_value if row.final_value not in (None, "") else (row.original_value or "")).strip()
        if row.field_key == "invoice_date":
            try:
                dates[row.invoice_id] = date.fromisoformat(value[:10])
            except ValueError:
                dates[row.invoice_id] = None
        else:
            try:
                count = int(Decimal(value))
            except (InvalidOperation, ValueError):
                continue
            if count > 0:
                nights[row.invoice_id] = count
    return dates, nights


def _hotel_nights(invoice_ids: set[int], bill_nights: dict[int, int], claim: ClaimDraft) -> int:
    """Nights a hotel cap covers: the nights on the bills (a bill without them counts as 1), or —
    when no bill has them — the trip's nights (return − departure), at least 1."""
    known = [bill_nights[i] for i in invoice_ids if i in bill_nights]
    if known:
        return sum(known) + (len(invoice_ids) - len(known))
    if claim.departure_date and claim.return_date:
        return max((claim.return_date - claim.departure_date).days, 1)
    return 1


def _trip_nights(claim: ClaimDraft) -> int:
    """Nights away (return − departure), at least 1: what an incidental-expenses cap covers
    (policy Table 2, "IE / Night")."""
    if claim.departure_date and claim.return_date:
        return max((claim.return_date - claim.departure_date).days, 1)
    return 1


def _is_day_visit(claim: ClaimDraft) -> bool:
    """A travel claim for a trip that starts and ends on the same day, with no night stay. Its food
    and incidentals fall under the day-visit limit instead (policy Table 2, last column)."""
    return (
        getattr(claim, "reimbursement_category", None) == ReimbursementCategory.TRAVEL
        and getattr(claim, "departure_date", None) is not None
        and claim.departure_date == getattr(claim, "return_date", None)
    )


def _policy_group_name(category_name: str | None, day_visit: bool) -> str:
    """The claim expense a bill line counts toward: its own category, except that a day visit's
    food and incidentals count toward Day Visit Expenses."""
    name = category_name or "Uncategorised"
    if day_visit and _category_limit_field(name) in ("food", "incidental"):
        return CATEGORY_DAY_VISIT
    return name


def _pre_tax_amount(item: InvoiceLineItem) -> Decimal:
    """A line's amount before taxes, which room rent and food limits are checked on (policy 2.1).
    A line read without a taxable value counts in full."""
    return item.taxable_value if item.taxable_value and item.taxable_value > 0 else item.total_amount


def _conveyance_not_allowed(category_name: str | None, impact: ImpactLevel) -> bool:
    """Whether a local-conveyance expense is for a mode the traveller's level may not use (policy
    Table 1; Note 1: HRBP and CEO approve it). A ride whose mode isn't known (plain "Local
    Conveyance") is never flagged. A level whose mode list has none of the policy's mode names (set
    up before them) keeps the old rule: a taxi at Levels 4-6 without "Hired Taxi" in its list."""
    modes = list(impact.local_conveyance_modes or [])
    if any(mode in CONVEYANCE_MODES for mode in modes):
        mode = conveyance_mode_of(category_name)
        return mode is not None and mode not in modes
    normalized = (category_name or "").lower()
    return (
        ("taxi" in normalized or "local conveyance" in normalized)
        and impact.level_code.startswith(("L4", "L5", "L6"))
        and "Hired Taxi" not in modes
    )


async def _claimant_is_ceo(claim: ClaimDraft, db: AsyncSession) -> bool:
    """The CEO has no policy limits: nothing on their claims is capped or flagged as an exception."""
    from app.services.workflow_service import is_ceo_user

    return await is_ceo_user(getattr(claim, "employee_user_id", None), db)


# Trips without a bill, on the bills step of a travel claim (10/12/2026): in the employee's own car
# or on their two-wheeler (policy Note 2), paid by the km at their level's rate, or an auto, cab or
# public transport paid in cash, for the amount paid.
MAX_VEHICLE_TRIPS_PER_CLAIM = 50
VEHICLE_KINDS = {
    VEHICLE_FOUR_WHEELER: "four-wheeler",
    VEHICLE_TWO_WHEELER: "two-wheeler",
    VEHICLE_AUTO: "auto",
    VEHICLE_CAB: "local taxi",
    VEHICLE_PUBLIC_TRANSPORT: "public transport",
}
# The policy category each counts toward (Table 1's modes), else Local Conveyance. The policy needs
# a bill for every cab, so cabs without one are their own expense, CAB_WITHOUT_BILL_NAME, flagged
# with the CAB_WITHOUT_BILL exception (filed under the cheapest cab mode, which every level has).
_TRIP_CATEGORY_NAMES = {
    VEHICLE_FOUR_WHEELER: (MODE_PERSONAL_VEHICLE, CATEGORY_CONVEYANCE),
    VEHICLE_TWO_WHEELER: (MODE_PERSONAL_VEHICLE, CATEGORY_CONVEYANCE),
    VEHICLE_AUTO: (MODE_AUTO, CATEGORY_CONVEYANCE),
    VEHICLE_PUBLIC_TRANSPORT: (MODE_PUBLIC_TRANSPORT, CATEGORY_CONVEYANCE),
    VEHICLE_CAB: (MODE_RIDE_ECONOMY, CATEGORY_CONVEYANCE),
}
CAB_WITHOUT_BILL = "CAB_WITHOUT_BILL"
# Shown as "Local Taxi" (the CAB mode) since 10/12/2026.
CAB_WITHOUT_BILL_NAME = "Local taxi without a bill"


async def vehicle_rates(user_id: int, on_date: date, db: AsyncSession) -> dict:
    """What an employee is paid per km in their own car / on a two-wheeler on `on_date`: their
    level's vehicle_rate_4w / vehicle_rate_2w in the policy version in effect that day (None when
    it has none). Someone without a level gets the rate every level of that version shares, when
    they all share one. `allowed` is False when Personal Vehicle isn't one of their level's
    conveyance modes and that exception is switched on — a claim with it then needs an exception,
    as for any other mode (_build_claim_expenses). `cab_needs_exception`: a cab without a bill
    raises CAB_WITHOUT_BILL (switched on, and not the CEO's claim)."""
    from app.services.workflow_service import is_ceo_user

    user = await db.get(User, user_id)
    employee = await db.get(Employee, user.employee_id) if user and user.employee_id else None
    level = await policy_level(employee.impact_level_id, on_date, db) if employee else None
    if level is not None:
        four, two = level.vehicle_rate_4w, level.vehicle_rate_2w
    else:
        four = two = None
        try:
            version = await get_active_policy_version(on_date, db)
        except HTTPException:
            version = None
        if version is not None:
            levels = (
                await db.execute(
                    select(ImpactLevel).where(
                        ImpactLevel.policy_version_id == version.id, ImpactLevel.is_deprecated.is_(False)
                    )
                )
            ).scalars().all()
            shared_4w = {lv.vehicle_rate_4w for lv in levels if lv.vehicle_rate_4w is not None}
            shared_2w = {lv.vehicle_rate_2w for lv in levels if lv.vehicle_rate_2w is not None}
            four = shared_4w.pop() if len(shared_4w) == 1 else None
            two = shared_2w.pop() if len(shared_2w) == 1 else None
    cfg = await get_workflow_config(db)
    is_ceo = await is_ceo_user(user_id, db)
    allowed = True
    if level is not None and _conveyance_not_allowed(MODE_PERSONAL_VEHICLE, level):
        allowed = not is_exception_enabled(cfg, "HIRED_TAXI_UNAUTHORIZED") or is_ceo
    return {
        "travel_date": on_date,
        "four_wheeler": four,
        "two_wheeler": two,
        "allowed": allowed,
        "cab_needs_exception": is_exception_enabled(cfg, CAB_WITHOUT_BILL) and not is_ceo,
    }


async def claim_vehicle_trips(claim_id: int, db: AsyncSession) -> list[ClaimVehicleTrip]:
    """A claim's trips without a bill, in the order they were entered."""
    return list(
        (
            await db.execute(
                select(ClaimVehicleTrip).where(ClaimVehicleTrip.claim_id == claim_id).order_by(ClaimVehicleTrip.id)
            )
        ).scalars().all()
    )


def _rates_day(claim: ClaimDraft) -> date:
    """The day whose policy prices a claim's own vehicle trips: the trip's start, else today."""
    return claim.departure_date or today_ist()


async def _save_vehicle_trips(claim: ClaimDraft, trips: list[VehicleTripIn], db: AsyncSession) -> None:
    """Replaces the claim's trips without a bill with these. Own car / two-wheeler: paid km × the
    claimant's rate in the policy in effect when the trip started (vehicle_rates) — worked out
    here, so that amount can't be typed in. Auto, cab, public transport: the amount paid, no km.
    Refuses (422) a trip without where it was from and to, without its km or amount, or one the
    policy has no rate for, and any on a claim other than a travel claim. Doesn't commit."""
    if trips and claim.reimbursement_category != ReimbursementCategory.TRAVEL:
        raise HTTPException(status_code=422, detail="Trips without a bill can only go on a travel claim")
    if len(trips) > MAX_VEHICLE_TRIPS_PER_CLAIM:
        raise HTTPException(
            status_code=422, detail=f"A claim can have at most {MAX_VEHICLE_TRIPS_PER_CLAIM} trips without a bill"
        )
    on_date = _rates_day(claim)
    rates: dict | None = None
    rows: list[ClaimVehicleTrip] = []
    for number, trip in enumerate(trips, start=1):
        label = f"Trip without a bill {number}" if len(trips) > 1 else "Trip without a bill"
        from_place, to_place = trip.from_place.strip(), trip.to_place.strip()
        if not from_place or not to_place:
            raise HTTPException(status_code=422, detail=f"{label}: fill in where you travelled from and to")
        km = rate = None
        if trip.vehicle_type in OWN_VEHICLES:
            if trip.distance_km is None:
                raise HTTPException(status_code=422, detail=f"{label}: fill in the km")
            km = trip.distance_km.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if km <= 0:
                raise HTTPException(status_code=422, detail=f"{label}: the distance must be more than 0 km")
            if rates is None:
                rates = await vehicle_rates(claim.employee_user_id, on_date, db)
            rate = rates["four_wheeler" if trip.vehicle_type == VEHICLE_FOUR_WHEELER else "two_wheeler"]
            if rate is None:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"{label}: the policy in effect on {format_date(on_date)} has no per-km rate "
                        f"for a {VEHICLE_KINDS[trip.vehicle_type]} at your level"
                    ),
                )
            amount = (km * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            if trip.amount is None:
                raise HTTPException(status_code=422, detail=f"{label}: fill in the amount you paid")
            amount = trip.amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if amount <= 0:
                raise HTTPException(status_code=422, detail=f"{label}: the amount must be more than ₹0")
        rows.append(
            ClaimVehicleTrip(
                claim_id=claim.id,
                from_place=from_place,
                to_place=to_place,
                distance_km=km,
                vehicle_type=trip.vehicle_type,
                rate_per_km=rate,
                amount=amount,
            )
        )
    # Only once every trip is fine: the claim's trips are replaced, never left half done.
    await db.execute(delete(ClaimVehicleTrip).where(ClaimVehicleTrip.claim_id == claim.id))
    db.add_all(rows)
    await db.flush()


async def _build_claim_expenses(
    claim: ClaimDraft, invoice_ids: list[int], db: AsyncSession
) -> tuple[list[ClaimExpense], dict]:
    grouped: dict[tuple[int | None, str], Decimal] = defaultdict(lambda: Decimal("0.00"))
    grouped_taxable: dict[tuple[int | None, str], Decimal] = defaultdict(lambda: Decimal("0.00"))
    gst_summary = {
        "taxable_value": Decimal("0.00"),
        "total_taxable_value": Decimal("0.00"),
        "cgst": Decimal("0.00"),
        "sgst": Decimal("0.00"),
        "igst": Decimal("0.00"),
        # Non-Indian-GST tax (foreign VAT/sales tax etc.) — kept separate from cgst/sgst/igst
        # below and deliberately excluded from itc_eligible_amount: it was never Indian GST
        # charged by a GST-registered vendor, so it can never be claimed as Input Tax Credit.
        "other_tax": Decimal("0.00"),
        "grand_total": Decimal("0.00"),
        "itc_eligible_amount": Decimal("0.00"),
    }
    line_items = (
        await db.execute(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id.in_(invoice_ids)))
    ).scalars().all()
    # Policy caps are per night (room rent, incidentals) / per day (food, day visit), so caps are
    # checked against each bill's own date and nights, not the claim's lump total.
    bill_dates, bill_nights = await _invoice_dates_and_nights(invoice_ids, db)
    per_day: dict[tuple[int | None, str], dict] = defaultdict(lambda: defaultdict(lambda: Decimal("0.00")))
    # Room rent and food limits are before taxes (policy 2.1).
    grouped_pre_tax: dict[tuple[int | None, str], Decimal] = defaultdict(lambda: Decimal("0.00"))
    per_day_pre_tax: dict[tuple[int | None, str], dict] = defaultdict(lambda: defaultdict(lambda: Decimal("0.00")))
    group_invoices: dict[tuple[int | None, str], set[int]] = defaultdict(set)
    # A trip with no night stay: its food and incidentals count toward the day-visit limit.
    day_visit = _is_day_visit(claim)
    day_visit_category_id = None
    if day_visit:
        try:
            found = await _find_category(CATEGORY_DAY_VISIT, db, travel_date=claim.departure_date)
        except HTTPException:
            found = None
        day_visit_category_id = found.id if found else None
    for item in line_items:
        gst_summary["taxable_value"] += item.taxable_value
        gst_summary["total_taxable_value"] += item.taxable_value
        gst_summary["cgst"] += item.cgst
        gst_summary["sgst"] += item.sgst
        gst_summary["igst"] += item.igst
        gst_summary["other_tax"] += item.other_tax
        gst_summary["grand_total"] += item.total_amount
        if not item.is_blacklisted:
            group_name = _policy_group_name(item.category_name, day_visit)
            if group_name == CATEGORY_DAY_VISIT and day_visit:
                key = (day_visit_category_id, group_name)
            else:
                key = (item.category_id, item.category_name or "Uncategorised")
            grouped[key] += item.total_amount
            grouped_taxable[key] += item.taxable_value
            grouped_pre_tax[key] += _pre_tax_amount(item)
            per_day[key][bill_dates.get(item.invoice_id)] += item.total_amount
            per_day_pre_tax[key][bill_dates.get(item.invoice_id)] += _pre_tax_amount(item)
            group_invoices[key].add(item.invoice_id)
            gst_summary["itc_eligible_amount"] += item.cgst + item.sgst + item.igst

    # Trips without a bill count toward their mode's category (_TRIP_CATEGORY_NAMES) — own vehicle
    # trips toward Personal Vehicle, as a fuel bill does; cabs as their own expense, which needs an
    # exception. No tax, so all of each is its value before tax.
    vehicle_trips = await claim_vehicle_trips(claim.id, db)
    trip_keys: dict[str, tuple[int | None, str]] = {}
    cab_key = None
    for trip in vehicle_trips:
        if trip.vehicle_type not in trip_keys:
            names = _TRIP_CATEGORY_NAMES.get(trip.vehicle_type, (CATEGORY_CONVEYANCE,))
            try:
                found = await _find_category(names, db, travel_date=_rates_day(claim))
            except HTTPException:
                found = None
            key = (found.id, found.name) if found is not None else (None, names[0])
            if trip.vehicle_type == VEHICLE_CAB:
                key = cab_key = (key[0], CAB_WITHOUT_BILL_NAME)
            trip_keys[trip.vehicle_type] = key
        key = trip_keys[trip.vehicle_type]
        for summary_key in ("taxable_value", "total_taxable_value", "grand_total"):
            gst_summary[summary_key] += trip.amount
        grouped[key] += trip.amount
        grouped_taxable[key] += trip.amount
        grouped_pre_tax[key] += trip.amount
        per_day[key][claim.departure_date] += trip.amount
        per_day_pre_tax[key][claim.departure_date] += trip.amount

    # Fetch user, employee and impact level (as the policy governing the trip has it) for
    # air/taxi eligibility checks
    user = await db.get(User, claim.employee_user_id)
    emp = None
    impact = None
    if user and user.employee_id:
        emp = await db.get(Employee, user.employee_id)
        if emp and emp.impact_level_id:
            impact = await policy_level(emp.impact_level_id, claim.departure_date, db)

    # Check if tatkal is present in any linked invoices
    has_tatkal = False
    if invoice_ids:
        tatkal_query = select(InvoiceField).where(
            InvoiceField.invoice_id.in_(invoice_ids),
            InvoiceField.field_key == "is_tatkal",
            InvoiceField.final_value == "true"
        )
        tatkal_fields = (await db.execute(tatkal_query)).scalars().all()
        has_tatkal = len(tatkal_fields) > 0

    has_train_expense = any(cat and "train" in cat.lower() for _, cat in grouped.keys())

    limit_row = await _resolve_limit_row(claim, db)
    twin_sharing_active = await _is_twin_sharing_active(claim, db)
    cfg = await get_workflow_config(db)
    # Which exception type each capped field's HARD_BLOCK/SOFT_FLAG actually surfaces as —
    # mirrors _dedicated_exception_type's hotel/food/incidental mapping (day_visit has no
    # dedicated chain there, but DAY_VISIT_EXTERNAL_MEETING is what detect_claim_exceptions
    # auto-raises for it, so that's the toggle this gate has to check).
    field_exception_types = {
        "hotel": "ROOM_RENT_DEVIATION",
        "food": "FOOD_DEVIATION",
        "incidental": "INCIDENTAL_DEVIATION",
        "day_visit": "DAY_VISIT_EXTERNAL_MEETING",
    }
    # Policy exceptions don't apply to relocation claims (for now) or general reimbursements
    # (there's no policy for them, so the wizard has no policy-check step), nor to anything the
    # CEO claims (the CEO has no limits): no caps, no flags.
    no_policy_checks = claim.reimbursement_category in (
        ReimbursementCategory.RELOCATION,
        ReimbursementCategory.GENERAL,
    ) or await _claimant_is_ceo(claim, db)
    expenses: list[ClaimExpense] = []
    for (category_id, category_name), amount in grouped.items():
        cap_amount = None
        policy_status = "OK"
        field = _category_limit_field(category_name)
        if no_policy_checks:
            expense = ClaimExpense(
                claim_id=claim.id,
                expense_category_id=category_id,
                category_name=category_name,
                amount=amount,
                taxable_value=grouped_taxable.get((category_id, category_name), Decimal("0.00")),
                cap_amount=None,
                policy_status="OK",
                exception_requested=False,
                exception_type=None,
            )
            db.add(expense)
            expenses.append(expense)
            continue
        if limit_row and field and is_exception_enabled(cfg, field_exception_types.get(field, field)):
            unit_cap = getattr(limit_row, f"{field}_cap")
            if twin_sharing_active and field == "hotel" and unit_cap:
                unit_cap = unit_cap / 2
            key = (category_id, category_name)
            if unit_cap is None:
                cap_amount = None
            elif field == "hotel":
                # Nightly cap × nights: the nights on the hotel bills (read at extraction,
                # correctable in review), or the trip's nights if no bill has them. Before taxes.
                nights = _hotel_nights(group_invoices[key], bill_nights, claim)
                cap_amount = unit_cap * nights
                policy_status, _ = check_cap(limit_row, field, grouped_pre_tax[key], override_cap=cap_amount)
            elif field == "incidental":
                # Per night of the trip, all bills together.
                cap_amount = unit_cap * _trip_nights(claim)
                policy_status, _ = check_cap(limit_row, field, amount, override_cap=cap_amount)
            else:
                # Daily cap, checked day by day (bills grouped by their bill date); flagged if any
                # one day goes over. The cap shown is the daily cap × the number of bill days.
                # Food is checked before taxes.
                days = per_day_pre_tax[key] if field == "food" else per_day[key]
                cap_amount = unit_cap * max(len(days), 1)
                for day_total in days.values():
                    day_status, _ = check_cap(limit_row, field, day_total, override_cap=unit_cap)
                    if day_status == "HARD_BLOCK" or (day_status == "SOFT_FLAG" and policy_status == "OK"):
                        policy_status = day_status

        # Override policy_status for non-cap policy exceptions
        normalized_cat = (category_name or "").lower()
        exc_type = None

        if (category_id, category_name) == cab_key:
            # Cabs paid in cash: the policy needs a bill for every cab.
            if is_exception_enabled(cfg, CAB_WITHOUT_BILL):
                policy_status = "SOFT_FLAG"
                exc_type = CAB_WITHOUT_BILL
        elif (
            has_tatkal
            and ("train" in normalized_cat or not has_train_expense)
            and is_exception_enabled(cfg, "TRAIN_TATKAL")
        ):
            policy_status = "HARD_BLOCK"
            exc_type = "TRAIN_TATKAL"
            has_train_expense = True  # Ensure it only applies once if miscategorized
        elif (
            ("air" in normalized_cat or "flight" in normalized_cat)
            and impact
            and is_exception_enabled(cfg, "AIR_TRAVEL_L5_L6")
        ):
            if impact.air_eligibility in (AirEligibility.NO, AirEligibility.CONDITIONAL):
                policy_status = "HARD_BLOCK"
                exc_type = "AIR_TRAVEL_L5_L6"
        elif (
            impact
            and is_exception_enabled(cfg, "HIRED_TAXI_UNAUTHORIZED")
            and _conveyance_not_allowed(category_name, impact)
        ):
            policy_status = "HARD_BLOCK"
            exc_type = "HIRED_TAXI_UNAUTHORIZED"

        if exc_type is None and policy_status in ("HARD_BLOCK", "SOFT_FLAG"):
            # Cap-driven categories use the type of the cap that flagged them (day visits too —
            # DAY_VISIT_EXTERNAL_MEETING has its own chain); anything else falls back to its
            # dedicated type, or the generic f"{category}_DEVIATION" (POLICY_EXCEPTION_GENERAL
            # chain). Stored on the expense, so submit and every later read use this one value.
            exc_type = (
                field_exception_types.get(field)
                or _dedicated_exception_type(category_name)
                or f"{(category_name or 'GENERAL').upper()}_DEVIATION"
            )

        expense = ClaimExpense(
            claim_id=claim.id,
            expense_category_id=category_id,
            category_name=category_name,
            amount=amount,
            taxable_value=grouped_taxable.get((category_id, category_name), Decimal("0.00")),
            cap_amount=cap_amount,
            policy_status=policy_status,
            exception_requested=False,
            exception_type=exc_type,
        )
        db.add(expense)
        expenses.append(expense)
    await db.flush()

    breakdown = await _claim_invoice_breakdown(invoice_ids, db, day_visit=day_visit)
    for expense in expenses:
        expense.invoice_breakdown = breakdown.get(expense.category_name, [])

    return expenses, gst_summary


async def _resolve_limit_row(claim: ClaimDraft, db: AsyncSession) -> ExpenseLimit | None:
    if not claim.departure_date or not claim.destination_city_group or not claim.employee_id:
        return None
    employee = await db.get(Employee, claim.employee_id)
    if not employee or not employee.impact_level_id:
        return None
    try:
        policy = await get_active_policy_version(claim.departure_date, db)
    except HTTPException:
        return None
    return await get_expense_limits(
        policy.id, employee.impact_level_id, claim.destination_city_group, db
    )


def _serialize_money_map(values: dict[str, Decimal]) -> dict[str, str]:
    return {key: str(value.quantize(Decimal("0.01"))) for key, value in values.items()}


async def assert_invoices_eligible_for_claim(
    invoice_ids: list[int],
    user_id: int,
    db: AsyncSession,
    *,
    exclude_claim_id: int | None = None,
    claim_category: ReimbursementCategory | None = None,
) -> None:
    for iid in invoice_ids:
        inv = await db.get(Invoice, iid)
        if inv is None:
            raise HTTPException(status_code=404, detail=f"Invoice {iid} not found")
        inv_label = inv.original_filename or f"Invoice {iid}"
        if inv.uploader_user_id != user_id:
            raise HTTPException(status_code=403, detail=f"{inv_label} cannot be linked to this claim")
        # Each claim type draws only from invoices tagged for it: Travel claims from Travel,
        # General Reimbursement from General, relocation claims (Travel Claim form, trip purpose
        # Relocation) from Relocation — the three never mix.
        if claim_category is not None and inv.reimbursement_category != claim_category:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"{inv_label} is a {inv.reimbursement_category.value.title()} invoice and cannot be "
                    f"added to a {claim_category.value.title()} claim"
                ),
            )
        if inv.status != InvoiceStatus.REVIEWED:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{inv_label} must complete review before it can be used on a claim",
            )
        if inv.duplicate_invoice_id and not inv.duplicate_acknowledged:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{inv_label} is flagged as a duplicate and must be acknowledged before claim use",
            )
        # Once an invoice has been on any claim — approved, in progress, or rejected — it's
        # retired from direct reuse. The only way to attach that same receipt to a new claim
        # is to re-upload the file (see store_invoice_upload, which clears a purely-rejected
        # history so the re-uploaded copy comes back available).
        conflicting_claim_id = (
            await db.execute(
                select(ClaimInvoice.claim_id)
                .join(ClaimDraft, ClaimDraft.id == ClaimInvoice.claim_id)
                .where(
                    ClaimInvoice.invoice_id == iid,
                    ClaimDraft.id != (exclude_claim_id if exclude_claim_id is not None else -1),
                )
            )
        ).scalars().first()
        if conflicting_claim_id is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"{inv_label} is already attached to claim #{conflicting_claim_id}. "
                    "Re-upload the file to use it on a new claim."
                ),
            )


async def trip_ids_on_claims(
    trip_ids: list[int], db: AsyncSession, *, exclude_claim_id: int | None = None
) -> dict[int, str]:
    """Which of these trips already sit on a claim — any claim but a rejected one (a deleted
    draft leaves no link behind) — mapped to one such claim's reference, for "not claimed yet"
    (Home, My Travel Requests) and the desk-cancel check. A trip can be on several claims; see
    trip_claim_references for all of them."""
    if not trip_ids:
        return {}
    query = (
        select(ClaimTrip.trip_id, ClaimDraft.id, ClaimDraft.claim_reference)
        .join(ClaimDraft, ClaimDraft.id == ClaimTrip.claim_id)
        .where(ClaimTrip.trip_id.in_(trip_ids), ClaimDraft.status != ClaimStatus.REJECTED)
    )
    if exclude_claim_id is not None:
        query = query.where(ClaimDraft.id != exclude_claim_id)
    rows = (await db.execute(query)).all()
    return {trip_id: reference or f"claim #{claim_id}" for trip_id, claim_id, reference in rows}


async def trip_claim_references(
    trip_ids: list[int], db: AsyncSession, *, exclude_claim_id: int | None = None
) -> dict[int, list[str]]:
    """Every claim (but a rejected one) each of these trips is already on, by reference — the
    claim form shows them ("Also on CLM-2026-0013") so a second claim for a trip is deliberate."""
    if not trip_ids:
        return {}
    query = (
        select(ClaimTrip.trip_id, ClaimDraft.id, ClaimDraft.claim_reference, ClaimDraft.status)
        .join(ClaimDraft, ClaimDraft.id == ClaimTrip.claim_id)
        .where(ClaimTrip.trip_id.in_(trip_ids), ClaimDraft.status != ClaimStatus.REJECTED)
        .order_by(ClaimDraft.id)
    )
    if exclude_claim_id is not None:
        query = query.where(ClaimDraft.id != exclude_claim_id)
    out: dict[int, list[str]] = defaultdict(list)
    for trip_id, claim_id, reference, claim_status in (await db.execute(query)).all():
        label = reference or ("an unfinished draft claim" if claim_status == ClaimStatus.DRAFT else f"claim #{claim_id}")
        if label not in out[trip_id]:
            out[trip_id].append(label)
    return dict(out)


async def assert_trips_claimable(trip_ids: list[int], claim_id: int, db: AsyncSession) -> None:
    """A trip can go on any number of claims until it's archived (the claim window, checked at
    submit), but never one the Travel Desk cancelled: refuse (409) that, naming it."""
    if not trip_ids:
        return
    cancelled = (
        await db.execute(
            select(TravelTrip.reference_id, TravelTrip.id).where(
                TravelTrip.id.in_(trip_ids), TravelTrip.status == TripStatus.CANCELLED
            )
        )
    ).first()
    if cancelled is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{cancelled[0] or f'Trip {cancelled[1]}'} was cancelled, so it can't be claimed.",
        )


async def assert_one_trip_per_claim(trip_ids: list[int], db: AsyncSession) -> None:
    """A claim covers one trip: every leg booked from one travel request (a round or multi-city
    trip's legs go together), or a single booking made without a request. Refuse (422) a claim
    that mixes trips, naming the ones to claim separately. Checked when a claim is saved, so one
    saved with several trips before this rule (26/11/2026) only has to drop them once it's edited."""
    ids = list(dict.fromkeys(trip_ids))
    if len(ids) < 2:
        return
    rows = (
        await db.execute(
            select(
                TravelTrip.id,
                TravelTrip.travel_request_id,
                TravelTrip.reference_id,
                TravelTrip.travel_request_reference,
            ).where(TravelTrip.id.in_(ids))
        )
    ).all()
    by_id = {row.id: row for row in rows}
    first = by_id.get(ids[0])
    if first is None:
        return  # an unknown trip is refused (404) when it's linked
    others: list[str] = []
    for trip_id in ids[1:]:
        row = by_id.get(trip_id)
        if row is None or (first.travel_request_id is not None and row.travel_request_id == first.travel_request_id):
            continue
        name = (
            trip_ref(row.travel_request_id, getattr(row, "travel_request_reference", None))
            if row.travel_request_id
            else (row.reference_id or f"Trip {row.id}")
        )
        if name not in others:
            others.append(name)
    if others:
        named = others[0] if len(others) == 1 else f"{', '.join(others[:-1])} and {others[-1]}"
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"A claim can cover one trip. Raise a separate claim for {named}.",
        )


async def trip_end_dates(trips: list, db: AsyncSession) -> dict[int, date]:
    """Each trip's to date — what its claim window is counted from: the last leg of the trip it
    belongs to (every leg booked from one travel request counts as one trip) or that request's
    return date, whichever is later. A trip booked on its own ends on its own date."""
    request_ids = {t.travel_request_id for t in trips if t.travel_request_id}
    returns: dict[int, date | None] = {}
    legs_by_request: dict[int, list[date]] = defaultdict(list)
    if request_ids:
        returns = dict(
            (
                await db.execute(
                    select(TravelRequest.id, TravelRequest.return_date).where(TravelRequest.id.in_(request_ids))
                )
            ).tuples().all()
        )
        # Not a leg cancelled since (a trip change removed it, or the desk cancelled it).
        legs = await db.execute(
            select(TravelTrip.travel_request_id, TravelTrip.travel_date).where(
                TravelTrip.travel_request_id.in_(request_ids), TravelTrip.status != TripStatus.CANCELLED
            )
        )
        for request_id, leg_date in legs.tuples().all():
            legs_by_request[request_id].append(leg_date)
    ends: dict[int, date] = {}
    for trip in trips:
        if not trip.travel_request_id:
            ends[trip.id] = trip.travel_date
            continue
        dates = [*legs_by_request.get(trip.travel_request_id, []), trip.travel_date]
        if returns.get(trip.travel_request_id):
            dates.append(returns[trip.travel_request_id])
        ends[trip.id] = max(dates)
    return ends


async def archived_trip_ids(trips: list, db: AsyncSession) -> set[int]:
    """Trips more than the archive window past their to date — no longer claimable."""
    cfg = await get_workflow_config(db)
    today = now_ist().date()
    return {
        trip_id
        for trip_id, end in (await trip_end_dates(trips, db)).items()
        if claim_lateness(end, cfg, today)[0] == CLAIM_ARCHIVED
    }


async def claim_trip_end(claim: ClaimDraft, db: AsyncSession) -> date | None:
    """The to date a travel claim is measured from: its booked trips' (the latest of them), or —
    with no trip — the return date on the claim."""
    trip_ids = (await db.execute(select(ClaimTrip.trip_id).where(ClaimTrip.claim_id == claim.id))).scalars().all()
    if trip_ids:
        trips = (await db.execute(select(TravelTrip).where(TravelTrip.id.in_(trip_ids)))).scalars().all()
        ends = list((await trip_end_dates(list(trips), db)).values())
        if ends:
            return max(ends)
    return claim.return_date


LATE_CLAIM_EXCEPTION = "LATE_CLAIM"
LATE_CLAIM_ITEM_NAME = "Late claim"


async def _has_late_claim_item(claim_id: int, db: AsyncSession) -> bool:
    from app.models.claim_workflow import ExceptionRequest, ExceptionRequestItem, ExceptionRequestStatus
    from app.services.workflow_service import ITEM_STATUS_DROPPED

    found = (
        await db.execute(
            select(ExceptionRequestItem.id)
            .join(ExceptionRequest, ExceptionRequest.id == ExceptionRequestItem.exception_request_id)
            .where(
                ExceptionRequest.claim_id == claim_id,
                ExceptionRequest.status != ExceptionRequestStatus.CANCELLED.value,
                ExceptionRequestItem.exception_type == LATE_CLAIM_EXCEPTION,
                ExceptionRequestItem.status.not_in((ExceptionRequestStatus.CANCELLED.value, ITEM_STATUS_DROPPED)),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return found is not None


async def claim_window_for(claim: ClaimDraft, expenses: list, cfg: dict, db: AsyncSession):
    """Where a travel claim stands against its trip's claim window, and — when it's late — its
    late-claim exception as an item shaped like a flagged expense (exception_type, category_name,
    amount, ...), so the submit modal, the exception request and a send-back treat it exactly like
    one. Returns (window, late item or None); (None, None) for other claims.

    Measured against today while the claim is a draft. A claim already submitted once keeps what
    was decided then: sent back and resubmitted, it isn't made late (or archived) by the time the
    fix took, and stays late only if it was raised late."""
    if getattr(claim, "reimbursement_category", None) != ReimbursementCategory.TRAVEL or getattr(
        claim, "is_exception_shell", False
    ):
        return None, None
    late_after, archive_after = claim_windows(cfg)
    trip_end = await claim_trip_end(claim, db)
    state, days = claim_lateness(trip_end, cfg, now_ist().date())
    if claim.status != ClaimStatus.DRAFT:
        state = CLAIM_LATE if await _has_late_claim_item(claim.id, db) else CLAIM_ON_TIME
    if state == CLAIM_LATE and await _claimant_is_ceo(claim, db):
        # The CEO has no limits, so a late claim isn't an exception for them (archiving still applies).
        state = CLAIM_ON_TIME
    window = {
        "status": state,
        "days_since_trip": days,
        "trip_end": trip_end.isoformat() if trip_end else None,
        "late_after_days": late_after,
        "archive_after_days": archive_after,
    }
    if state != CLAIM_LATE or not is_exception_enabled(cfg, LATE_CLAIM_EXCEPTION):
        return window, None
    late = SimpleNamespace(
        id=None,
        exception_type=LATE_CLAIM_EXCEPTION,
        category_name=LATE_CLAIM_ITEM_NAME,
        amount=sum((Decimal(str(e.amount)) for e in expenses), Decimal("0.00")),
        cap_amount=None,
        days_since_trip=days,
        trip_end=trip_end,
        exception_requested=False,
    )
    return window, late


def _assert_trip_dates_in_order(claim: Any) -> None:
    if claim.departure_date and claim.return_date and claim.return_date < claim.departure_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Return date must be on or after the departure date",
        )


def assert_claim_complete_for_submit(
    claim: ClaimDraft, invoice_ids: list[int], expenses: list, *, has_vehicle_trips: bool = False
) -> None:
    """What the claim wizards require before Submit, checked again here so a claim can't reach
    approvers half-filled: a travel claim needs its trip details (TravelClaimWizard's step 1 —
    a relocation claim takes its cities from the relocation approval and has no trip dates),
    and every claim needs at least one bill (on a travel claim, or a trip without a bill), adding up
    to more than ₹0."""
    if claim.reimbursement_category == ReimbursementCategory.TRAVEL:
        required = (
            ("trip_purpose", "Trip purpose"),
            ("office_location", "Office location"),
            ("from_city", "From city"),
            ("destination_city", "Destination city"),
            ("departure_date", "Departure date"),
            ("return_date", "Return date"),
        )
        missing = [
            label for key, label in required
            if getattr(claim, key) is None or not str(getattr(claim, key)).strip()
        ]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Fill in the trip details before submitting: {', '.join(missing)}",
            )
        _assert_trip_dates_in_order(claim)
    if not invoice_ids and not has_vehicle_trips:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Add at least one bill or trip without a bill to submit this claim"
                if claim.reimbursement_category == ReimbursementCategory.TRAVEL
                else "Add at least one bill to submit this claim"
            ),
        )
    total = sum((Decimal(str(expense.amount or 0)) for expense in expenses), Decimal("0"))
    if total <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "This claim adds up to ₹0, so there's nothing to reimburse"
                if has_vehicle_trips
                else "The bills on this claim add up to ₹0, so there's nothing to reimburse"
            ),
        )


async def create_or_update_claim_draft(
    payload: ClaimDraftIn, user_id: int, db: AsyncSession
) -> tuple[ClaimDraft, list[ClaimExpense], list[int], list[int]]:
    try:
        return await _create_or_update_claim_draft_impl(payload, user_id, db)
    except Exception as e:
        logger.exception("Error in create_or_update_claim_draft: %s", e)
        raise


async def delete_claim_draft(claim_id: int, user_id: int, db: AsyncSession) -> None:
    """Delete a claim that's still a DRAFT — anything further along (even SENT_BACK, since
    that's mid-approval-history, not a fresh draft) is refused. Frees up every invoice/trip
    it held (they simply become unlinked again, same as release_invoice_from_draft) and
    drops any exception requests on it — only a claim reopened after a send-back can still
    carry some (exceptions are raised at submit, never on a fresh draft)."""
    claim = await db.get(ClaimDraft, claim_id)
    if claim is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Claim not found")
    if claim.employee_user_id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot delete another employee's claim")
    if claim.status != ClaimStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only a draft claim can be deleted — this claim is {claim.status.value.replace('_', ' ').title()}.",
        )

    from app.models.claim_workflow import ClaimApprovalStage, ExceptionRequest

    # A claim that was ever submitted keeps its history — this also covers one left in DRAFT by
    # an edit after a send-back from before sent-back claims kept their status.
    ever_submitted = claim.claim_reference is not None or claim.submitted_at is not None or (
        await db.execute(select(ClaimApprovalStage.id).where(ClaimApprovalStage.claim_id == claim_id).limit(1))
    ).first() is not None
    if ever_submitted:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This claim has already been through approval, so it can't be deleted — its history is kept. "
                "Correct it and submit it again instead."
            ),
        )

    # claim_invoices, claim_trips, claim_expenses and exception_requests have no DB-level
    # ON DELETE CASCADE (NO ACTION), so they're removed explicitly; only claim_approval_stages
    # cascades at the DB level (and a DRAFT claim never has approval stages anyway).
    await db.execute(delete(ClaimInvoice).where(ClaimInvoice.claim_id == claim_id))
    await db.execute(delete(ClaimTrip).where(ClaimTrip.claim_id == claim_id))
    await db.execute(delete(ClaimExpense).where(ClaimExpense.claim_id == claim_id))
    await db.execute(delete(ClaimVehicleTrip).where(ClaimVehicleTrip.claim_id == claim_id))
    await db.execute(delete(ExceptionRequest).where(ExceptionRequest.claim_id == claim_id))
    await db.delete(claim)
    await db.commit()


# Marked by submit_claim when a claim is first submitted late (only a draft is marked).
_LATE_SUBMISSION_KEYS = ("is_late_submission", "late_by_days", "days_since_trip")


def late_submission_flags(report: dict | None) -> dict:
    """The late-submission marks on a claim's compliance report, kept when the report is rebuilt
    on save, so a late claim sent back and corrected still shows as late (resubmitting doesn't
    mark it again)."""
    return {key: value for key, value in (report or {}).items() if key in _LATE_SUBMISSION_KEYS}


async def _create_or_update_claim_draft_impl(
    payload: ClaimDraftIn, user_id: int, db: AsyncSession
) -> tuple[ClaimDraft, list[ClaimExpense], list[int], list[int]]:
    if len(payload.invoice_ids) > MAX_INVOICES_PER_CLAIM:
        raise HTTPException(
            status_code=400, detail=f"A claim session can include at most {MAX_INVOICES_PER_CLAIM} invoices"
        )

    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    claim = await db.get(ClaimDraft, payload.claim_id) if payload.claim_id else None
    if claim is None:
        claim = ClaimDraft(employee_user_id=user_id, employee_id=user.employee_id)
        db.add(claim)
        await db.flush()
    if claim.employee_user_id != user_id:
        raise HTTPException(status_code=403, detail="Cannot edit another employee's claim")
    if claim.status not in (ClaimStatus.DRAFT, ClaimStatus.SENT_BACK):
        raise HTTPException(status_code=409, detail="Only draft or sent-back claims can be edited")
    # A sent-back claim stays SENT_BACK while the employee corrects it (submit_claim accepts it
    # as-is) — flipping it to DRAFT would hide it from the approver who sent it back and let it
    # be deleted along with its approval history (see delete_claim_draft).

    # Relocation: started from its own form (New Claim -> Relocation Claim). It's its own claim
    # type (RELOCATION), raised against an approved relocation, with Relocation invoices only and
    # no trips; cities, travel type and project code come from that relocation approval.
    from app.services.relocation_service import RELOCATION_TRIP_PURPOSE, assert_usable_for_claim

    relocation = None
    if (
        payload.trip_purpose == RELOCATION_TRIP_PURPOSE
        or payload.reimbursement_category == ReimbursementCategory.RELOCATION
        or payload.relocation_request_id
    ):
        relocation = await assert_usable_for_claim(payload.relocation_request_id, user_id, db)
        relocation_details = relocation.details or {}
        payload = payload.model_copy(
            update={
                "reimbursement_category": ReimbursementCategory.RELOCATION,
                "trip_purpose": RELOCATION_TRIP_PURPOSE,
                "travel_type": relocation_details.get("travel_type") or "NON_PROJECT",
                "project_code": relocation_details.get("project_code"),
                "trip_ids": [],
                "from_city": relocation.origin_city,
                "destination_city": relocation.destination_city,
                "office_location": payload.office_location or relocation.destination_city,
            }
        )

    if payload.invoice_ids:
        await assert_invoices_eligible_for_claim(
            payload.invoice_ids,
            user_id,
            db,
            exclude_claim_id=claim.id,
            claim_category=payload.reimbursement_category,
        )
    await assert_trips_claimable(list(payload.trip_ids), claim.id, db)
    await assert_one_trip_per_claim(list(payload.trip_ids), db)
    _assert_trip_dates_in_order(payload)

    # Validated the same way _validate_request_details validates a travel request — the Travel
    # Claim wizard offers the identical admin-managed dropdowns (GET /travel-requests/options),
    # so a claim's travel_type/project_code/trip_purpose must resolve against the same active
    # TravelRequestOption rows. General Reimbursement never sends travel_type=PROJECT or a
    # trip_purpose, so this is a no-op for that wizard.
    from app.services.travel_request_service import _require_active_option

    type_val = (payload.travel_type or "NON_PROJECT").upper()
    if type_val not in {t.value for t in TravelRequestTravelType}:
        raise HTTPException(status_code=422, detail="Invalid travel_type")
    # A value the claim already has is kept as it is (it may have been renamed or retired since);
    # a new one must be an available option, and one an option was renamed from (say, from a trip
    # raised before the rename) is saved under the option's new name.
    if type_val == TravelRequestTravelType.PROJECT.value:
        if not payload.project_code or not payload.project_code.strip():
            raise HTTPException(status_code=422, detail="Project code is required for project travel")
        if payload.project_code != claim.project_code:
            payload = payload.model_copy(
                update={
                    "project_code": await _require_active_option(
                        TravelOptionType.PROJECT_CODE, payload.project_code, "Project code", db
                    )
                }
            )
    if payload.trip_purpose and payload.trip_purpose.strip() and payload.trip_purpose != claim.trip_purpose:
        payload = payload.model_copy(
            update={
                "trip_purpose": await _require_active_option(
                    TravelOptionType.TRIP_PURPOSE, payload.trip_purpose, "Trip purpose", db
                )
            }
        )

    # Set standard fields from payload
    exclude_keys = {"claim_id", "invoice_ids", "trip_ids", "vehicle_trips"}
    for key, value in payload.model_dump(exclude=exclude_keys).items():
        if hasattr(claim, key):
            setattr(claim, key, value)
    claim.relocation_request_id = relocation.id if relocation else None

    if payload.destination_city and payload.departure_date:
        claim.destination_city_group = await resolve_city_group(
            payload.destination_city, payload.departure_date, db
        )

    await db.execute(delete(ClaimInvoice).where(ClaimInvoice.claim_id == claim.id))
    await db.execute(delete(ClaimTrip).where(ClaimTrip.claim_id == claim.id))
    await db.execute(delete(ClaimExpense).where(ClaimExpense.claim_id == claim.id))
    for invoice_id in payload.invoice_ids:
        db.add(ClaimInvoice(claim_id=claim.id, invoice_id=invoice_id))
    for trip_id in payload.trip_ids:
        trip = await db.get(TravelTrip, trip_id)
        if trip is None:
            raise HTTPException(status_code=404, detail=f"Trip {trip_id} not found")
        if not user_may_attach_trip_to_claim(trip, user):
            raise HTTPException(status_code=403, detail=f"Trip {trip_id} cannot be linked to this claim")
        db.add(ClaimTrip(claim_id=claim.id, trip_id=trip_id))
    if payload.vehicle_trips is not None:
        await _save_vehicle_trips(claim, payload.vehicle_trips, db)

    expenses = await _rebuild_claim_expenses(claim, payload.invoice_ids, db)
    await db.commit()
    await db.refresh(claim)
    claim.vehicle_trips = await claim_vehicle_trips(claim.id, db)
    await annotate_expense_exceptions(claim, expenses, db)
    return claim, expenses, payload.invoice_ids, payload.trip_ids


async def _rebuild_claim_expenses(claim: ClaimDraft, invoice_ids: list[int], db: AsyncSession) -> list[ClaimExpense]:
    """The claim's expense lines and totals (compliance report) worked out again from these
    invoices — when a draft is saved, and when a bill is taken off a draft or sent-back claim.
    Doesn't commit."""
    await db.execute(delete(ClaimExpense).where(ClaimExpense.claim_id == claim.id))
    expenses, gst_summary = await _build_claim_expenses(claim, invoice_ids, db)
    exceptions = [
        {
            "category_name": expense.category_name,
            "amount": str(expense.amount),
            "cap_amount": str(expense.cap_amount) if expense.cap_amount is not None else None,
            "policy_status": expense.policy_status,
        }
        for expense in expenses
        if expense.policy_status != "OK"
    ]
    total_claimed = sum((expense.amount for expense in expenses), Decimal("0.00"))
    claim.compliance_report = {
        "exceptions": exceptions,
        "gst_summary": _serialize_money_map(gst_summary),
        "total_claimed": str(total_claimed),
        "net_payable": str(total_claimed - (claim.advance_received or Decimal("0"))),
        **late_submission_flags(claim.compliance_report),
    }
    return expenses


async def annotate_expense_exceptions(
    claim: ClaimDraft, expenses: list[ClaimExpense], db: AsyncSession, cfg: dict | None = None
) -> None:
    """Attach (transient, not persisted) what the wizard's submit modal needs per flagged
    expense: `exception_mode` (ALLOW/BLOCK, the Approval Matrix's "When flagged" setting),
    `exception_status` (its latest exception request's status, if any) and
    `exception_reason_required` — True while the claim is still editable and this expense has no
    approved exception for its current amount (an approved one survives a send-back only while
    the amount is unchanged).

    A claim's exception request on the shared route lists every exception on it: each expense
    then also gets its own exception's state there — `exception_status` (PENDING / SENT_BACK /
    APPROVED / REJECTED), `exception_reason` (the reason given, to edit after a send-back),
    `exception_comment` (why it was sent back or rejected) and `exception_decisions` (each
    approver's decision on it). A sent-back exception needs a fresh look before resubmitting (its
    reason is prefilled); one already accepted doesn't, while its amount is unchanged."""
    from app.models.claim_workflow import ExceptionApproval, ExceptionRequest, ExceptionRequestStatus
    from app.services.workflow_service import describe_exception_items, is_itemized_claim_request

    cfg = cfg or await get_workflow_config(db)
    window, late = await claim_window_for(claim, expenses, cfg, db)
    claim.claim_window = window
    claim.late_claim = late
    if late is not None:
        expenses = [*expenses, late]
    requests = (
        await db.execute(
            select(ExceptionRequest)
            .where(
                ExceptionRequest.claim_id == claim.id,
                ExceptionRequest.status != ExceptionRequestStatus.CANCELLED.value,
            )
            .order_by(ExceptionRequest.id)
        )
    ).scalars().all()
    editable = claim.status in (ClaimStatus.DRAFT, ClaimStatus.SENT_BACK)
    itemized = [req for req in requests if is_itemized_claim_request(req)]
    items: list[dict] = []
    if itemized:
        current = itemized[-1]
        steps = (
            await db.execute(select(ExceptionApproval).where(ExceptionApproval.exception_request_id == current.id))
        ).scalars().all()
        items = [i for i in await describe_exception_items(current, list(steps), db) if i["status"] != "DROPPED"]
    for expense in expenses:
        exc_type = expense.exception_type
        expense.exception_item_id = None
        expense.exception_reason = None
        expense.exception_comment = None
        expense.exception_decisions = []
        item = next(
            (i for i in items if i["exception_type"] == exc_type and i["category_name"] == expense.category_name),
            None,
        )
        if exc_type and item is not None:
            same_amount = item["claimed_amount"] is not None and Decimal(item["claimed_amount"]) == Decimal(
                str(expense.amount)
            )
            expense.exception_mode = exception_submission_mode(cfg, exc_type)
            expense.exception_item_id = item["item_id"]
            expense.exception_status = item["status"]
            expense.exception_reason = item["reason"]
            expense.exception_decisions = item["decisions"]
            if item["status"] in (ExceptionRequestStatus.SENT_BACK.value, ExceptionRequestStatus.REJECTED.value):
                expense.exception_comment = item["decision_comment"]
            expense.exception_reason_required = editable and (
                item["status"] == ExceptionRequestStatus.SENT_BACK.value or not same_amount
            )
            continue
        latest = None
        for req in requests:
            if is_itemized_claim_request(req):
                continue
            # Requests raised before per-expense tracking have no category — match on type.
            if req.exception_type == exc_type and req.expense_category_name in (None, expense.category_name):
                latest = req
        approved_for_amount = (
            latest is not None
            and latest.status == ExceptionRequestStatus.APPROVED.value
            and latest.claimed_amount is not None
            and Decimal(str(latest.claimed_amount)) == Decimal(str(expense.amount))
        )
        expense.exception_mode = exception_submission_mode(cfg, exc_type) if exc_type else None
        expense.exception_status = latest.status if latest is not None else None
        expense.exception_reason_required = bool(exc_type) and editable and not approved_for_amount


async def get_claim_bundle(
    claim_id: int, user_id: int, db: AsyncSession
) -> tuple[ClaimDraft, list[ClaimExpense], list[int], list[int]]:
    claim = await db.get(ClaimDraft, claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    if claim.employee_user_id != user_id:
        raise HTTPException(status_code=403, detail="Cannot view another employee's claim")
    expenses = (
        await db.execute(select(ClaimExpense).where(ClaimExpense.claim_id == claim_id))
    ).scalars().all()
    invoice_ids = (
        await db.execute(select(ClaimInvoice.invoice_id).where(ClaimInvoice.claim_id == claim_id))
    ).scalars().all()
    trip_ids = (
        await db.execute(select(ClaimTrip.trip_id).where(ClaimTrip.claim_id == claim_id))
    ).scalars().all()

    claim.vehicle_trips = await claim_vehicle_trips(claim_id, db)
    breakdown = await _claim_invoice_breakdown(invoice_ids, db, day_visit=_is_day_visit(claim))
    for expense in expenses:
        expense.invoice_breakdown = breakdown.get(expense.category_name, [])
        if expense.exception_type is None and expense.policy_status != "OK":
            # Rows saved before exception_type was stored — best-effort fallback from the name.
            expense.exception_type = _dedicated_exception_type(expense.category_name) or (
                f"{(expense.category_name or 'GENERAL').upper()}_DEVIATION"
            )
    await annotate_expense_exceptions(claim, expenses, db)

    return claim, expenses, invoice_ids, trip_ids


async def list_claims(
    user_id: int,
    db: AsyncSession,
    *,
    employee_user_id: int | None = None,
    limit: int = 200,
) -> list[ClaimDraft]:
    target_user_id = employee_user_id or user_id
    query = select(ClaimDraft).where(
        ClaimDraft.employee_user_id == target_user_id,
        ClaimDraft.is_exception_shell.is_(False),
    )
    if target_user_id != user_id:
        query = query.where(ClaimDraft.status != ClaimStatus.DRAFT.value)
    query = query.order_by(ClaimDraft.created_at.desc()).limit(limit)
    return (await db.execute(query)).scalars().all()


async def list_claims_all(
    db: AsyncSession,
    *,
    viewer_user_id: int | None = None,
    limit: int | None = None,
) -> list[ClaimDraft]:
    # Drafts are private scratch data until the owner submits them — exclude everyone
    # else's drafts from this org-wide listing, same rule list_claims already applies.
    # Exception-request shell claims are plumbing, not real claims — never listed here.
    query = select(ClaimDraft).where(ClaimDraft.is_exception_shell.is_(False))
    if viewer_user_id is not None:
        query = query.where(
            or_(
                ClaimDraft.status != ClaimStatus.DRAFT.value,
                ClaimDraft.employee_user_id == viewer_user_id,
            )
        )
    else:
        query = query.where(ClaimDraft.status != ClaimStatus.DRAFT.value)
    # Every claim by default — All Claims shows the whole history. A caller can still cap it.
    query = query.order_by(ClaimDraft.created_at.desc())
    if limit is not None:
        query = query.limit(limit)
    return (await db.execute(query)).scalars().all()


# A General Reimbursement's purpose (stored as `description`) and remarks, given on the Submit step:
# the purpose is required.
GENERAL_DESCRIPTION_MAX = 500
GENERAL_REMARKS_MAX = 1000


def clean_general_details(
    description: str | None, remarks: str | None, *, current: ClaimDraft | None = None
) -> tuple[str, str | None]:
    """(description, remarks) for a General Reimbursement claim being submitted. Either left out
    (None) keeps what the claim already has — a sent-back claim resubmitted. The description is
    required; remarks may be empty."""
    if description is None and current is not None:
        description = current.description
    if remarks is None and current is not None:
        remarks = current.remarks
    description = (description or "").strip()
    remarks = (remarks or "").strip() or None
    if not description:
        raise HTTPException(status_code=422, detail="Add the purpose of this reimbursement")
    if len(description) > GENERAL_DESCRIPTION_MAX:
        raise HTTPException(
            status_code=422, detail=f"Keep the purpose under {GENERAL_DESCRIPTION_MAX} characters"
        )
    if remarks and len(remarks) > GENERAL_REMARKS_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the remarks under {GENERAL_REMARKS_MAX} characters")
    return description, remarks


async def submit_claim(
    claim_id: int,
    user_id: int,
    db: AsyncSession,
    exception_reasons: list[dict] | None = None,
    undertaking_accepted: bool = False,
    description: str | None = None,
    remarks: str | None = None,
) -> ClaimDraft:
    """Submit a draft (or sent-back) claim. Every flagged expense still needing an exception
    must come with a reason in `exception_reasons` ({exception_type, category_name, reason}) —
    the wizard's submit modal collects one per flagged expense (a sent-back one keeps its reason
    unless a new one is given). Together they become the claim's one exception request, an item
    per exception, raised here and nowhere else, so an unsubmitted claim never has one. A claim
    with any exception skips the normal approval stages: the shared claim exception route is its
    approval, and it goes to Finance once the last step accepts every exception; any rejection
    rejects the whole claim, a send-back returns it to the employee (see
    workflow_service.raise_claim_exception_request / decide_claim_exception_items). A claim with
    no exceptions takes the normal approval chain."""
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    claim, expenses, invoice_ids, trip_ids = await get_claim_bundle(claim_id, user_id, db)
    if claim.status not in (ClaimStatus.DRAFT, ClaimStatus.SENT_BACK):
        raise HTTPException(status_code=409, detail="Only draft or sent-back claims can be submitted")
    assert_claim_complete_for_submit(
        claim, invoice_ids, expenses, has_vehicle_trips=bool(getattr(claim, "vehicle_trips", None))
    )
    await assert_trips_claimable(list(trip_ids), claim.id, db)
    if invoice_ids:
        await assert_invoices_eligible_for_claim(
            list(invoice_ids),
            user_id,
            db,
            exclude_claim_id=claim.id,
            claim_category=claim.reimbursement_category,
        )

    if claim.reimbursement_category == ReimbursementCategory.GENERAL:
        claim.description, claim.remarks = clean_general_details(description, remarks, current=claim)

    # Every claim is paid into the employee's bank account, given on the Submit step (14/12/2026).
    from app.services.bank_details_service import assert_ready_to_submit

    await assert_ready_to_submit(claim.employee_user_id, db)

    relocation = None
    if claim.reimbursement_category == ReimbursementCategory.RELOCATION:
        from app.services.relocation_service import assert_usable_for_claim

        relocation = await assert_usable_for_claim(claim.relocation_request_id, user_id, db)
        if not undertaking_accepted:
            raise HTTPException(
                status_code=422,
                detail="Accept the relocation undertaking to submit this claim",
            )

    cfg = await get_workflow_config(db)
    window = getattr(claim, "claim_window", None) or {}
    if window.get("status") == CLAIM_ARCHIVED:
        raise HTTPException(
            status_code=422,
            detail=(
                f"This trip ended {window['days_since_trip']} days ago, more than "
                f"{window['archive_after_days']} days, so it's archived and can no longer be claimed."
            ),
        )
    late = getattr(claim, "late_claim", None)
    if late is not None:
        # The whole claim's late-claim exception goes through the same reasons, request and
        # send-back handling as a flagged expense's.
        expenses = [*expenses, late]
        if late.exception_reason_required and late.exception_mode == EXCEPTION_SUBMISSION_BLOCK:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This trip ended {late.days_since_trip} days ago, more than {window['late_after_days']} "
                    "days, and policy doesn't allow late claims."
                ),
            )
    needing = [expense for expense in expenses if expense.exception_reason_required]
    blocked = [
        expense for expense in needing
        if exception_submission_mode(cfg, expense.exception_type) == EXCEPTION_SUBMISSION_BLOCK
    ]
    if blocked:
        names = ", ".join(expense.category_name for expense in blocked)
        cab_only = all(expense.exception_type == CAB_WITHOUT_BILL for expense in blocked)
        raise HTTPException(
            status_code=409,
            detail=f"Policy doesn't allow submitting these expenses, even with an exception: {names}. "
            + (
                "Remove the local taxi trips without a bill to submit the claim."
                if cab_only
                else "Remove their invoices to submit the claim."
            ),
        )
    reasons: dict[tuple[str, str], str] = {}
    for item in exception_reasons or []:
        key = (str(item.get("exception_type") or ""), str(item.get("category_name") or ""))
        reasons[key] = str(item.get("reason") or "").strip()
    # An exception sent back (or already accepted on a request the employee is resubmitting)
    # keeps the reason it was given unless a new one is typed.
    for expense in expenses:
        key = (expense.exception_type, expense.category_name)
        if expense.exception_type and not reasons.get(key) and getattr(expense, "exception_reason", None):
            reasons[key] = expense.exception_reason.strip()
    missing = [
        expense.category_name
        for expense in needing
        if len(reasons.get((expense.exception_type, expense.category_name), ""))
        < CLAIM_EXCEPTION_REASON_MIN_CHARS
    ]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"Give a reason of at least {CLAIM_EXCEPTION_REASON_MIN_CHARS} characters for each "
            f"policy exception: {', '.join(missing)}",
        )

    if trip_ids:
        flights = (
            await db.execute(
                select(TravelTrip).where(
                    TravelTrip.id.in_(trip_ids),
                    TravelTrip.mode == TravelMode.FLIGHT,
                )
            )
        ).scalars().all()
        missing_bp = []
        for trip in flights:
            if not user_may_attach_trip_to_claim(trip, user):
                raise HTTPException(
                    status_code=403,
                    detail=f"Trip {trip.id} is not yours to submit on this claim",
                )
            if not (trip.boarding_pass_path or "").strip():
                missing_bp.append(trip.reference_id)
        if missing_bp:
            refs = ", ".join(missing_bp)
            raise HTTPException(
                status_code=422,
                detail=(
                    "Boarding pass upload is mandatory for all linked flight trips before claim submission. "
                    f"Missing for: {refs}"
                ),
            )
    if window.get("status") == CLAIM_LATE and claim.status == ClaimStatus.DRAFT:
        rep = dict(claim.compliance_report or {})
        rep["is_late_submission"] = True
        rep["late_by_days"] = window["days_since_trip"] - window["late_after_days"]
        rep["days_since_trip"] = window["days_since_trip"]
        claim.compliance_report = rep

    claim.submitted_at = _now()
    if relocation is not None:
        from app.services.relocation_service import render_undertaking

        # Saved exactly as accepted — with this claim's origin, destination and amount.
        claim.undertaking_accepted_at = claim.submitted_at
        claim.undertaking_text = render_undertaking(
            relocation.origin_city,
            relocation.destination_city,
            sum((Decimal(str(e.amount)) for e in expenses), Decimal("0")),
        )
    # Anything still pending here predates exceptions-on-submit (raised mid-wizard on a draft) —
    # superseded by the reasons given now.
    await cancel_pending_claim_exceptions(claim.id, "Superseded by the reason given at submission.", db)

    # Resubmitting after an exception approver sent some exceptions back: the same request picks up
    # at that approver's step (see resume_claim_exception_request) — unless the claim changed
    # beyond those exceptions (a new one, or an accepted one's amount), then it starts afresh.
    resubmitting = await claim_exception_request_awaiting_resubmit(claim.id, db)
    plan = None
    if resubmitting is not None:
        from app.services.workflow_service import _load_exception_items

        plan = plan_claim_exception_resume(await _load_exception_items(resubmitting.id, db), expenses)
        if plan is None:
            await close_claim_exception_request(
                resubmitting, "Started again: the claim changed after its exceptions were sent back.", db
            )
    covered_by_resubmitted = (
        {(e.exception_type, e.category_name) for e in expenses if getattr(e, "exception_item_id", None)}
        if resubmitting is not None and plan is None
        else set()
    )
    to_raise = (
        []
        if plan is not None
        else [
            e
            for e in expenses
            if e.exception_type
            and (e.exception_reason_required or (e.exception_type, e.category_name) in covered_by_resubmitted)
        ]
    )
    # Both set the claim reference used in the notifications below.
    if any(expense.exception_type for expense in expenses):
        # A claim with policy exceptions is approved by its exception approvers alone and then
        # goes to Finance — it skips the normal approval stages entirely.
        await init_claim_exception_route(
            claim, db, exceptions_pending=bool(to_raise) or bool(plan and plan["remaining"])
        )
    else:
        await init_claim_approval_chain(claim, db)
    if plan is not None:
        await resume_claim_exception_request(claim, resubmitting, plan, reasons, cfg, db)
    elif to_raise:
        await raise_claim_exception_request(
            claim,
            items=[
                {
                    "exception_type": e.exception_type,
                    "category_name": e.category_name,
                    "amount": e.amount,
                    "cap_amount": getattr(e, "cap_amount", None),
                    "reason": reasons[(e.exception_type, e.category_name)],
                }
                for e in to_raise
            ],
            cfg=cfg,
            db=db,
        )
    for expense in to_raise:
        expense.exception_requested = True
    if to_raise:
        claim_ref = claim.claim_reference or f"CLM-{claim.id}"
        count = len(to_raise)
        await create_notification(
            user_id=claim.employee_user_id,
            title=f"Exception{'s' if count > 1 else ''} sent for approval: {claim_ref}",
            body=(
                f"{count} policy exception{'s were' if count > 1 else ' was'} sent to approvers with your claim. "
                "Once every exception is approved, the claim goes to Finance for payment."
            ),
            link=f"/claims/{claim.id}",
            category=NotificationCategory.EXCEPTION.value,
            db=db,
        )
    await db.commit()
    await db.refresh(claim)
    # The manager's budget alert isn't part of submitting: the submit endpoint runs it once the
    # employee has their answer (budget_check_after_submit).
    return claim


async def budget_check_after_submit(employee_user_id: int, claim_id: int) -> None:
    """The manager's team-budget alert after a claim is submitted. Runs as a background task once
    the response has gone, so in its own session (the request's is closed by then); it commits its
    own notification. A failure is logged, never shown to the employee."""
    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            await check_and_notify_budget_threshold(employee_user_id, db)
    except Exception:
        logger.exception("Budget threshold check failed for claim %s", claim_id)
