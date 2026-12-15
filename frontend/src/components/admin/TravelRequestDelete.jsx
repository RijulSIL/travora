import { Trash2 } from 'lucide-react';
import { useState } from 'react';

import { adminApi } from '../../services/adminApi';
import { hasPermission } from '../../services/permissions';
import { useAuthStore } from '../../store/authStore';

/**
 * For whoever may delete travel requests (IT Admin by default), on an opened trip in All Requests:
 * delete it for good, with a reason. Any status, for mistakes (a duplicate, a test entry); a trip
 * that's been called off is cancelled on the Travel Desk instead. Never your own, and the server
 * refuses one whose booked trip is on a claim. Nobody is emailed; the traveller gets a
 * notification in Travora.
 */
export default function TravelRequestDelete({ row, onDeleted }) {
  const canDelete = useAuthStore((s) =>
    hasPermission(s.profile?.permissions, 'delete_travel_requests'),
  );
  const myId = useAuthStore((s) => s.profile?.user_id ?? s.user?.id);
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  if (!canDelete || row.kind !== 'travel' || row.employeeUserId === myId) return null;
  const who = row.employee || 'the traveller';
  const booked = ['BOOKED', 'PARTIALLY_BOOKED'].includes(row.status);
  const withAgent = row.status === 'APPROVED';

  const submit = async () => {
    setBusy(true);
    setError('');
    try {
      await adminApi.deleteTravelRequest(row.id, reason.trim());
      onDeleted(row);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(
        typeof detail === 'string' ? detail : 'Could not delete the travel request. Try again.',
      );
      setBusy(false);
    }
  };

  return (
    <section
      aria-label="Delete travel request"
      className="mt-3 overflow-hidden rounded-[14px] border border-rose-200 bg-white"
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full flex-wrap items-center justify-between gap-2 px-4 py-3 text-left hover:bg-rose-50/50"
      >
        <span className="text-[12.5px] text-slate-600">
          <b className="text-rose-700">Delete travel request</b> · remove it for good, as if it was
          never raised
        </span>
        <span className="text-[12px] font-bold text-rose-700">{open ? 'Hide' : 'Delete…'}</span>
      </button>
      {open ? (
        <div className="space-y-2.5 border-t border-rose-100 bg-rose-50/40 p-3">
          <p className="text-xs text-slate-600">
            This erases <b className="text-ink">{row.reference}</b> and everything about it: its
            approval steps, policy exceptions, tickets and booked trips, documents, the agent&apos;s
            booking link and messages, notifications and audit entries. It disappears from every
            list and report, and the audit log keeps one line saying a travel request was deleted,
            with your reason. {who} gets a notification in Travora with your reason; nobody is
            emailed. This can&apos;t be undone.
          </p>
          {booked ? (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-xs text-amber-900">
              Tickets have been bought for this trip. Deleting it doesn&apos;t cancel them, and
              their record goes too. If the trip was just called off, cancel it on the Travel Desk
              instead, which keeps the record.
            </p>
          ) : null}
          {withAgent ? (
            <p className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-xs text-amber-900">
              This trip may be with the travel agent. Their link stops working, but they aren&apos;t
              told: if they may have started booking, let them know yourself.
            </p>
          ) : null}
          <div>
            <label
              className="mb-1 block text-xs font-semibold text-slate-700"
              htmlFor={`delete-trip-reason-${row.id}`}
            >
              Reason
            </label>
            <textarea
              id={`delete-trip-reason-${row.id}`}
              className="field w-full"
              rows={2}
              maxLength={500}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="e.g. Duplicate of SIL-TR-102-004"
            />
          </div>
          {error ? (
            <p role="alert" className="text-xs text-rose-700">
              {error}
            </p>
          ) : null}
          <button
            type="button"
            className="btn-danger inline-flex items-center gap-1.5"
            disabled={busy || !reason.trim()}
            onClick={submit}
          >
            <Trash2 size={14} />
            {busy ? 'Deleting…' : `Delete ${row.reference} for good`}
          </button>
        </div>
      ) : null}
    </section>
  );
}
