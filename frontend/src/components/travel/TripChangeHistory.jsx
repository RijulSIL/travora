import { ArrowRight, Bus, ChevronDown, FileText, Plane, TrainFront } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';

import { reimbursementApi } from '../../services/reimbursementApi';
import { showToast } from '../../store/toastStore';
import { formatDate, formatDatetime, formatWeekdayDate } from '../../utils/formatters';
import ConfirmDialog from '../ui/ConfirmDialog';
import { MODE_NAME, pickSummary } from './travelRequestView';
import { outcomeText, taskTitle } from './ticketTask';
import { AIR_ALREADY_APPROVED, changeItems, changeStatus, isOpenChange } from './tripChange';

/*
 * A trip's changes (travel_change_service): what each one does to the legs, before → after
 * (ChangeDiffList, also on the change form's review and the approver's panel), and the trip's
 * history of changes with where each stands (TripChangeHistory). The traveller can withdraw a
 * change still waiting for approval.
 * `quiet`: show nothing while loading or when they can't be loaded.
 */

const MODE_ICON = { FLIGHT: Plane, TRAIN: TrainFront, BUS: Bus };
const TAG = {
  KEEP: ['No change', 'bg-slate-100 text-slate-500'],
  CHANGE: ['Changed', 'bg-amber-50 text-amber-800'],
  ADD: ['New leg', 'bg-emerald-50 text-emerald-700'],
  REMOVE: ['Removed', 'bg-rose-50 text-rose-700'],
  REPLACE: ['Replaced', 'bg-sky-50 text-sky-800'],
};
const PILL = {
  ok: 'bg-emerald-50 text-emerald-700',
  amber: 'bg-amber-50 text-amber-700',
  rose: 'bg-rose-50 text-rose-700',
  slate: 'bg-slate-100 text-slate-500',
};
const EYEBROW = 'mb-2 text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400';
const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

const legText = (leg) => `${cap(leg.from_city)} → ${cap(leg.to_city)} · ${formatWeekdayDate(leg.travel_date) || formatDate(leg.travel_date) || '—'}`;

function bookerText(who, viewer) {
  if (who === 'SELF') return viewer === 'traveller' ? 'booked by you' : 'booked by the employee';
  return 'booked by the company';
}

/** Who deals with a company leg's ticket: the agent for its mode, or the Travel Desk for a bus. */
const companyBooker = (mode) => (mode === 'FLIGHT' ? 'the flight agent' : mode === 'TRAIN' ? 'the train agent' : 'the travel desk');

/** The ticket a leg had: "PNR ABC123", or "the ticket". */
const ticketName = (leg) => (leg?.ticket?.pnr ? `PNR ${leg.ticket.pnr}` : 'the ticket');

/** What happens after approval to one item's tickets, in a sentence ('' when nothing does). */
export function itemConsequence(item, viewer = 'traveller') {
  const you = viewer === 'traveller';
  const whoFor = (leg) => (leg.booked_by === 'SELF' ? (you ? 'you' : 'the employee') : companyBooker(leg.mode));
  const verb = (leg, plain, s) => (leg.booked_by === 'SELF' && you ? plain : s);
  switch (item.kind) {
    case 'CHANGE':
      return item.ticketed
        ? `${cap(ticketName(item.old))} is rescheduled by ${whoFor(item.old)}; charges may apply.`
        : item.new.booked_by === 'SELF'
          ? `Not booked yet: ${whoFor(item.new)} ${verb(item.new, 'book', 'books')} it as changed.`
          : `Not booked yet: ${whoFor(item.new)} gets the new details.`;
    case 'REMOVE':
      return item.ticketed ? `${cap(ticketName(item.old))} is cancelled by ${whoFor(item.old)}; charges may apply.` : 'Not booked yet: nothing to cancel.';
    case 'REPLACE':
      return `${item.ticketed ? `${cap(ticketName(item.old))} is cancelled by ${whoFor(item.old)}, and ` : ''}${whoFor(item.new)} ${verb(item.new, 'book', 'books')} the new leg.`;
    case 'ADD':
      return `${cap(whoFor(item.new))} ${verb(item.new, 'book', 'books')} it once the change is approved.`;
    default:
      return '';
  }
}

/** How the leg travels: "Flight · booked by the company · IndiGo 6E 6207, 09:30". */
function legHow(leg, viewer, { withPick = true } = {}) {
  return [MODE_NAME[leg.mode] || leg.mode, bookerText(leg.booked_by, viewer), withPick && leg.booked_by !== 'SELF' && leg.pick ? pickSummary(leg.pick) : null]
    .filter(Boolean)
    .join(' · ');
}

/** What changed on a leg whose mode or booker changed: "by flight instead of train". */
function replaceHow(item, viewer) {
  if (!item.old) return '';
  const bits = [];
  if (item.old.mode !== item.new.mode) bits.push(`by ${(MODE_NAME[item.new.mode] || '').toLowerCase()} instead of ${(MODE_NAME[item.old.mode] || '').toLowerCase()}`);
  if (item.old.booked_by !== item.new.booked_by) bits.push(item.new.booked_by === 'SELF' ? (viewer === 'traveller' ? 'booked by you now' : 'booked by the employee now') : 'booked by the company now');
  return bits.join(', ');
}

/**
 * A change, leg by leg: what each leg was and becomes, and what happens to its ticket.
 * `diff`: the server's (or classifyChange's) diff; `viewer`: 'traveller' or 'approver';
 * `showKept`: list the legs that stay as they are too.
 */
export function ChangeDiffList({ diff, viewer = 'traveller', showKept = true }) {
  const items = changeItems(diff || []).filter((item) => showKept || item.kind !== 'KEEP');
  if (!items.length) return <p className="text-xs text-slate-500">No legs.</p>;
  return (
    <ol className="flex flex-col gap-1.5" aria-label="Legs, before and after the change">
      {items.map((item) => {
        const leg = item.new || item.old;
        const Icon = MODE_ICON[leg.mode] || FileText;
        const [tag, tagClass] = TAG[item.kind] || TAG.KEEP;
        const kept = item.kind === 'KEEP';
        const struck = item.kind === 'REMOVE';
        const moved = item.old && item.new && legText(item.old) !== legText(item.new);
        const note = itemConsequence(item, viewer);
        const how = item.kind === 'REPLACE' ? replaceHow(item, viewer) : '';
        // A flight on a trip that already has air travel approved: no exception, highlighted instead.
        const airApproved = item.airTravel === AIR_ALREADY_APPROVED;
        return (
          <li
            key={`${item.kind}-${item.seq}`}
            className={`grid grid-cols-[26px_minmax(0,1fr)] gap-2.5 rounded-[10px] border px-2.5 py-2 ${
              airApproved ? 'border-sky-300 bg-sky-50/70 ring-1 ring-sky-200' : kept ? 'border-slate-100 bg-slate-50/60' : 'border-slate-200 bg-white'
            }`}
          >
            <span className={`mt-0.5 flex h-[26px] w-[26px] items-center justify-center rounded-lg ${kept ? 'bg-slate-100 text-slate-400' : 'bg-slate-100 text-slate-600'}`}>
              <Icon size={14} />
            </span>
            <div className="min-w-0">
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                <span className={`whitespace-nowrap rounded-full px-2 py-px text-[10.5px] font-bold ${tagClass}`}>{tag}</span>
                {moved ? (
                  <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 text-[12.5px]">
                    <s className="text-slate-400 decoration-slate-300">{legText(item.old)}</s>
                    <ArrowRight size={12} className="flex-none text-slate-400" aria-label="becomes" />
                    <b className="text-ink">{legText(item.new)}</b>
                  </span>
                ) : (
                  <b className={`text-[12.5px] ${struck ? 'text-slate-400 line-through decoration-slate-300' : kept ? 'font-semibold text-slate-500' : 'text-ink'}`}>{legText(leg)}</b>
                )}
              </div>
              <p className={`mt-0.5 text-[11.5px] ${kept || struck ? 'text-slate-400' : 'text-slate-600'}`}>
                {item.kind === 'REPLACE' && how ? <b className="font-semibold text-sky-800">{cap(how)} · </b> : null}
                {legHow(struck ? item.old : leg, viewer, { withPick: !struck })}
                {item.kind === 'CHANGE' && !moved ? ' · a different choice of travel' : ''}
              </p>
              {note ? <p className={`mt-0.5 text-[11.5px] ${item.ticketed ? 'font-semibold text-amber-800' : 'text-slate-500'}`}>{note}</p> : null}
              {kept && item.old?.ticket ? <p className="mt-0.5 text-[11.5px] text-slate-400">Keeps {ticketName(item.old)}</p> : null}
              {airApproved ? (
                <p className="mt-1 inline-flex items-center gap-1 rounded-full bg-sky-100 px-2 py-0.5 text-[11px] font-bold text-sky-900">
                  <Plane size={11} /> Air travel already approved for this trip · no exception needed
                </p>
              ) : null}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

/** One line on where a change stands. */
function standing(change, viewer) {
  const you = viewer === 'traveller';
  switch (change.status) {
    case 'PENDING':
      return `Waiting on ${change.waiting_on || 'approval'}${change.sla_deadline_at ? ` · due ${formatDate(change.sla_deadline_at)}` : ''}. Until it’s approved, the trip and its tickets stay as they are.`;
    case 'PENDING_EXCEPTION':
      return `Waiting on the exception route${change.exception?.reference ? ` (${change.exception.reference})` : ''}. Until it’s approved, the trip and its tickets stay as they are.`;
    case 'APPROVED':
      return `Approved ${change.decided_at ? formatDate(change.decided_at) : ''}${change.decided_by_name ? ` by ${change.decided_by_name}` : ''}. The trip was updated.`;
    case 'REJECTED':
      return `Rejected${change.decided_by_name ? ` by ${change.decided_by_name}` : ''}${change.rejection_reason ? `: “${change.rejection_reason}”` : ''}. The trip stayed as it was.`;
    case 'WITHDRAWN':
      return `${you ? 'You withdrew it' : 'Withdrawn by the employee'}${change.decided_at ? ` on ${formatDate(change.decided_at)}` : ''}. The trip stayed as it was.`;
    case 'CANCELLED':
      return `Closed without a decision${change.rejection_reason ? `: ${change.rejection_reason}` : ''}`;
    default:
      return '';
  }
}

/** One change: its number, status, reason, the change in lines, and its legs when opened. */
export function ChangeCard({ change, viewer = 'traveller', onWithdraw, withdrawing = false, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen);
  const status = changeStatus(change);
  const openChange = isOpenChange(change);
  return (
    <div className={`rounded-[11px] border bg-white ${openChange ? 'border-amber-200' : 'border-slate-200'}`}>
      <div className="flex flex-wrap items-start justify-between gap-2 px-3 pt-2.5">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <b className="text-[13px] text-ink">Change {change.change_number}</b>
            <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-bold ${PILL[status.tone]}`}>{status.label}</span>
            <span className="text-[11.5px] text-slate-500">
              asked {change.created_at ? formatDatetime(change.created_at) : ''}
              {viewer !== 'traveller' && change.employee_name ? ` by ${change.employee_name}` : ''}
            </span>
          </div>
          <p className="mt-1 text-[11.5px] text-slate-600">{standing(change, viewer)}</p>
        </div>
        {openChange && onWithdraw ? (
          <button
            type="button"
            onClick={() => onWithdraw(change)}
            disabled={withdrawing}
            className="inline-flex h-7 items-center rounded-lg border border-rose-200 bg-white px-2.5 text-[11.5px] font-bold text-rose-700 hover:bg-rose-50 disabled:opacity-50"
          >
            {withdrawing ? 'Withdrawing…' : 'Withdraw'}
          </button>
        ) : null}
      </div>
      <div className="px-3 pb-2.5 pt-1.5">
        {change.reason ? (
          <p className="mb-1.5 rounded-lg border border-l-[3px] border-slate-200 border-l-slate-400 bg-slate-50/60 px-2.5 py-1.5 text-[12px] text-slate-700">
            <span className="mb-0.5 block text-[10px] font-extrabold uppercase tracking-[0.06em] text-slate-400">Why</span>
            <span className="whitespace-pre-wrap break-words">{change.reason}</span>
          </p>
        ) : null}
        {(change.summary || []).length ? (
          <ul className="mb-1 list-disc space-y-0.5 pl-4 text-[12px] text-slate-700">
            {change.summary.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        ) : null}
        <ChangeTickets tasks={change.tasks} viewer={viewer} />
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="inline-flex items-center gap-1 text-[11.5px] font-bold text-brand hover:underline"
        >
          {open ? 'Hide the legs' : 'Show the legs, before and after'}
          <ChevronDown size={12} className={`transition-transform ${open ? 'rotate-180' : ''}`} />
        </button>
        {open ? (
          <div className="mt-2">
            <ChangeDiffList diff={change.diff} viewer={viewer} />
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** The old tickets the change left to cancel or reschedule: each one's outcome and charges, or who
 * still has to do it. */
function ChangeTickets({ tasks, viewer }) {
  if (!tasks?.length) return null;
  const waitingFor = (task) => {
    if (task.booker === 'SELF') return viewer === 'traveller' ? 'Waiting for you' : 'Waiting for the employee';
    return `Waiting for ${companyBooker(task.mode)}`;
  };
  return (
    <div className="mb-1.5 mt-1">
      <span className="mb-0.5 block text-[10px] font-extrabold uppercase tracking-[0.06em] text-slate-400">Tickets</span>
      <ul className="space-y-1">
        {tasks.map((task) => {
          const done = outcomeText(task);
          const removed = task.kind === 'CANCEL' && task.status === 'DONE';
          return (
            <li key={task.id} className="flex flex-wrap items-baseline gap-x-2 text-[12px]">
              <span className={`font-semibold ${removed ? 'text-slate-500 line-through decoration-rose-400' : 'text-slate-700'}`}>
                {taskTitle(task)}
                {task.old_ticket?.pnr ? ` (PNR ${task.old_ticket.pnr})` : ''}
              </span>
              <span
                className={`whitespace-nowrap rounded-full px-2 py-px text-[10.5px] font-bold ${
                  task.status === 'OPEN' ? PILL.amber : task.status === 'VOID' ? PILL.slate : PILL.ok
                }`}
              >
                {done || waitingFor(task)}
              </span>
              {task.status === 'DONE' && task.done_at ? (
                <span className="text-[11px] text-slate-500">
                  {task.done_by ? `${task.done_by} · ` : ''}
                  {formatDatetime(task.done_at)}
                </span>
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/**
 * The trip's changes, newest first (loaded when shown). `viewer`: 'traveller' (who can withdraw a
 * change still waiting) or anyone else who can open the trip; `onChanged`: after a withdrawal;
 * `refreshKey`: load again when it changes.
 */
export default function TripChangeHistory({ requestId, viewer = 'traveller', onChanged, refreshKey, quiet = false }) {
  const [changes, setChanges] = useState(undefined);
  const [withdrawing, setWithdrawing] = useState(null);
  const [confirm, setConfirm] = useState(null);

  const load = useCallback(async () => {
    try {
      const res = await reimbursementApi.travelTripChanges(requestId);
      setChanges(res.data || []);
    } catch {
      setChanges(false);
    }
  }, [requestId]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  const withdraw = async (change) => {
    setWithdrawing(change.id);
    try {
      await reimbursementApi.travelWithdrawChange(change.id);
      showToast(`Change ${change.change_number} withdrawn. Your trip stays as it was.`, 'success');
      await load();
      onChanged?.();
    } catch (err) {
      showToast(err.response?.data?.detail || 'Could not withdraw the change. Try again.', 'error');
    } finally {
      setWithdrawing(null);
    }
  };

  // `quiet` (All Requests, where most trips have no changes): nothing shows until there are some.
  if (changes === undefined) return quiet ? null : <p className="text-xs text-slate-500">Loading the changes…</p>;
  if (changes === false) return quiet ? null : <p className="text-xs text-rose-700">The trip’s changes couldn’t be loaded.</p>;
  if (!changes.length) return null;
  return (
    <section aria-label="Changes to this trip">
      <p className={EYEBROW}>Changes · {changes.length}</p>
      <div className="flex flex-col gap-2">
        {changes.map((change) => (
          <ChangeCard
            key={change.id}
            change={change}
            viewer={viewer}
            defaultOpen={isOpenChange(change)}
            withdrawing={withdrawing === change.id}
            onWithdraw={viewer === 'traveller' ? (c) => setConfirm(c) : undefined}
          />
        ))}
      </div>
      <ConfirmDialog
        open={Boolean(confirm)}
        title={confirm ? `Withdraw change ${confirm.change_number}?` : ''}
        description="It stops waiting for approval and your trip stays exactly as it is. You can ask for another change afterwards."
        confirmLabel="Withdraw change"
        confirmVariant="danger"
        onCancel={() => setConfirm(null)}
        onConfirm={() => {
          const c = confirm;
          setConfirm(null);
          if (c) withdraw(c);
        }}
      />
    </section>
  );
}
