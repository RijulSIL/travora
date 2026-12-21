import { pickedOptions } from './travelRequestView';

/*
 * Changes to an approved or booked trip (since 14/12/2026): the traveller keeps, changes or
 * removes its legs and adds new ones; the change goes through the Travel requests approval route
 * and, once approved, is applied to the same trip (travel_change_service on the server).
 *
 * How each leg is read — the same rules as the server's plan_change, which has the last word:
 *   KEEP    the leg as it was;
 *   CHANGE  same mode and same booker, with its route, date or choice of travel changed (a
 *           ticketed one is rescheduled);
 *   ADD     a new leg — or a leg whose mode or booker changed, which is a new leg in place of the
 *           old one (`replaces`), the old one being REMOVEd (`replaced_by`): its booker cancels,
 *           the new one books;
 *   REMOVE  a leg taken off the trip (a ticketed one is cancelled).
 */

export const KEEP = 'KEEP';
export const CHANGE = 'CHANGE';
export const ADD = 'ADD';
export const REMOVE = 'REMOVE';

// The trip statuses a change can be asked for on (travel_change_service.CHANGEABLE_STATUSES).
export const CHANGEABLE = ['APPROVED', 'PARTIALLY_BOOKED', 'BOOKED'];
// A change's reason, as the server checks it.
export const REASON_MIN = 5;
export const REASON_MAX = 1000;
// On a flight's diff entry (`air_travel`): air travel was already approved for the trip, so the
// change raised no exception and the flight is highlighted for the approvers.
export const AIR_ALREADY_APPROVED = 'ALREADY_APPROVED';

const norm = (v) => String(v ?? '').trim().toLowerCase();
const day = (v) => String(v || '').slice(0, 10);

/** What a choice of travel says (admin_edit_service._pick_key): to tell a new choice from the old one. */
export function pickKey(pick) {
  if (!pick) return '';
  return JSON.stringify([
    pick.choice || null,
    pickedOptions(pick).map((o) => [String(o.name || ''), String(o.number || ''), String(o.depart_time || '')]),
    String(pick.note || '').split(/\s+/).filter(Boolean).join(' '),
    [...(pick.time_windows || [])].sort(),
    [...(pick.bus_types || [])].sort(),
    String(pick.leave_after || ''),
    String(pick.reach_by || ''),
  ]);
}

/** Whether `leg` goes where `old` went, on the same day (mode and booker aside). */
export const sameRouteAndDay = (old, leg) =>
  norm(old.from_city) === norm(leg.from_city) && norm(old.to_city) === norm(leg.to_city) && day(old.travel_date) === day(leg.travel_date);

/**
 * The trip as the traveller wants it (`after`: legs in travel order, each { seq — one of the
 * trip's own legs, or null for a new one — mode, from_city, to_city, travel_date, booked_by,
 * pick }) against the trip as it is (`before`: the change form's legs), as the server's diff:
 * [{ kind, seq, old?, new?, ticketed?, replaces?, replaced_by? }], in date order (a removed leg
 * before what's added on its day). New legs get numbers after the trip's own, for keys only:
 * the server numbers them for good.
 */
export function classifyChange(before, after) {
  const bySeq = new Map(before.map((l) => [l.seq, l]));
  let nextSeq = Math.max(0, ...before.map((l) => Number(l.seq) || 0)) + 1;
  const kept = new Set();
  const replaced = new Map();
  const diff = [];
  after.forEach((leg) => {
    const old = leg.seq != null ? bySeq.get(leg.seq) : null;
    let kind = ADD;
    if (old && old.mode === leg.mode && old.booked_by === leg.booked_by) {
      // Only the time or flight changed still counts, as does a choice for a leg that had none.
      const newChoice = leg.booked_by === 'COMPANY' && leg.pick && (!old.pick || pickKey(leg.pick) !== pickKey(old.pick));
      kind = sameRouteAndDay(old, leg) && !newChoice ? KEEP : CHANGE;
    }
    const fresh = {
      mode: leg.mode,
      from_city: String(leg.from_city || '').trim(),
      to_city: String(leg.to_city || '').trim(),
      travel_date: day(leg.travel_date),
      booked_by: leg.booked_by,
      pick: leg.booked_by === 'COMPANY' ? (kind === KEEP ? old.pick : leg.pick) || null : null,
    };
    let seq;
    if (kind === ADD) {
      seq = nextSeq;
      nextSeq += 1;
      if (old) replaced.set(old.seq, seq);
    } else {
      seq = old.seq;
      kept.add(seq);
    }
    const entry = { kind, seq, new: { seq, ...fresh } };
    if (kind !== ADD) {
      entry.old = old;
      entry.ticketed = Boolean(old.ticket);
    } else if (old) {
      entry.replaces = old.seq;
    }
    diff.push(entry);
  });
  before.forEach((old) => {
    if (kept.has(old.seq)) return;
    const entry = { kind: REMOVE, seq: old.seq, old, ticketed: Boolean(old.ticket) };
    if (replaced.has(old.seq)) entry.replaced_by = replaced.get(old.seq);
    diff.push(entry);
  });
  const when = (e) => [day((e.kind === REMOVE ? e.old : e.new).travel_date), e.kind === REMOVE ? 0 : 1, Number(e.seq) || 0];
  return diff
    .map((e, i) => ({ e, i, k: when(e) }))
    .sort((a, b) => (a.k[0] < b.k[0] ? -1 : a.k[0] > b.k[0] ? 1 : a.k[1] - b.k[1] || a.k[2] - b.k[2] || a.i - b.i))
    .map((x) => x.e);
}

/** Whether a diff changes anything at all. */
export const changesSomething = (diff) => diff.some((e) => e.kind !== KEEP);

/**
 * The diff as the screens show it: one item per leg — a leg replaced by another (its mode or
 * booker changed) is one item with both — each { kind: KEEP | CHANGE | ADD | REMOVE | REPLACE,
 * seq, old, new, ticketed }.
 */
export function changeItems(diff) {
  const removed = new Map(diff.filter((e) => e.kind === REMOVE).map((e) => [e.seq, e]));
  const items = [];
  diff.forEach((e) => {
    if (e.kind === REMOVE && e.replaced_by != null) return;
    if (e.kind === ADD && e.replaces != null) {
      const gone = removed.get(e.replaces);
      items.push({ kind: 'REPLACE', seq: e.seq, old: gone?.old || null, new: e.new, ticketed: Boolean(gone?.ticketed), airTravel: e.air_travel || null });
      return;
    }
    items.push({ kind: e.kind, seq: e.seq, old: e.old || null, new: e.new || null, ticketed: Boolean(e.ticketed), airTravel: e.air_travel || null });
  });
  return items;
}

/** Whether a change adds or changes a flight. */
export const touchesFlights = (diff) => (diff || []).some((e) => (e.kind === ADD || e.kind === CHANGE) && e.new?.mode === 'FLIGHT');

/**
 * The form's own diff marked as the server will mark it (travel_change_service.air_travel_on_change):
 * when the traveller's level needs air travel approved and it already is for this trip, each flight
 * the change adds or changes is highlighted, not sent for an exception. `airTravel`: the change
 * form's { needs_approval, approved_for_trip }.
 */
export function markAirTravel(diff, airTravel) {
  if (!airTravel?.needs_approval || !airTravel?.approved_for_trip) return diff;
  return diff.map((e) => ((e.kind === ADD || e.kind === CHANGE) && e.new?.mode === 'FLIGHT' ? { ...e, air_travel: AIR_ALREADY_APPROVED } : e));
}

/** How a change reads in a pill: its status in plain words and a tone. */
export function changeStatus(change) {
  switch (change?.status) {
    case 'PENDING':
      return { label: 'Waiting for approval', tone: 'amber' };
    case 'PENDING_EXCEPTION':
      return { label: 'Exception review', tone: 'amber' };
    case 'APPROVED':
      return { label: 'Approved', tone: 'ok' };
    case 'REJECTED':
      return { label: 'Rejected', tone: 'rose' };
    case 'WITHDRAWN':
      return { label: 'Withdrawn', tone: 'slate' };
    case 'CANCELLED':
      return { label: 'Cancelled', tone: 'slate' };
    default:
      return { label: String(change?.status || '').toLowerCase(), tone: 'slate' };
  }
}

export const isOpenChange = (change) => change?.status === 'PENDING' || change?.status === 'PENDING_EXCEPTION';

/**
 * Whether the traveller can ask to change this trip from its row: approved or booked, not over,
 * no change already waiting (the server checks again: travel_change_service.why_not_changeable).
 * A trip IT Admin reopened after a reported issue can change even when it's over.
 */
export function canAskForChange(request, view) {
  if (!CHANGEABLE.includes(request?.status)) return false;
  if (request.open_change) return false;
  if (request.issue?.status === 'REOPENED') return true;
  return !view?.past && !view?.cancelledBooking;
}

/** Where a reported issue stands, for the traveller (trip_issue_service). */
export function issueStatus(issue) {
  switch (issue?.status) {
    case 'OPEN':
      return { label: 'Issue reported', tone: 'amber', text: 'IT Admin will look at it and either reopen the trip for you to request a change, or reply.' };
    case 'REOPENED':
      return { label: 'Reopened for a change', tone: 'sky', text: 'IT Admin reopened this trip: request your change now. It goes through the usual approvals.' };
    case 'CHANGE_REQUESTED':
      return { label: 'Change requested', tone: 'emerald', text: 'You requested a change after your issue. Its approval shows under Changes.' };
    case 'CLOSED':
      return { label: 'Issue closed', tone: 'slate', text: 'IT Admin closed the issue you reported.' };
    default:
      return null;
  }
}

/**
 * The change form's legs sent in travel order (a stable sort by date, so legs on the same day
 * keep the order they were entered in): the server wants them in date order.
 */
export function inTravelOrder(legs) {
  return legs
    .map((leg, i) => ({ leg, i }))
    .sort((a, b) => {
      const da = day(a.leg.travel_date);
      const db = day(b.leg.travel_date);
      return da < db ? -1 : da > db ? 1 : a.i - b.i;
    })
    .map((x) => x.leg);
}
