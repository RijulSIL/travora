import { Flag, Loader2, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';

import useBodyScrollLock from '../../hooks/useBodyScrollLock';
import { reimbursementApi } from '../../services/reimbursementApi';
import { apiError } from '../admin/AdminEditParts';
import { travelRef } from './travelRequestView';

export const ISSUE_MIN = 10;
const ISSUE_MAX = 2000;

/**
 * The traveller reports an issue with a trip they've (partly) travelled — it can't be changed
 * directly any more. IT Admin reads it in All Requests and either reopens the trip for one change
 * (which then goes through the usual approvals) or closes it with a reply (trip_issue_service).
 */
export default function ReportIssueDialog({ request, onClose, onSubmitted }) {
  useBodyScrollLock(true);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const tooShort = text.trim().length < ISSUE_MIN;

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape' && !busy) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  async function submit() {
    if (tooShort) {
      setError(`Say what went wrong (at least ${ISSUE_MIN} characters).`);
      return;
    }
    setBusy(true);
    setError('');
    try {
      const res = await reimbursementApi.travelReportIssue(request.id, { description: text.trim() });
      onSubmitted(res.data);
    } catch (err) {
      setError(apiError(err, 'Could not send your issue. Try again.'));
      setBusy(false);
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-[100] grid place-items-center bg-slate-900/60 p-4 backdrop-blur-sm">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="report-issue-title"
        className="flex max-h-[92vh] w-full max-w-[520px] flex-col overflow-hidden rounded-[18px] bg-white shadow-2xl animate-in fade-in zoom-in-95 duration-200"
      >
        <div className="flex shrink-0 items-start gap-3 border-b border-slate-100 px-4 pb-4 pt-[18px] sm:px-[22px]">
          <span className="flex h-10 w-10 flex-none items-center justify-center rounded-xl bg-amber-50 text-amber-600">
            <Flag size={19} />
          </span>
          <div className="min-w-0 flex-1">
            <h2 id="report-issue-title" className="text-[17px] font-extrabold leading-tight text-ink">
              Report an issue
              <span className="ml-2 font-mono text-[12px] font-semibold text-slate-400">{travelRef(request.id, request.reference)}</span>
            </h2>
            <p className="mt-1 text-[12.5px] leading-relaxed text-slate-500">Something went wrong on a trip you’ve already started or finished? Tell IT Admin.</p>
          </div>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            disabled={busy}
            className="-mr-1.5 rounded-lg p-1.5 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 disabled:opacity-50"
          >
            <X size={18} />
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto bg-slate-50/70 px-4 py-4 sm:px-[22px]">
          <label className="block">
            <span className="mb-1 block text-[12px] font-bold text-slate-700">What’s the issue?</span>
            <textarea
              autoFocus
              rows={5}
              maxLength={ISSUE_MAX}
              value={text}
              onChange={(e) => {
                setText(e.target.value);
                if (error) setError('');
              }}
              placeholder="For example: my return train was cancelled and I came back a day later by bus."
              className="w-full resize-y rounded-[10px] border border-slate-200 bg-white px-3 py-2 text-[13px] text-ink outline-none focus:border-brand focus:ring-2 focus:ring-brand/15"
            />
            <span className="mt-0.5 block text-right text-[11px] text-slate-400">
              {tooShort ? `At least ${ISSUE_MIN} characters (${text.trim().length} so far)` : `${text.length}/${ISSUE_MAX}`}
            </span>
          </label>
          <section className="rounded-[11px] border border-slate-200 bg-white px-3 py-2.5 text-[12px] leading-relaxed text-slate-600">
            <b className="mb-1 block text-[12.5px] text-ink">What happens next</b>
            <ul className="list-disc space-y-0.5 pl-4">
              <li>IT Admin is told straight away.</li>
              <li>If the trip needs to change, they reopen it for you. You then request the change, even for legs you’ve already travelled, and it goes through the usual approvals.</li>
              <li>Otherwise they close it with a reply.</li>
            </ul>
          </section>
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-slate-100 bg-white px-4 py-3 sm:px-[22px]">
          <p role={error ? 'alert' : undefined} className="min-w-0 flex-1 text-[12px] font-semibold text-rose-700">
            {error}
          </p>
          <div className="flex w-full gap-2 sm:w-auto">
            <button type="button" className="btn-secondary flex-1 sm:flex-none" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button type="button" className="btn-primary inline-flex flex-[2] items-center justify-center gap-1.5 sm:flex-none" onClick={submit} disabled={busy || tooShort}>
              {busy ? <Loader2 size={15} className="animate-spin" /> : <Flag size={14} />}
              {busy ? 'Sending…' : 'Send to IT Admin'}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
