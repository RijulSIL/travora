import { Ban, PencilLine, RefreshCcw } from 'lucide-react';

import { formatDatetime } from '../../utils/formatters';

/*
 * On the travel agent's booking link and the admins' conversation link (no sign-in): what IT
 * admins changed on the trip after it was sent (admin_edit_service.trip_changes), newest first —
 * nobody is emailed about an edit, so this is where they see it. The agent only gets the changes
 * to their own legs, and never a switch between company and self booking. A trip switched to self
 * booking: the agent's link only says the booking for that traveller is no longer valid
 * (BookingInvalidNotice — no legs, no reason, no list of changes); the admins' says the trip changed
 * (TripSwitchedNotice).
 */

function switchText(edit) {
  if (edit.switched_to_self) return ' · switched to self booking';
  if (edit.switched_to_company) return ' · switched to corporate booking';
  return '';
}

export function TripChanges({ changes, className = '' }) {
  if (!changes?.length) return null;
  return (
    <section aria-label="Changes made to this trip" className={`overflow-hidden rounded-2xl border border-indigo-200 bg-white shadow-sm ${className}`}>
      <div className="flex items-center gap-2 border-b border-indigo-100 bg-indigo-50/70 px-5 py-3">
        <PencilLine size={15} className="shrink-0 text-indigo-600" />
        <h2 className="text-sm font-extrabold text-indigo-950">Changes made to this trip</h2>
      </div>
      <ol className="divide-y divide-slate-100">
        {changes.map((edit, i) => (
          <li key={`${edit.changed_at}-${i}`} className="px-5 py-3 text-[13px]">
            <p className="text-[11.5px] font-semibold text-slate-500">
              Changed by the company on {formatDatetime(edit.changed_at)}
              {switchText(edit)}
            </p>
            <ul className="mt-1.5 space-y-1">
              {(edit.changes || []).map((c, j) => (
                <li key={`${c.label}-${j}`} className="break-words text-slate-700">
                  <span className="font-bold text-ink">{c.label}:</span>{' '}
                  <span className="text-slate-400 line-through decoration-slate-300">{c.before ?? '—'}</span>
                  {' → '}
                  <span className="font-semibold text-ink">{c.after ?? '—'}</span>
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** A trip changed to self booking, on the admins' link: the traveller books their own tickets. */
export function TripSwitchedNotice({ notice, switchedAt, className = '' }) {
  return (
    <div role="status" className={`flex items-start gap-3 rounded-2xl border border-amber-200 bg-amber-50 px-5 py-4 text-amber-950 shadow-sm ${className}`}>
      <RefreshCcw size={20} className="mt-0.5 shrink-0 text-amber-600" />
      <div>
        <p className="text-[15px] font-extrabold">Changed to self booking</p>
        <p className="mt-0.5 text-sm">{notice || 'This trip has been changed to self booking: the traveller is booking their own tickets.'}</p>
        {switchedAt ? <p className="mt-1 text-xs font-semibold text-amber-800">Changed on {formatDatetime(switchedAt)}</p> : null}
      </div>
    </div>
  );
}

/**
 * On the travel agent's link once the trip was changed to self booking: only that the booking for
 * this traveller is no longer valid — not why, when, or which legs (the user, 08/12/2026).
 */
export function BookingInvalidNotice({ traveller, reference, notice, className = '' }) {
  const fallback = `The booking for ${traveller || 'this traveller'}${reference ? ` (${reference})` : ''} is no longer valid. Please don't book any tickets for it.`;
  return (
    <section
      role="alert"
      aria-label="Booking no longer valid"
      className={`flex flex-col items-center gap-3 rounded-2xl border border-rose-200 bg-white px-8 py-10 text-center shadow-sm ${className}`}
    >
      <span className="grid h-12 w-12 place-items-center rounded-full bg-rose-100">
        <Ban size={24} className="text-rose-600" />
      </span>
      <h1 className="text-lg font-extrabold text-rose-950">This booking is no longer valid</h1>
      <p className="max-w-sm text-sm text-slate-600">{notice || fallback}</p>
      <p className="text-xs text-slate-400">You can close this page.</p>
    </section>
  );
}
