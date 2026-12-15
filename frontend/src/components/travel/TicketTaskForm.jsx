import { Ban, CalendarClock, CheckCircle2, ChevronDown, Clock } from 'lucide-react';
import { useState } from 'react';

import { ModeIcon, TravelerPick } from './SegmentUploadForm';
import { CANCEL, EMPTY_TASK_FIELDS, REBOOKED, RESCHEDULE, RESCHEDULED, providerWord, taskMissing, taskTitle } from './ticketTask';

/*
 * An old ticket an approved trip change left to cancel or reschedule (ticketTask.js), and its form:
 * - cancel: the charges (required, ₹0 allowed);
 * - reschedule: rescheduled with the same airline / railway / operator, or cancelled and booked
 *   again; the new ticket (read when chosen, to fill in its details), its PNR, who it's with and
 *   the fare; and the charges.
 * The traveller's own ticket (`self`) also takes the receipt for any charges, and can put it (and
 * the new ticket) in Upload Invoice for their travel claim.
 * Used on the agent's page, the Travel Desk and the traveller's ticket dialog; each passes how to
 * read a ticket and how to send the form.
 */

const LABEL = 'block text-[10px] font-bold uppercase tracking-wide text-slate-400';
const INPUT = 'h-9 w-full rounded-lg border border-slate-200 bg-white px-3 text-xs outline-none transition-all focus:border-slate-400';

const listText = (items) => (items.length > 1 ? `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}` : items[0]);

function FilePick({ label, file, onPick, accept = '.pdf,.png,.jpg,.jpeg,.heic' }) {
  return (
    <label className="flex cursor-pointer items-center gap-3 text-xs text-slate-500">
      <input
        type="file"
        accept={accept}
        className="sr-only"
        aria-label={label}
        onChange={(e) => {
          const chosen = e.target.files?.[0] || null;
          e.target.value = '';
          if (chosen) onPick(chosen);
        }}
      />
      <span className="rounded-lg bg-slate-100 px-4 py-2 font-bold text-slate-700 hover:bg-slate-200">{file ? 'Change file' : 'Choose file'}</span>
      <span className={`min-w-0 truncate ${file ? 'font-semibold text-slate-700' : ''}`}>{file ? file.name : 'No file chosen'}</span>
    </label>
  );
}

/** The old ticket: "PNR ABC123 · IndiGo · ₹4,200". */
function oldTicketLine(task) {
  const t = task.old_ticket || {};
  return [t.pnr ? `PNR ${t.pnr}` : null, t.provider, t.amount ? `₹${Number(t.amount).toLocaleString('en-IN')}` : null].filter(Boolean).join(' · ');
}

export default function TicketTaskForm({ task, self = false, solid = false, onRead, onSubmit, busy = false }) {
  const [fields, setFields] = useState(EMPTY_TASK_FIELDS);
  const [read, setRead] = useState(null);
  const patch = (p) => setFields((prev) => ({ ...prev, ...p }));
  const reschedule = task.kind === RESCHEDULE;
  const missing = taskMissing(task, fields, { self });
  const provider = providerWord(task.mode);

  async function pickTicket(file) {
    patch({ file, ref: null, filename: file.name });
    if (!onRead) return;
    const token = Date.now();
    setRead({ status: 'reading', token });
    try {
      const found = (await onRead(file)) || {};
      setFields((prev) => {
        if (prev.file !== file) return prev;
        return {
          ...prev,
          ref: found.ref || null,
          filename: found.filename || file.name,
          pnr: prev.pnr.trim() ? prev.pnr : found.pnr || '',
          provider: prev.provider.trim() ? prev.provider : found.provider || '',
          amount: String(prev.amount).trim() ? prev.amount : found.amount || '',
        };
      });
      setRead({
        status: found.pnr || found.provider || found.amount ? 'done' : 'failed',
        token,
        mismatch: found.mismatch || null,
        message: found.error || 'Couldn’t read this ticket — type the details in.',
      });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      // The traveller's file must be saved to be sent: without its ref it can't be.
      if (self) patch({ file: null, ref: null, filename: '' });
      setRead({ status: 'failed', token, message: typeof detail === 'string' ? detail : 'Couldn’t read this ticket — type the details in.' });
    }
  }

  async function submit(e) {
    e.preventDefault();
    if (missing.length || busy) return;
    await onSubmit(fields);
  }

  const chargesLabel = reschedule ? 'Charges for the change (₹) *' : 'Cancellation charges (₹) *';
  return (
    <form
      onSubmit={submit}
      className={`space-y-3 border ${reschedule ? 'border-amber-200' : 'border-rose-200'} ${solid ? 'rounded-2xl bg-white p-5 shadow-sm' : 'rounded-lg bg-white p-3.5'}`}
    >
      <div className="flex items-start gap-2">
        <ModeIcon mode={task.mode} className="mt-0.5 flex-none text-slate-400" />
        <div className="min-w-0">
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-extrabold uppercase tracking-wide ${
              reschedule ? 'bg-amber-50 text-amber-800' : 'bg-rose-50 text-rose-700'
            }`}
          >
            {reschedule ? <CalendarClock size={11} /> : <Ban size={11} />} {reschedule ? 'Reschedule' : 'Cancel'}
          </span>
          <p className="mt-1 text-[13px] font-bold text-ink">{taskTitle(task)}</p>
          <p className="text-[11.5px] text-slate-500">
            {oldTicketLine(task) || 'The ticket'}
            {task.change_reference ? ` · ${task.change_reference}` : ''}
          </p>
        </div>
      </div>

      {reschedule && task.new_leg?.pick ? <TravelerPick pick={task.new_leg.pick} /> : null}

      {reschedule ? (
        <>
          <fieldset className="space-y-1.5">
            <legend className={LABEL}>What was done *</legend>
            {[
              [RESCHEDULED, `Rescheduled with the same ${provider}`],
              [REBOOKED, `Cancelled, and booked another ticket`],
            ].map(([value, text]) => (
              <label key={value} className="flex items-center gap-2 text-xs font-semibold text-slate-700">
                <input type="radio" name={`outcome-${task.id}`} value={value} checked={fields.outcome === value} onChange={() => patch({ outcome: value })} />
                {text}
              </label>
            ))}
          </fieldset>
          <div className="space-y-1">
            <span className={LABEL}>New ticket *</span>
            <FilePick label="New ticket file" file={fields.file} onPick={pickTicket} />
            {read?.status === 'reading' ? (
              <p className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-500">
                <Clock size={12} className="animate-spin" /> Reading the ticket…
              </p>
            ) : null}
            {read?.status === 'failed' ? <p className="text-[11px] font-semibold text-slate-500">{read.message}</p> : null}
            {read?.status === 'done' ? <p className="text-[11px] font-semibold text-emerald-700">✓ Read from the ticket — check the details below.</p> : null}
            {read?.mismatch ? (
              <p role="alert" className="rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] font-medium text-amber-900">
                <b>⚠ {read.mismatch}</b> Check you picked the right file. You can still save it.
              </p>
            ) : null}
          </div>
          <div className="grid gap-2 sm:grid-cols-3">
            <label className="space-y-1">
              <span className={LABEL}>PNR / booking ref *</span>
              <input className={INPUT} value={fields.pnr} onChange={(e) => patch({ pnr: e.target.value })} />
            </label>
            <label className="space-y-1">
              <span className={LABEL}>{provider} *</span>
              <input className={INPUT} value={fields.provider} onChange={(e) => patch({ provider: e.target.value })} />
            </label>
            <label className="space-y-1">
              <span className={LABEL}>New fare (₹) *</span>
              <input
                className={INPUT}
                type="number"
                min="0.01"
                step="0.01"
                inputMode="decimal"
                value={fields.amount}
                onChange={(e) => patch({ amount: e.target.value })}
              />
            </label>
          </div>
        </>
      ) : null}

      <label className="block space-y-1">
        <span className={LABEL}>{chargesLabel}</span>
        <input
          className={INPUT}
          type="number"
          min="0"
          step="0.01"
          inputMode="decimal"
          placeholder="0 if there were none"
          value={fields.charges}
          onChange={(e) => patch({ charges: e.target.value })}
        />
      </label>

      {self ? (
        <>
          <div className="space-y-1">
            <span className={LABEL}>Receipt for the charges{Number(fields.charges) > 0 ? ' *' : ''}</span>
            <FilePick label="Receipt file" file={fields.receipt} onPick={(file) => patch({ receipt: file })} />
          </div>
          <label className="flex items-start gap-2 text-xs text-slate-700">
            <input type="checkbox" className="mt-0.5" checked={fields.claim} onChange={(e) => patch({ claim: e.target.checked })} />
            <span>
              Put {reschedule ? 'the new ticket and the receipt' : 'the receipt'} in Upload Invoice, ready to add to my travel claim
            </span>
          </label>
        </>
      ) : reschedule ? (
        <label className="block space-y-1">
          <span className={LABEL}>Notes for the traveller</span>
          <textarea
            className="min-h-[2.5rem] w-full rounded-lg border border-slate-200 bg-white p-2.5 text-xs outline-none focus:border-slate-400"
            value={fields.notes_for_employee}
            onChange={(e) => patch({ notes_for_employee: e.target.value })}
          />
        </label>
      ) : null}

      <button
        type="submit"
        disabled={busy || missing.length > 0}
        className="inline-flex h-10 w-full items-center justify-center gap-1.5 rounded-lg bg-brand text-xs font-bold text-white shadow-md transition-all hover:bg-brand/90 disabled:cursor-not-allowed disabled:bg-slate-300 disabled:shadow-none"
      >
        <CheckCircle2 size={13} />
        {busy ? 'Saving…' : task.kind === CANCEL ? 'Mark cancelled' : 'Save the new ticket'}
      </button>
      {missing.length ? <p className="text-center text-[11px] text-slate-500">Add {listText(missing)} to save.</p> : null}
    </form>
  );
}

/**
 * A list of open tasks, each opening its form. `onRead(task, file)` / `onSubmit(task, fields)`;
 * `busyId`: the task being saved. Shows nothing when there are none.
 */
export function TicketTasksSection({ tasks, title = 'Changes to make', intro = null, self = false, solid = false, onRead, onSubmit, busyId = null, className = '' }) {
  const [chosenId, setOpenId] = useState(null);
  if (!tasks?.length) return null;
  // The one chosen, else the first (also once the chosen one is done and gone from the list).
  const openId = tasks.some((t) => t.id === chosenId) ? chosenId : tasks[0].id;
  return (
    <section aria-label={title} className={`space-y-2 ${className}`}>
      <div>
        <h3 className="flex items-center gap-2 text-sm font-extrabold text-ink">
          {title}
          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800">{tasks.length}</span>
        </h3>
        {intro ? <p className="mt-0.5 text-[12px] text-slate-500">{intro}</p> : null}
      </div>
      {tasks.map((task) =>
        openId === task.id ? (
          <TicketTaskForm
            key={task.id}
            task={task}
            self={self}
            solid={solid}
            onRead={onRead ? (file) => onRead(task, file) : undefined}
            onSubmit={(fields) => onSubmit(task, fields)}
            busy={busyId === task.id}
          />
        ) : (
          <button
            key={task.id}
            type="button"
            onClick={() => setOpenId(task.id)}
            className="flex w-full items-center gap-2 rounded-lg border border-dashed border-slate-300 bg-white p-3 text-left text-[12px] font-bold text-slate-600 hover:border-brand/50 hover:text-brand"
          >
            <ModeIcon mode={task.mode} className="text-slate-400" />
            <span className="min-w-0 flex-1 truncate">{taskTitle(task)}</span>
            <ChevronDown size={13} />
          </button>
        ),
      )}
    </section>
  );
}
