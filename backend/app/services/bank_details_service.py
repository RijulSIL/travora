"""An employee's bank account for their reimbursements: the account holder's name, the bank, the
account number, the IFSC and a copy of a cancelled cheque or the passbook's front page (asked for on
14/12/2026). Every claim — travel, general or relocation — needs them to be submitted. They're asked
for on the Submit step of the first claim and saved for the person, so every later claim already has
them; they can be changed there or on My profile.

Who sees them on a claim (15/12/2026): only Finance (process_payments) sees everything, the copy
included, to make the payment. Anyone else who can open a claim (the employee, approvers, IT Admin)
sees only the bank's name and XXXX with the account's last 4 digits, never the copy. The claim
summary PDF follows the same rule for whoever downloads it. The employee still sees their own
details in full where they enter them (the Submit step, My profile — /me/bank-details).

Which details a claim is paid to: the person's latest, until Finance records the payment; from
then on, the ones they had at that moment. Each change is kept with when it was made (`versions`,
oldest first), so a paid claim keeps showing the account it was paid into.

Kept on the employee record (employees.bank_account_details, which nothing used before), encrypted
(app/core/encryption) as JSON {"versions": [...]}. The copy is stored per user, named by its content
hash, like a traveller's ID copy (travel_id_proof_service)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as file_storage
from app.core.config import settings
from app.core.encryption import decrypt_text, encrypt_text
from app.core.rbac import holds_permission
from app.core.timezone import now_ist
from app.models.auth import User
from app.models.employee import Employee
from app.models.reimbursement import ClaimStatus

logger = logging.getLogger(__name__)

# An IFSC: 4 letters (the bank), a zero, then 6 letters or digits (the branch).
_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
# Indian bank account numbers run 9 to 18 digits.
_ACCOUNT = re.compile(r"^\d{9,18}$")
_NAME_MAX = 100
_FIELDS = ("account_holder_name", "bank_name", "account_number", "ifsc", "proof_ref")

_CONTENT_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png", ".heic": "image/heic"}
_KIND_SUFFIX = {"pdf": ".pdf", "jpeg": ".jpg", "png": ".png", "heic": ".heic"}
_MAX_BYTES = 10 * 1024 * 1024
_REF = re.compile(r"^[0-9a-f]{64}\.(pdf|jpg|png|heic)$")

MISSING_DETAIL = (
    "Add your bank details for the payment first: account holder's name, bank, account number, IFSC "
    "and a cancelled cheque or passbook copy."
)


# ------------------------------------------------------------------------------- the copy


def _folder(user_id: int) -> Path:
    return Path(settings.bank_proof_storage_dir) / str(user_id)


def proof_path(user_id: int, ref: str | None) -> Path | None:
    """Where this user's cheque / passbook copy with this ref is kept, or None for a ref that
    can't be one of their files."""
    if not ref or not _REF.match(ref):
        return None
    return _folder(user_id) / ref


async def store_bank_proof(user_id: int, file: UploadFile) -> dict:
    """Saves an uploaded cancelled cheque or passbook copy — a PDF, PNG, JPG or an iPhone HEIC
    photo, up to 10 MB, judged by its bytes (not the name or the type the browser reports). The
    details are then saved with its `ref`."""
    from app.services.travel_booking_service import _file_kind

    content = await file.read()
    if not content:
        raise HTTPException(status_code=422, detail="The uploaded file is empty")
    if len(content) > _MAX_BYTES:
        raise HTTPException(status_code=413, detail="The cheque or passbook copy can be up to 10 MB")
    kind = _file_kind(content)
    if kind is None:
        raise HTTPException(
            status_code=415, detail="Upload the cancelled cheque or passbook as a PDF, PNG, JPG or HEIC file"
        )
    suffix = _KIND_SUFFIX[kind]
    ref = f"{hashlib.sha256(content).hexdigest()}{suffix}"
    await file_storage.save(_folder(user_id) / ref, content, _CONTENT_TYPES[suffix])
    filename = Path(file.filename or "").name.strip() or "cheque"
    if Path(filename).suffix.lower() not in (*_CONTENT_TYPES, ".jpeg"):
        filename += suffix  # so a download opens as what it is
    return {"ref": ref, "filename": filename[:255], "content_type": _CONTENT_TYPES[suffix]}


async def read_bank_proof(details: dict | None) -> tuple[bytes, str, str] | None:
    """The copy saved with these details: (bytes, content type, filename), or None."""
    if not details:
        return None
    path = proof_path(int(details.get("proof_user_id") or 0), details.get("proof_ref"))
    content = await file_storage.read(path) if path is not None else None
    if content is None:
        return None
    suffix = Path(details["proof_ref"]).suffix
    filename = details.get("proof_filename") or f"cheque{suffix}"
    return content, _CONTENT_TYPES.get(suffix, "application/octet-stream"), filename


# ------------------------------------------------------------------------------ the details


def suggested_bank(ifsc: str | None) -> str:
    """The bank an IFSC belongs to, for the commonest banks (its first 4 letters); "" otherwise.
    The form fills the bank's name from it; the employee can change it."""
    return BANKS_BY_IFSC.get((ifsc or "")[:4].upper(), "")


def clean_details(payload: dict) -> dict:
    """The details as entered, tidied and checked — every field is required."""
    holder = " ".join(str(payload.get("account_holder_name") or "").split())
    bank = " ".join(str(payload.get("bank_name") or "").split())
    account = re.sub(r"[\s-]", "", str(payload.get("account_number") or ""))
    ifsc = re.sub(r"\s", "", str(payload.get("ifsc") or "")).upper()
    if len(holder) < 2:
        raise HTTPException(status_code=422, detail="Enter the account holder's name as the bank has it")
    if len(holder) > _NAME_MAX:
        raise HTTPException(status_code=422, detail="The account holder's name is too long")
    if not _ACCOUNT.match(account):
        raise HTTPException(status_code=422, detail="Enter the account number: 9 to 18 digits, as on the cheque")
    if not _IFSC.match(ifsc):
        raise HTTPException(
            status_code=422,
            detail="Enter the IFSC: 11 characters, like HDFC0001234 (printed on the cheque and the passbook)",
        )
    bank = bank or suggested_bank(ifsc)
    if len(bank) < 2:
        raise HTTPException(status_code=422, detail="Enter the bank's name")
    if len(bank) > _NAME_MAX:
        raise HTTPException(status_code=422, detail="The bank's name is too long")
    return {"account_holder_name": holder, "bank_name": bank, "account_number": account, "ifsc": ifsc}


def _versions(employee: Employee | None) -> list[dict]:
    """Every set of details saved, oldest first. One that can't be read (the encryption key was
    changed) counts as none: the employee is asked for them again."""
    stored = employee.bank_account_details if employee is not None else None
    if not stored:
        return []
    try:
        versions = json.loads(decrypt_text(stored) or "{}").get("versions") or []
    except Exception:  # noqa: BLE001 — unreadable means "not given", never a failed page
        logger.warning("Bank details of employee %s can't be read", employee.employee_id)
        return []
    return [v for v in versions if isinstance(v, dict) and all(v.get(k) for k in _FIELDS)]


def _when(version: dict) -> datetime:
    try:
        return datetime.fromisoformat(version.get("saved_at") or "")
    except ValueError:
        return datetime.min


def details_as_of(versions: list[dict], moment: datetime | None) -> dict | None:
    """The details in use at `moment` (the latest saved by then); the latest ones for None."""
    if not versions:
        return None
    if moment is None:
        return versions[-1]
    earlier = [v for v in versions if _when(v) <= moment]
    return earlier[-1] if earlier else None


async def employee_of(user: User | None, db: AsyncSession) -> Employee | None:
    return await db.get(Employee, user.employee_id) if user is not None and user.employee_id else None


async def saved_details(user_id: int, db: AsyncSession) -> dict | None:
    """The person's current bank details, or None if they haven't given any."""
    return details_as_of(_versions(await employee_of(await db.get(User, user_id), db)), None)


async def save_details(user_id: int, payload: dict, db: AsyncSession) -> dict:
    """Saves the person's bank details (clean_details + a copy uploaded with store_bank_proof,
    referred to by `proof_ref`) as their current ones; the earlier ones are kept with when they
    were in use. Saving the same details again changes nothing. Recorded in the audit log, with
    the account number cut to its last 4 digits."""
    from app.services.audit_service import log_event

    user = await db.get(User, user_id)
    employee = await employee_of(user, db)
    if employee is None:
        raise HTTPException(
            status_code=422,
            detail="Your account isn't linked to an employee record, so bank details can't be saved. Ask IT Admin.",
        )
    details = clean_details(payload)
    ref = str(payload.get("proof_ref") or "")
    path = proof_path(user_id, ref)
    if path is None or not await file_storage.exists(path):
        raise HTTPException(status_code=422, detail="Attach a cancelled cheque or the passbook's front page")
    suffix = Path(ref).suffix
    details.update(
        proof_ref=ref,
        proof_filename=(str(payload.get("proof_filename") or "").strip()[:255] or f"cheque{suffix}"),
        proof_user_id=user_id,
    )
    versions = _versions(employee)
    current = versions[-1] if versions else None
    if current is not None and all(current.get(k) == details.get(k) for k in _FIELDS):
        return current
    details.update(saved_at=now_ist().isoformat(timespec="seconds"), saved_by=user_id)
    versions.append(details)
    employee.bank_account_details = encrypt_text(json.dumps({"versions": versions}))
    await log_event(
        entity_type="user",
        entity_id=str(user_id),
        action="bank_details_saved",
        actor_id=user_id,
        old=_for_the_record(current),
        new=_for_the_record(details),
        db=db,
    )
    return details


def _for_the_record(details: dict | None) -> dict | None:
    if not details:
        return None
    return {
        "account_holder_name": details["account_holder_name"],
        "bank_name": details["bank_name"],
        "account": masked_number(details["account_number"]),
        "ifsc": details["ifsc"],
    }


async def assert_ready_to_submit(user_id: int, db: AsyncSession) -> None:
    """A claim is only submitted once its owner's bank details are saved."""
    if await saved_details(user_id, db) is None:
        raise HTTPException(status_code=422, detail=MISSING_DETAIL)


# -------------------------------------------------------------------------- on a claim


async def claim_details(claim, db: AsyncSession) -> dict | None:
    """The bank details a claim is paid to: its owner's latest, or once it's paid, the ones they
    had when the payment was recorded. None when there are none (e.g. a claim from before they
    were asked for, or paid before any were saved)."""
    owner = await db.get(User, claim.employee_user_id)
    employee = await db.get(Employee, claim.employee_id) if claim.employee_id else None
    employee = employee or await employee_of(owner, db)
    paid = claim.status == ClaimStatus.PAID and claim.payment_recorded_at is not None
    return details_as_of(_versions(employee), claim.payment_recorded_at if paid else None)


def masked_number(account_number: str | None) -> str:
    digits = account_number or ""
    return f"XXXX{digits[-4:]}" if digits else ""


def shown(details: dict | None, *, full: bool) -> dict | None:
    """What a viewer gets: everything for the employee and Finance, else only the bank's name and
    the account's last 4 digits."""
    if not details:
        return None
    if not full:
        return {"bank_name": details["bank_name"], "account_number_masked": masked_number(details["account_number"])}
    return {
        "account_holder_name": details["account_holder_name"],
        "bank_name": details["bank_name"],
        "account_number": details["account_number"],
        "account_number_masked": masked_number(details["account_number"]),
        "ifsc": details["ifsc"],
        "proof_filename": details.get("proof_filename"),
        # Saved on the IST clock (as every time the API sends is labelled).
        "saved_at": f"{details['saved_at']}+05:30" if details.get("saved_at") else None,
    }


async def sees_full_details(claims: dict, owner_user_id: int, db: AsyncSession) -> bool:
    """Only Finance (process_payments) sees a claim's full bank details and the cheque / passbook
    copy; everyone else — the claim's owner included — sees the bank and XXXX + the last 4 digits.
    (`owner_user_id` is kept for the callers; the owner sees their own on My profile.)"""
    del owner_user_id
    return await holds_permission(claims, "process_payments", db)


# The bank behind an IFSC's first 4 letters, for the banks most people here use.
BANKS_BY_IFSC = {
    "SBIN": "State Bank of India",
    "HDFC": "HDFC Bank",
    "ICIC": "ICICI Bank",
    "UTIB": "Axis Bank",
    "KKBK": "Kotak Mahindra Bank",
    "PUNB": "Punjab National Bank",
    "BARB": "Bank of Baroda",
    "CNRB": "Canara Bank",
    "UBIN": "Union Bank of India",
    "BKID": "Bank of India",
    "IDIB": "Indian Bank",
    "CBIN": "Central Bank of India",
    "IOBA": "Indian Overseas Bank",
    "UCBA": "UCO Bank",
    "MAHB": "Bank of Maharashtra",
    "PSIB": "Punjab & Sind Bank",
    "YESB": "Yes Bank",
    "INDB": "IndusInd Bank",
    "IDFB": "IDFC FIRST Bank",
    "FDRL": "Federal Bank",
    "KARB": "Karnataka Bank",
    "SIBL": "South Indian Bank",
    "RATN": "RBL Bank",
    "AUBL": "AU Small Finance Bank",
    "DBSS": "DBS Bank India",
    "SCBL": "Standard Chartered Bank",
    "CITI": "Citibank",
    "HSBC": "HSBC",
    "DLXB": "Dhanlaxmi Bank",
    "CSBK": "CSB Bank",
    "KVBL": "Karur Vysya Bank",
    "TMBL": "Tamilnad Mercantile Bank",
    "JAKA": "Jammu & Kashmir Bank",
    "BDBL": "Bandhan Bank",
    "ESFB": "Equitas Small Finance Bank",
    "UJVN": "Ujjivan Small Finance Bank",
    "PYTM": "Paytm Payments Bank",
    "AIRP": "Airtel Payments Bank",
    "IPOS": "India Post Payments Bank",
}
