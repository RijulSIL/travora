import { Flag, LockOpen, MessageSquareReply } from 'lucide-react';
import { useState } from 'react';

import { adminApi } from '../../services/adminApi';
import { hasPermission } from '../../services/permissions';
import { useAuthStore } from '../../store/authStore';
import { formatDate } from '../../utils/formatters';
import { apiError } from './AdminEditParts';

const STATUS = {
  OPEN: ['Waiting for you', 'bg-amber-50 text-amber-800'],
  REOPENED: ['Reopened: waiting for the traveller’s change', 'bg-sky-50 text-sky-800'],
  CHANGE_REQUESTED: ['Change requested', 'bg-emerald-50 text-emerald-700'],
  CLOSED: ['Closed', 'bg-slate-100 text-slate-600'],
};

/**
 * For IT Admin ("edit_requests"), on an opened trip in All Requests: the issue its traveller
 * reported (trip_issue_service). Reopen the trip for one change — legs already travelled and past
 * dates included, approved on the usual route — with an optional note, or close the issue with a
 * reply. Both tell the traveller in Travora and by email. Never on your own trip.
 */
export default function TripIssuePanel({ row, onDone }) {
  const canEdit = useAuthStore((s) => hasPermission(s.profile?.permissions, 'edit_requests'));
  const myId = useAuthStore((s) => s.profile?.user_id ?? s.user?.id);
  const [mode, setMode] = useState(null); // 'reopen' | 'close'
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const issue = row.issue;
  if (!canEdit || row.kind !== 'travel' || !issue) return null;
  const live = issue.status === 'OPEN' || issue.status === 'REOPENED';
  const own = row.employeeUserId === myId;
  const [label, tone] = STATUS[issue.status] || STATUS.CLOSED;
  const who = row.employee || 'The traveller';

  const start = (next) => {
    setMode(next);
    setText('');
    setError('');
  };

  const submit = async () => {
    if (mode === 'close' && !text.trim()) {
      setError('Write a reply for the traveller.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      if (mode === 'reopen') await adminApi.reopenTripIssue(issue.id, text.trim());
      else await adminApi.closeTripIssue(issue.id, text.trim());
      setMode(null);
      onDone(mode);
    } catch (err) {
      setError(apiError(err, 'Could not save. Try again.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-label="Reported issue" className={`mb-3 overflow-hidden rounded-[14px] border bg-white ${live ? 'border-amber-200' : 'border-slate-200'}`}>
      <div className="flex flex-wrap items-start gap-3 px-4 py-3">
        <span className="flex h-8 w-8 flex-none items-center justify-center rounded-lg bg-amber-50 text-amber-600">
          <Flag size={15} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-2 text-[12.5px]">
            <b className="text-ink">Issue reported</b>
            <span className={`rounded-full px-2 py-0.5 text-[11px] font-bold ${tone}`}>{label}</span>
            <span className="text-[11.5px] text-slate-500">{issue.created_at ? formatDate(issue.created_at) : ''}</span>
          </p>
          <p className="mt-1 whitespace-pre-wrap break-words text-[12.5px] leading-relaxed text-slate-700">
            {who} wrote: “{issue.description}”
          </p>
          {issue.admin_note ? (
            <p className="mt-1 whitespace-pre-wrap break-words text-[12px] text-slate-600">
              <b className="text-slate-700">{issue.status === 'CLOSED' ? 'Reply' : 'Note to the traveller'}:</b> {issue.admin_note}
              {issue.handled_at ? <span className="text-slate-400"> · {formatDate(issue.handled_at)}</span> : null}
            </p>
          ) : null}
          {issue.status === 'REOPENED' ? (
            <p className="mt-1 text-[12px] text-slate-500">{who} can now send one change to this trip, which goes through the usual travel approvals.</p>
          ) : null}
          {issue.status === 'CHANGE_REQUESTED' ? (
            <p className="mt-1 text-[12px] text-slate-500">{who} sent their change. It shows under the trip’s changes and in Pending Approvals.</p>
          ) : null}
        </div>
        {live && !own && !mode ? (
          <div className="flex flex-wrap gap-2">
            {issue.status === 'OPEN' ? (
              <button type="button" className="btn-primary inline-flex items-center gap-1.5 !py-1.5 text-xs" onClick={() => start('reopen')}>
                <LockOpen size={13} /> Reopen for a change
              </button>
            ) : null}
            <button type="button" className="btn-secondary inline-flex items-center gap-1.5 !py-1.5 text-xs" onClick={() => start('close')}>
              <MessageSquareReply size={13} /> Close with a reply
            </button>
          </div>
        ) : null}
      </div>
      {live && own ? (
        <p className="border-t border-slate-100 bg-slate-50 px-4 py-2 text-xs text-slate-500">This is your own trip, so another IT admin has to handle it.</p>
      ) : null}
      {mode ? (
        <div className="space-y-2.5 border-t border-slate-100 bg-slate-50/60 p-3">
          <p className="text-xs text-slate-600">
            {mode === 'reopen'
              ? `${who} can then request one change to this trip, including legs already travelled and past dates. It goes through the usual travel approvals. They're told in Travora and by email.`
              : `Nothing changes on the trip. ${who} is told in Travora and by email, with your reply.`}
          </p>
          <div>
            <label className="mb-1 block text-xs font-semibold text-slate-700" htmlFor={`issue-text-${issue.id}`}>
              {mode === 'reopen' ? 'Note to the traveller (optional)' : 'Reply'}
            </label>
            <textarea
              id={`issue-text-${issue.id}`}
              className="field w-full"
              rows={2}
              maxLength={2000}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={mode === 'reopen' ? 'e.g. Change the return leg to the bus you took on 14/01.' : 'e.g. The agent has already refunded the cancelled ticket.'}
            />
          </div>
          {error ? (
            <p role="alert" className="text-xs text-rose-700">
              {error}
            </p>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-primary inline-flex items-center gap-1.5" disabled={busy || (mode === 'close' && !text.trim())} onClick={submit}>
              {busy ? 'Saving…' : mode === 'reopen' ? 'Reopen the trip' : 'Close the issue'}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => setMode(null)}>
              Cancel
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
