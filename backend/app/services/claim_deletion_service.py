"""Deleting a claim for good — the "delete_claims" permission (IT Admin by default).

An IT admin can remove any claim that hasn't been paid: while it's being approved (submitted,
waiting on exceptions, in approval, on hold), sent back, ready for payment, or rejected. It is
removed with no trace, as asked: the claim, its approval steps, expenses, exception requests (with
their approvals and per-item decisions), its links to bills and trips, every in-app notification
about it, and every audit-log entry about it are erased — so it's gone from every list, report and
the compliance pages too. Its bills and trip go back to the employee, free to use on a new claim.

Never: a paid claim (the money has gone out and it's in the ERP ledger), a draft (the employee's
own, only they delete it), or your own claim (another admin has to). A reason is required.

The audit log is a chain — each entry's fingerprint covers the one before it (audit_service), and
Audit Logs checks it. Erasing entries out of the middle would break it, so the entries after them
are re-linked (relink_chain) and one line takes their place: "Deleted a claim", by whom and why,
with nothing about the claim itself. So the log still reads intact, and still shows that something
was removed, when and by whom. The employee gets an in-app notification with the reason, no email.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.claim_workflow import (
    ClaimApprovalStage,
    ExceptionApproval,
    ExceptionItemDecision,
    ExceptionRequest,
    ExceptionRequestItem,
    Notification,
    NotificationCategory,
)
from app.models.employee import AuditChainHead, AuditLog
from app.models.finance import ERPLedgerEntry
from app.models.reimbursement import (
    ClaimDraft,
    ClaimExpense,
    ClaimInvoice,
    ClaimStatus,
    ClaimTrip,
    ClaimVehicleTrip,
)
from app.services.audit_service import event_fingerprint, log_event
from app.services.notification_service import create_notification

DELETE_PERMISSION = "delete_claims"
DELETABLE_STATUSES = frozenset(
    {
        ClaimStatus.SUBMITTED,
        ClaimStatus.PENDING_EXCEPTION,
        ClaimStatus.IN_APPROVAL,
        ClaimStatus.ON_HOLD,
        ClaimStatus.SENT_BACK,
        ClaimStatus.READY_FOR_PAYMENT,
        ClaimStatus.REJECTED,
    }
)
REASON_MAX = 500
# The one line left in the audit log: about "a deleted claim", not any claim in particular.
DELETED_ENTITY_ID = "deleted"
DELETED_ACTION = "claim_deleted"


def check_deletable(claim: ClaimDraft | None, actor_id: int) -> ClaimDraft:
    if claim is None or claim.is_exception_shell:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Claim not found")
    if claim.employee_user_id == actor_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can't delete your own claim — another IT admin has to.",
        )
    if claim.status == ClaimStatus.PAID:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A paid claim can't be deleted — the money has gone out and it's in the ERP ledger.",
        )
    if claim.status == ClaimStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A draft belongs to the employee — only they can delete it.",
        )
    if claim.status not in DELETABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A claim that is {claim.status.value.replace('_', ' ').lower()} can't be deleted.",
        )
    return claim


def clean_reason(reason: str | None) -> str:
    text = " ".join((reason or "").split())
    if not text:
        raise HTTPException(status_code=422, detail="Say why the claim is being deleted")
    if len(text) > REASON_MAX:
        raise HTTPException(status_code=422, detail=f"Keep the reason under {REASON_MAX} characters")
    return text


# ------------------------------------------------------------------ what's "about" the claim

# Claim pages: /claims/12, /claims/12/review, /claims/travel/12/edit, /claims/general/12/edit ...
_CLAIM_LINK = re.compile(r"^/claims/(?:[a-z-]+/)?(\d+)(?:[/?#]|$)")


def _mentions(text: str | None, reference: str | None) -> bool:
    """The claim's number in some text — CLM-2026-0012, but not CLM-2026-00123."""
    return bool(text and reference and re.search(re.escape(reference) + r"(?!\d)", text))


def notification_is_about(link: str | None, title: str | None, body: str | None, claim_id: int,
                          reference: str | None) -> bool:
    match = _CLAIM_LINK.match(link or "")
    if match and int(match.group(1)) == claim_id:
        return True
    return _mentions(title, reference) or _mentions(body, reference)


def _value_mentions(value, claim_id: int, reference: str | None) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "claim_id" and str(item) == str(claim_id):
                return True
            if _value_mentions(item, claim_id, reference):
                return True
        return False
    if isinstance(value, list):
        return any(_value_mentions(item, claim_id, reference) for item in value)
    return isinstance(value, str) and _mentions(value, reference)


def audit_entry_is_about(entry, claim_id: int, reference: str | None, exception_ids: set[int]) -> bool:
    """An entry about the claim itself, one of its exception requests, or that names it in its
    recorded values (another record's entry pointing at the claim)."""
    if entry.entity_type == "claim_draft" and entry.entity_id == str(claim_id):
        return True
    if entry.entity_type == "exception_request" and entry.entity_id in {str(i) for i in exception_ids}:
        return True
    return _value_mentions(entry.old_value, claim_id, reference) or _value_mentions(
        entry.new_value, claim_id, reference
    )


# ------------------------------------------------------------------------ the audit chain


@dataclass
class ChainEntry:
    id: int
    entity_type: str
    entity_id: str
    action: str
    actor_id: int | None
    old_value: dict | None
    new_value: dict | None
    timestamp: datetime
    previous_event_hash: str | None
    event_hash: str


def relink_chain(entries: list[ChainEntry], erased_ids: set[int]) -> tuple[dict[int, tuple[str | None, str]], dict]:
    """The chain with `erased_ids` taken out. `entries` are the log in id order from the first
    erased entry on. Returns the new (previous_event_hash, event_hash) of every kept entry whose
    link has to change, and old hash -> new hash for every entry touched (an erased entry maps to
    what it linked to), so anything that linked to it — the chain head too — can follow.

    An entry that linked to an erased one now links to what that one linked to; its fingerprint
    is recalculated, so the next entry's link changes too, and so on to the end. Gaps the log
    already had stay as they were."""
    moved: dict[str, str | None] = {}
    changes: dict[int, tuple[str | None, str]] = {}
    for entry in entries:
        previous = moved[entry.previous_event_hash] if entry.previous_event_hash in moved else entry.previous_event_hash
        if entry.id in erased_ids:
            moved[entry.event_hash] = previous
            continue
        if previous == entry.previous_event_hash:
            continue
        fingerprint = event_fingerprint(
            entity_type=entry.entity_type,
            entity_id=entry.entity_id,
            action=entry.action,
            actor_id=entry.actor_id,
            old=entry.old_value,
            new=entry.new_value,
            timestamp=entry.timestamp,
            previous_event_hash=previous,
        )
        changes[entry.id] = (previous, fingerprint)
        moved[entry.event_hash] = fingerprint
    return changes, moved


async def _erase_from_audit_log(
    claim: ClaimDraft, exception_ids: set[int], head: AuditChainHead | None, db: AsyncSession
) -> int:
    """Erase every entry about the claim and re-link the rest of the chain. Nothing about a claim
    can be older than the claim, so only entries from (a day before) its creation are looked at."""
    return await erase_audit_entries(
        claim.created_at,
        lambda row: audit_entry_is_about(row, claim.id, claim.claim_reference, exception_ids),
        head,
        db,
    )


async def erase_audit_entries(
    created_at: datetime | None, is_about: Callable[[AuditLog], bool], head: AuditChainHead | None, db: AsyncSession
) -> int:
    """Erase every audit entry `is_about` picks, from (a day before) `created_at` on — nothing about
    a record is older than the record — and re-link the rest of the chain (relink_chain), the chain
    head too. The caller holds the chain head locked. Returns how many were erased. Also used for
    deleting a travel request (travel_request_deletion_service)."""
    since = (created_at or datetime.min) - timedelta(days=1)
    first_id = await db.scalar(select(AuditLog.id).where(AuditLog.timestamp >= since).order_by(AuditLog.id).limit(1))
    if first_id is None:
        return 0
    rows = (await db.execute(select(AuditLog).where(AuditLog.id >= first_id).order_by(AuditLog.id))).scalars().all()
    erased = {row.id for row in rows if is_about(row)}
    if not erased:
        return 0
    start = min(erased)
    chain = [
        ChainEntry(
            id=row.id,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            action=row.action,
            actor_id=row.actor_id,
            old_value=row.old_value,
            new_value=row.new_value,
            timestamp=row.timestamp,
            previous_event_hash=row.previous_event_hash,
            event_hash=row.event_hash,
        )
        for row in rows
        if row.id >= start
    ]
    changes, moved = relink_chain(chain, erased)
    kept_ids = {entry.id: entry for entry in chain if entry.id not in erased}

    await db.execute(delete(AuditLog).where(AuditLog.id.in_(erased)))
    for entry_id, (previous, fingerprint) in changes.items():
        await db.execute(
            update(AuditLog)
            .where(AuditLog.id == entry_id)
            .values(previous_event_hash=previous, event_hash=fingerprint)
        )

    if head is not None and head.last_event_hash in moved:
        last_hash = moved[head.last_event_hash]
        last_id = head.last_entry_id
        if last_id in erased or last_id not in kept_ids:
            # The newest entries were erased: the head is now the newest one kept.
            last_id = next((e.id for e in reversed(chain) if e.id not in erased), None)
        await db.execute(
            update(AuditChainHead)
            .where(AuditChainHead.id == 1)
            .values(last_entry_id=last_id, last_event_hash=last_hash)
        )
    return len(erased)


# ------------------------------------------------------------------------------- deleting


async def delete_claim_for_good(claim_id: int, reason: str | None, actor_id: int, db: AsyncSession) -> None:
    reason = clean_reason(reason)
    # Hold the audit chain first: no entry can be added (and linked to one about to be erased)
    # until this is done.
    head = (
        await db.execute(
            select(AuditChainHead)
            .where(AuditChainHead.id == 1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    claim = check_deletable(await db.get(ClaimDraft, claim_id, with_for_update=True), actor_id)
    if await db.scalar(select(ERPLedgerEntry.id).where(ERPLedgerEntry.claim_id == claim.id).limit(1)):
        raise HTTPException(status_code=409, detail="This claim is in the ERP ledger, so it can't be deleted.")

    reference = claim.claim_reference
    employee_user_id = claim.employee_user_id
    exception_ids = set(
        (await db.execute(select(ExceptionRequest.id).where(ExceptionRequest.claim_id == claim.id))).scalars()
    )

    # The claim and everything hanging off it. Most of these have no ON DELETE CASCADE, so
    # children go first, explicitly.
    if exception_ids:
        approval_ids = select(ExceptionApproval.id).where(ExceptionApproval.exception_request_id.in_(exception_ids))
        item_ids = select(ExceptionRequestItem.id).where(ExceptionRequestItem.exception_request_id.in_(exception_ids))
        await db.execute(
            delete(ExceptionItemDecision).where(
                or_(
                    ExceptionItemDecision.exception_approval_id.in_(approval_ids),
                    ExceptionItemDecision.item_id.in_(item_ids),
                )
            )
        )
        for model in (ExceptionApproval, ExceptionRequestItem):
            await db.execute(delete(model).where(model.exception_request_id.in_(exception_ids)))
        await db.execute(delete(ExceptionRequest).where(ExceptionRequest.id.in_(exception_ids)))
    await db.execute(delete(ClaimApprovalStage).where(ClaimApprovalStage.claim_id == claim.id))
    await db.execute(delete(ClaimExpense).where(ClaimExpense.claim_id == claim.id))
    await db.execute(delete(ClaimVehicleTrip).where(ClaimVehicleTrip.claim_id == claim.id))
    # IT admins' edits of it (admin_edit_service); their proofs are deleted once this is saved.
    from app.services.admin_edit_service import CLAIM, delete_files, erase_edits

    proof_files = await erase_edits(CLAIM, claim.id, db)
    # Bills and trip go back to the employee: only the links go.
    await db.execute(delete(ClaimInvoice).where(ClaimInvoice.claim_id == claim.id))
    await db.execute(delete(ClaimTrip).where(ClaimTrip.claim_id == claim.id))

    # Every in-app notification about it, whoever it was for.
    conditions = [Notification.link.like(f"/claims/%{claim.id}%")]
    if reference:
        conditions += [Notification.title.like(f"%{reference}%"), Notification.body.like(f"%{reference}%")]
    found = (await db.execute(select(Notification).where(or_(*conditions)))).scalars().all()
    about = [n.sqlid for n in found if notification_is_about(n.link, n.title, n.body, claim.id, reference)]
    if about:
        await db.execute(delete(Notification).where(Notification.sqlid.in_(about)))

    await _erase_from_audit_log(claim, exception_ids, head, db)
    await db.delete(claim)
    await db.flush()

    await log_event(
        entity_type="claim_draft",
        entity_id=DELETED_ENTITY_ID,
        action=DELETED_ACTION,
        actor_id=actor_id,
        old=None,
        new={"reason": reason},
        db=db,
    )
    await create_notification(
        user_id=employee_user_id,
        title="Your claim was deleted",
        body=f"{reference or 'One of your claims'} was deleted by an IT admin. Reason: {reason.rstrip('.')}. "
        "Its bills are back in your uploads, so you can put them on a new claim.",
        link=None,
        category=NotificationCategory.CLAIM_UPDATE.value,
        db=db,
        send_email=False,
    )
    await db.commit()
    await delete_files(proof_files)
