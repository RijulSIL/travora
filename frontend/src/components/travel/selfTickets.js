import { selfSegments } from './legBooking';
import { openTasks } from './ticketTask';

/*
 * Legs the employee books themselves (a whole self-booked trip, or some legs of one booked both
 * ways — legBooking): once the trip is fully approved they upload a ticket for each of those legs. Each ticket is read as it's attached (booking reference, who it's with,
 * fare) and they check every field before submitting (self_booked_travel_service on the server).
 */

export const TICKET_FIELDS = ['pnr', 'provider', 'amount'];

/** A fare as typed ("₹4,500") as the server takes it ("4500"). */
export const plainAmount = (value) => String(value ?? '').replace(/[,₹\s]/g, '');

/**
 * What's missing on a leg's ticket, or null when it's complete. `all`: every leg's ticket by seq —
 * a ticket covering several legs (the same file on each, sharedTicket.js) may have ₹0 on a leg, as
 * long as its legs' fares add up to more than ₹0.
 */
export function selfTicketError(t, all = null) {
  if (!t?.ref) return 'Attach the ticket';
  if (!String(t.pnr || '').trim()) return 'Enter the booking reference (PNR)';
  if (!String(t.provider || '').trim()) return 'Enter who it’s with';
  const fare = (x) => Number(plainAmount(x?.amount));
  const amount = fare(t);
  const sameFile = Object.values(all || {}).filter((o) => o?.ref === t.ref);
  if (sameFile.length > 1) {
    if (String(t.amount ?? '').trim() === '' || !Number.isFinite(amount) || amount < 0) return 'Enter this leg’s fare in rupees (0 is fine)';
    const total = sameFile.reduce((sum, o) => sum + (fare(o) > 0 ? fare(o) : 0), 0);
    return total > 0 ? null : 'Enter the ticket’s fare in rupees';
  }
  if (!Number.isFinite(amount) || amount <= 0) return 'Enter the fare in rupees';
  return null;
}

/**
 * The legs a ticket just attached to leg `seq` also covers, filled in from it: each of
 * `alsoLegs` (what reading it found: [{seq, amount}]) that's one of the employee's legs waiting for a
 * ticket (`legSeqs`) and has no ticket of its own yet (or was on this leg's previous ticket,
 * `previousRef`). Returns { [seq]: ticket }.
 */
export function sharedTicketFills(seq, ticket, alsoLegs, tickets, legSeqs, previousRef = null) {
  const mine = new Set(legSeqs);
  const out = {};
  for (const leg of alsoLegs || []) {
    if (leg.seq === seq || !mine.has(leg.seq)) continue;
    const current = tickets[leg.seq];
    if (current?.ref && current.ref !== previousRef) continue;
    out[leg.seq] = {
      ref: ticket.ref,
      filename: ticket.filename,
      file: ticket.file,
      pnr: ticket.pnr,
      provider: ticket.provider,
      amount: leg.amount || '0',
      sharedFrom: seq,
    };
  }
  return out;
}

/** The checked tickets as they're submitted: one per leg, by the leg's `seq`. */
export function selfTicketsPayload(segments, tickets) {
  return segments.map((seg) => {
    const t = tickets[seg.seq] || {};
    return {
      seq: seg.seq,
      ref: t.ref,
      filename: t.filename || null,
      pnr_or_booking_ref: String(t.pnr || '').trim(),
      provider: String(t.provider || '').trim(),
      ticket_amount: plainAmount(t.amount),
    };
  });
}

/**
 * Fills a leg's fields from what reading its ticket found. A field is filled when it's empty or
 * still holds what reading the previous ticket put there; anything typed by hand is kept.
 * Returns the new fields and which ones were filled from this ticket.
 */
export function fillFromRead(current, previousRead, read) {
  const next = { ...current };
  const filled = [];
  for (const field of TICKET_FIELDS) {
    const value = read?.[field];
    if (!value) {
      // The previous ticket's value no longer applies when this one doesn't show it.
      if (previousRead?.[field] && current[field] === previousRead[field]) next[field] = '';
      continue;
    }
    const untouched = !String(current[field] || '').trim() || current[field] === previousRead?.[field];
    if (untouched) {
      next[field] = value;
      filled.push(field);
    }
  }
  return { fields: next, filled };
}

/** "Airline" for a flight, and so on: who the ticket is with. */
export function providerLabel(mode) {
  return { FLIGHT: 'Airline', TRAIN: 'Railway', BUS: 'Bus operator' }[mode] || 'Airline / railway / operator';
}

/** The legs the employee books themselves that don't have their ticket yet. */
export function selfLegsAwaiting(request) {
  return selfSegments(request).filter((s) => !s.ticket);
}

/**
 * Whether this request is approved and waiting on the employee's own tickets (the company may
 * already have booked its legs: partly booked).
 */
export function awaitingSelfTickets(request) {
  return ['APPROVED', 'PARTIALLY_BOOKED'].includes(request?.status) && selfLegsAwaiting(request).length > 0;
}

/** The tickets the employee booked themselves that an approved trip change left them to cancel or
 * rebook (OwnTicketTasksDialog). */
export function ownTicketTasks(request) {
  return openTasks(request?.tasks, 'SELF');
}
