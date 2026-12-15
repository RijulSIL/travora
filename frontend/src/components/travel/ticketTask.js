/**
 * The old tickets an approved trip change left to cancel or reschedule (the server's
 * travel_ticket_task_service): what each says, what its form still needs, and what it sends.
 *
 * A task (task_out): { id, change_reference, leg_sequence, kind: CANCEL | RESCHEDULE, mode, booker:
 * COMPANY | SELF, status: OPEN | DONE | VOID, old_leg, old_ticket: {pnr, provider, amount}, new_leg,
 * outcome: CANCELLED | RESCHEDULED | REBOOKED, charges, done_at, done_by, has_receipt }.
 */
import { formatCurrency } from '../../utils/formatters';

export const CANCEL = 'CANCEL';
export const RESCHEDULE = 'RESCHEDULE';
export const RESCHEDULED = 'RESCHEDULED';
export const REBOOKED = 'REBOOKED';

const PROVIDER_WORDS = { FLIGHT: 'airline', TRAIN: 'railway', BUS: 'bus operator' };
export const providerWord = (mode) => PROVIDER_WORDS[mode] || 'provider';

export const EMPTY_TASK_FIELDS = {
  charges: '',
  outcome: RESCHEDULED,
  file: null,
  ref: null, // the traveller's new ticket, as the server saved it when it was read
  filename: '',
  pnr: '',
  provider: '',
  amount: '',
  notes_for_employee: '',
  note: '',
  receipt: null,
  claim: true,
};

/** The open tasks of a trip, optionally only one booker's (COMPANY / SELF). */
export function openTasks(tasks, booker = null) {
  return (tasks || []).filter((t) => t.status === 'OPEN' && (!booker || t.booker === booker));
}

/** 'Cancel Agra → Delhi · 23/01/2027' / 'Reschedule Delhi → Agra · 20/01/2027 to … · 22/01/2027'. */
export function taskTitle(task) {
  const old = task?.old_leg?.label || 'the ticket';
  if (task?.kind === CANCEL) return `Cancel ${old}`;
  return `Reschedule ${old} to ${task?.new_leg?.label || 'the new date'}`;
}

/** Charges typed in: required, ₹0 allowed, never negative. */
export function chargesValid(value) {
  const text = String(value ?? '').replace(/[,₹\s]/g, '');
  if (!text) return false;
  const n = Number(text);
  return Number.isFinite(n) && n >= 0;
}

const chargesAbove0 = (value) => chargesValid(value) && Number(String(value).replace(/[,₹\s]/g, '')) > 0;

/** What the form still needs, in words ([] when it can be sent). `self`: the traveller's own ticket
 * (a receipt for charges above ₹0; the new ticket read first). */
export function taskMissing(task, fields, { self = false } = {}) {
  const missing = [];
  if (task.kind === RESCHEDULE) {
    if (!fields.file && !fields.ref) missing.push('the new ticket');
    if (!String(fields.pnr || '').trim()) missing.push('the PNR');
    if (!String(fields.provider || '').trim()) missing.push(`the ${providerWord(task.mode)}`);
    if (!(Number(fields.amount) > 0)) missing.push('the fare');
  }
  if (!chargesValid(fields.charges)) missing.push('the charges (0 if none)');
  if (self && chargesAbove0(fields.charges) && !fields.receipt) missing.push('the receipt for the charges');
  return missing;
}

/** The form as the server takes it: the desk's or agent's (`self` false) or the traveller's. */
export function taskFormData(task, fields, { self = false } = {}) {
  const fd = new FormData();
  fd.append('charges', String(fields.charges).replace(/[,₹\s]/g, ''));
  if (task.kind === RESCHEDULE) {
    fd.append('outcome', fields.outcome || RESCHEDULED);
    if (self) {
      fd.append('ticket_ref', fields.ref || '');
      fd.append('ticket_filename', fields.filename || '');
      fd.append('pnr', fields.pnr || '');
      fd.append('provider', fields.provider || '');
      fd.append('amount', String(fields.amount || ''));
    } else {
      fd.append('file', fields.file);
      fd.append('pnr_or_booking_ref', fields.pnr || '');
      fd.append('provider', fields.provider || '');
      fd.append('ticket_amount', String(fields.amount || ''));
      fd.append('notes_for_employee', fields.notes_for_employee || '');
    }
  }
  if (self) {
    if (fields.receipt) fd.append('receipt', fields.receipt);
    fd.append('claim', fields.claim ? 'true' : 'false');
  } else if (String(fields.note || '').trim()) {
    fd.append('note', fields.note.trim());
  }
  return fd;
}

/** How a finished task went: 'Cancelled · ₹350 charges', 'Rescheduled · no charges', … */
export function outcomeText(task) {
  if (task?.status === 'VOID') return 'No longer needed';
  if (task?.status !== 'DONE') return null;
  const how = {
    CANCELLED: 'Cancelled',
    RESCHEDULED: 'Rescheduled',
    REBOOKED: 'Cancelled and booked again',
  }[task.outcome] || 'Done';
  const charges = Number(task.charges || 0);
  return `${how} · ${charges > 0 ? `${formatCurrency(charges)} charges` : 'no charges'}`;
}

/** Who still has to do an open task: 'the flight agent', 'the Travel Desk', 'the traveller'. */
export function whoDoes(task, { agentModes = [] } = {}) {
  if (task.booker === 'SELF') return 'the traveller';
  if (['FLIGHT', 'TRAIN'].includes(task.mode) && agentModes.includes(task.mode)) {
    return task.mode === 'FLIGHT' ? 'the flight agent' : 'the train agent';
  }
  return 'the Travel Desk';
}
