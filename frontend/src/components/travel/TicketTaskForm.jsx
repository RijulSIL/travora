import { ArrowRight, Ban, CalendarClock, CheckCircle2, ChevronDown, Clock } from 'lucide-react';
import { useState } from 'react';

import { formatDate } from '../../utils/formatters';
import { AutoFilled, ModeIcon, PROVIDER_FIELD, SOLID_FIELD, SOLID_LABEL, TicketDropZone, TravelerPick } from './SegmentUploadForm';
import { busTypesText, journeyLines } from './travelRequestView';
import { CANCEL, EMPTY_TASK_FIELDS, RESCHEDULE, providerWord, taskMissing, taskTitle } from './ticketTask';

/*
 * An old ticket an approved trip change left to cancel or reschedule (ticketTask.js), and its form:
 * - cancel: the charges (required, ₹0 allowed);
 * - reschedule: the new ticket (read when chosen, to fill in its details), its PNR, who it's with
 *   and the fare; and the charges. Whether it was rescheduled or rebooked is worked out by the
 *   server from the PNR.
 * The traveller's own ticket (`self`) also takes the receipt for any charges, and can put it (and
 * the new ticket) in Upload Invoice for their travel claim.
 * Used on the agent's page and the traveller's ticket dialog (both `solid`: SolidTaskCard), and
 * the Travel Desk (the compact form); each passes how to read a ticket and how to send the form.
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
        filled: ['pnr', 'provider', 'amount'].filter((key) => found[key]),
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

  if (solid) {
    return <SolidTaskCard task={task} self={self} fields={fields} patch={patch} read={read} pickTicket={pickTicket} missing={missing} busy={busy} onSubmit={submit} />;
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

const routeOf = (leg) => `${leg?.from_city || '—'} → ${leg?.to_city || '—'}`;
const sameText = (a, b) => String(a || '').trim().toLowerCase() === String(b || '').trim().toLowerCase();
const rupees = (value) => `₹${Number(value).toLocaleString('en-IN')}`;

/** The ticket as booked: route, date, PNR, who it's with and the fare. `struck`: what's changing. */
function OldTicketBox({ task, cancel, newLeg }) {
  const old = task.old_leg || {};
  const t = task.old_ticket || {};
  const routeMoves = newLeg && !(sameText(old.from_city, newLeg.from_city) && sameText(old.to_city, newLeg.to_city));
  const dateMoves = newLeg && old.travel_date !== newLeg.travel_date;
  return (
    <div className={`min-w-0 rounded-xl border p-3.5 ${cancel ? 'border-rose-200 bg-rose-50/50' : 'border-slate-200 bg-slate-50'}`}>
      <p className={`text-[10.5px] font-bold uppercase tracking-wide ${cancel ? 'text-rose-700' : 'text-slate-400'}`}>{cancel ? 'Ticket to cancel' : 'Booked now'}</p>
      <p className={`mt-1 text-sm font-bold ${routeMoves ? 'text-slate-400 line-through decoration-slate-300' : 'text-ink'}`}>{routeOf(old)}</p>
      <p className={`text-xs ${dateMoves ? 'text-slate-400 line-through decoration-slate-300' : 'text-slate-600'}`}>{formatDate(old.travel_date) || '—'}</p>
      <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px]">
        {t.pnr ? (
          <span className="rounded-md border border-slate-200 bg-white px-1.5 py-0.5 text-slate-600">
            PNR <b className="font-mono text-ink">{t.pnr}</b>
          </span>
        ) : null}
        {t.provider ? <span className="rounded-md border border-slate-200 bg-white px-1.5 py-0.5 font-semibold text-slate-600">{t.provider}</span> : null}
        {t.amount ? <span className="rounded-md border border-slate-200 bg-white px-1.5 py-0.5 font-bold tabular-nums text-ink">{rupees(t.amount)}</span> : null}
      </div>
    </div>
  );
}

/** Where it's to go instead: route and date (what changed in bold), and when the traveller wants
 * to travel (a train or bus leg's times; a flight's picks are shown in full below). */
function NewJourneyBox({ task, self = false }) {
  const old = task.old_leg || {};
  const leg = task.new_leg || {};
  const routeMoves = !(sameText(old.from_city, leg.from_city) && sameText(old.to_city, leg.to_city));
  const dateMoves = old.travel_date !== leg.travel_date;
  const lines = ['times', 'bus'].includes(leg.pick?.choice) ? journeyLines(leg.pick) : [];
  return (
    <div className="min-w-0 rounded-xl border border-amber-200 bg-amber-50/60 p-3.5">
      <p className="text-[10.5px] font-bold uppercase tracking-wide text-amber-800">Book instead</p>
      <p className={`mt-1 text-sm text-ink ${routeMoves ? 'font-extrabold' : 'font-bold'}`}>{routeOf(leg)}</p>
      <p className={`text-xs ${dateMoves ? 'font-bold text-ink' : 'text-slate-600'}`}>
        {formatDate(leg.travel_date) || '—'}
        {dateMoves ? <span className="ml-1.5 rounded-full bg-amber-100 px-1.5 py-px text-[10px] font-bold text-amber-800">new date</span> : null}
      </p>
      {lines.length ? (
        <div className="mt-2.5 space-y-0.5">
          <p className="text-[11px] font-semibold text-slate-700">
            {leg.pick.choice === 'times' ? (self ? 'Any train in your class' : 'Any train in the traveller’s class') : busTypesText(leg.pick.bus_types) || 'Any bus'}
          </p>
          {lines.map((line) => (
            <p key={line} className="flex items-center gap-1.5 text-[11px] text-slate-600">
              <Clock size={11} className="flex-none text-amber-700" /> {line}
            </p>
          ))}
        </div>
      ) : self ? (
        <p className="mt-2.5 text-[11px] text-slate-600">Book it yourself, then add the new ticket below.</p>
      ) : null}
    </div>
  );
}

/**
 * The agent's page look (`solid`, also the traveller's own dialog with `self` wording, a receipt
 * drop zone and the claim tick), matching its ticket upload card (SegmentUploadForm): the route
 * in a header strip, the ticket as booked beside where it's to go instead, the drop zone for the
 * new ticket, the fields in one row, and Save at the bottom right with what's still missing.
 */
function SolidTaskCard({ task, self, fields, patch, read, pickTicket, missing, busy, onSubmit }) {
  const reschedule = task.kind === RESCHEDULE;
  const filled = read?.filled || [];
  const [providerLabel, providerHint] = PROVIDER_FIELD[task.mode] || ['Provider', 'e.g. IndiGo, Indian Railways'];
  const word = providerWord(task.mode);
  const flightPicks = reschedule && task.new_leg?.pick && !['times', 'bus'].includes(task.new_leg.pick.choice);
  const chargesAbove0 = Number(fields.charges) > 0;
  return (
    <form onSubmit={onSubmit} className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-slate-100 px-5 py-3">
        <ModeIcon mode={task.mode} className="text-slate-400" />
        <span
          className={`inline-flex flex-none items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-extrabold uppercase tracking-wide ${
            reschedule ? 'bg-amber-50 text-amber-800 ring-1 ring-amber-200' : 'bg-rose-50 text-rose-700 ring-1 ring-rose-200'
          }`}
        >
          {reschedule ? <CalendarClock size={11} /> : <Ban size={11} />} {reschedule ? 'Reschedule' : 'Cancel'}
        </span>
        <span className="min-w-0 truncate text-sm font-bold text-ink">{routeOf(task.old_leg)}</span>
        <span className="flex-1" />
        {task.change_reference ? <span className="whitespace-nowrap text-[11px] font-semibold text-slate-400">{task.change_reference}</span> : null}
      </div>

      <div className="space-y-4 p-5">
        {reschedule ? (
          <div className="grid items-stretch gap-2 sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">
            <OldTicketBox task={task} newLeg={task.new_leg} />
            <span className="grid place-items-center text-slate-300" aria-hidden="true">
              <ArrowRight size={18} className="rotate-90 sm:rotate-0" />
            </span>
            <NewJourneyBox task={task} self={self} />
          </div>
        ) : (
          <OldTicketBox task={task} cancel />
        )}

        {flightPicks ? <TravelerPick pick={task.new_leg.pick} /> : null}

        {reschedule ? (
          <>
            <div>
              <span className={SOLID_LABEL}>New ticket</span>
              <TicketDropZone file={fields.file} read={read} readOk={filled.length > 0} onFile={pickTicket} label="New ticket file" />
            </div>
            <div className="grid gap-x-4 gap-y-3.5 sm:grid-cols-3">
              <label className="block">
                <span className={SOLID_LABEL}>
                  PNR / booking ref
                  <AutoFilled on={filled.includes('pnr')} />
                </span>
                <input
                  className={`${SOLID_FIELD} font-mono placeholder:font-sans`}
                  placeholder={task.mode === 'TRAIN' ? 'e.g. 4521873690' : 'e.g. AB12CD'}
                  value={fields.pnr}
                  onChange={(e) => patch({ pnr: e.target.value })}
                />
              </label>
              <label className="block">
                <span className={SOLID_LABEL}>
                  {providerLabel}
                  <AutoFilled on={filled.includes('provider')} />
                </span>
                <input className={SOLID_FIELD} placeholder={providerHint} value={fields.provider} onChange={(e) => patch({ provider: e.target.value })} />
              </label>
              <label className="block">
                <span className={SOLID_LABEL}>
                  New fare
                  <AutoFilled on={filled.includes('amount')} />
                </span>
                <span className="relative block">
                  <span className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-sm text-slate-400">₹</span>
                  <input
                    type="number"
                    min="0.01"
                    step="0.01"
                    inputMode="decimal"
                    className={`${SOLID_FIELD} pl-7 tabular-nums`}
                    placeholder="As on the ticket"
                    value={fields.amount}
                    onChange={(e) => patch({ amount: e.target.value })}
                  />
                </span>
              </label>
            </div>
          </>
        ) : null}

        <div className="grid items-end gap-x-4 gap-y-1.5 sm:grid-cols-3">
          <label className="block">
            <span className={SOLID_LABEL}>{reschedule ? 'Charges for the change' : 'Cancellation charges'}</span>
            <span className="relative block">
              <span className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-sm text-slate-400">₹</span>
              <input
                type="number"
                min="0"
                step="0.01"
                inputMode="decimal"
                className={`${SOLID_FIELD} pl-7 tabular-nums`}
                placeholder="0 if there were none"
                value={fields.charges}
                onChange={(e) => patch({ charges: e.target.value })}
              />
            </span>
          </label>
          <p className="pb-2.5 text-xs text-slate-500 sm:col-span-2">
            {self
              ? `What the ${word} charged to ${reschedule ? 'change or cancel your old ticket' : 'cancel it'} — enter 0 if nothing. Add the receipt below to claim it back.`
              : `What the ${word} charged to ${reschedule ? 'change or cancel the old ticket' : 'cancel it'} — enter 0 if nothing. It’s added to the trip’s costs.`}
          </p>
        </div>

        {self ? (
          <>
            <div>
              <span className={`${SOLID_LABEL} flex-wrap gap-x-1`}>
                Receipt for the charges
                <span className="font-normal text-slate-400">{chargesAbove0 ? '(needed for charges above ₹0)' : '(only if there were charges)'}</span>
              </span>
              <TicketDropZone
                compact
                file={fields.receipt}
                onFile={(file) => patch({ receipt: file })}
                label="Receipt file"
                prompt="Drop the receipt here, or choose a file"
                promptHint="The airline’s, railway’s or operator’s refund or charges note — PDF or picture"
                chosenHint="Attached — it becomes the bill for these charges"
              />
            </div>
            <label
              className={`flex cursor-pointer items-start gap-2.5 rounded-xl border px-3.5 py-3 text-sm transition-colors ${
                fields.claim ? 'border-brand/40 bg-brand/5' : 'border-slate-200 hover:bg-slate-50'
              }`}
            >
              <input type="checkbox" className="mt-0.5 h-4 w-4 accent-brand" checked={fields.claim} onChange={(e) => patch({ claim: e.target.checked })} />
              <span>
                <span className="block font-semibold text-ink">Add to my travel claim</span>
                <span className="block text-xs text-slate-500">
                  Puts {reschedule ? 'the new ticket and the receipt' : 'the receipt'} in Upload Invoice, ready to add to your claim for this trip.
                </span>
              </span>
            </label>
          </>
        ) : reschedule ? (
          <label className="block">
            <span className={SOLID_LABEL}>
              Note for the traveller <span className="ml-1 font-normal text-slate-400">(optional)</span>
            </span>
            <textarea
              rows={2}
              className={`${SOLID_FIELD} h-auto resize-y py-2.5`}
              placeholder="e.g. Same coach and berth as before"
              value={fields.notes_for_employee}
              onChange={(e) => patch({ notes_for_employee: e.target.value })}
            />
          </label>
        ) : null}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-slate-100 bg-slate-50 px-5 py-3">
        <p className="min-w-0 flex-1 text-xs text-slate-500">
          {missing.length
            ? `Add ${listText(missing)} to save.`
            : self
              ? reschedule
                ? 'Saving puts the new ticket on your trip.'
                : 'Everything’s in — HR are told it’s cancelled.'
              : reschedule
                ? 'Saving sends the new ticket to the traveller.'
                : 'Everything’s in — the traveller and HR are told it’s cancelled.'}
        </p>
        <button
          type="submit"
          disabled={busy || missing.length > 0}
          className={`inline-flex h-10 w-full items-center justify-center gap-1.5 rounded-lg px-5 text-sm font-bold text-white disabled:cursor-not-allowed disabled:bg-slate-300 sm:w-auto ${
            reschedule ? 'bg-brand hover:bg-brand/90' : 'bg-rose-600 hover:bg-rose-700'
          }`}
        >
          {reschedule ? <CheckCircle2 size={15} /> : <Ban size={15} />}
          {busy ? 'Saving…' : reschedule ? 'Save the new ticket' : 'Mark cancelled'}
        </button>
      </div>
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
