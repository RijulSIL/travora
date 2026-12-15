import { dayOf, daysBetween, shortDate, today, weekdayDate } from '../home/HomeParts';
import { formatRole, formatTime, formatWeekdayDate } from '../../utils/formatters';
import { isMixed } from './legBooking';
import { awaitingSelfTickets } from './selfTickets';

/*
 * How a travel request reads on the employee's Travel Requests page: which tab it belongs in
 * (upcoming / past / cancelled), where it stands in plain words (who it's waiting on, SLA passed,
 * trip date passed), its tickets, and whether its booked trips can still be claimed.
 */

export const MODE_NAME = { FLIGHT: 'Flight', TRAIN: 'Train', BUS: 'Bus' };
/**
 * A travel request's number: its saved SIL-TR-102-007 (given since 15/12/2026, backend
 * app/core/references.py), else TR-0011 from the id for one raised before.
 */
export const travelRef = (id, reference) => reference || `TR-${String(id).padStart(4, '0')}`;

// A flight leg takes up to this many picked flights, best first (travel_request_service.MAX_FLIGHT_CHOICES).
export const MAX_FLIGHTS = 3;
export const RANK = ['1st', '2nd', '3rd'];
/** A flight leg's picked flights, best first (an older request has just the one `option`). */
export const pickedOptions = (pick) => (pick?.options?.length ? pick.options : pick?.option ? [pick.option] : []);

/** When a traveler wants to leave on a leg (same codes as travel_request_service.TIME_WINDOWS). */
export const TIME_WINDOWS = [
  { code: 'NIGHT', label: '12 AM–6 AM', name: 'Night' },
  { code: 'MORNING', label: '6 AM–12 PM', name: 'Morning' },
  { code: 'AFTERNOON', label: '12 PM–6 PM', name: 'Afternoon' },
  { code: 'EVENING', label: '6 PM–12 AM', name: 'Evening' },
];
/** Kinds of bus a traveler can ask for on a bus leg (same codes as travel_request_service.BUS_TYPES). */
export const BUS_TYPES = [
  { code: 'AC_SLEEPER', label: 'AC Sleeper', hint: 'Berths' },
  { code: 'AC_SEATER', label: 'AC Seater', hint: 'Seats' },
  { code: 'NON_AC_SLEEPER', label: 'Non-AC Sleeper', hint: 'Berths' },
  { code: 'NON_AC_SEATER', label: 'Non-AC Seater', hint: 'Seats' },
  { code: 'VOLVO', label: 'Volvo / Multi-axle', hint: 'Premium coach' },
];
/** ['AC_SLEEPER', 'VOLVO'] → 'AC Sleeper or Volvo / Multi-axle' ('' when none). */
export const busTypesText = (codes) =>
  BUS_TYPES.filter((t) => (codes || []).includes(t.code))
    .map((t) => t.label)
    .join(' or ');

/** ['MORNING', 'EVENING'] → '6 AM–12 PM or 6 PM–12 AM' ('' when none). */
export const leaveWindowsText = (codes) =>
  TIME_WINDOWS.filter((w) => (codes || []).includes(w.code))
    .map((w) => w.label)
    .join(' or ');

// A train or bus leg's Leave after / Reach by: 'YYYY-MM-DDTHH:MM' in IST (since 08/12/2026; the
// server checks them in travel_request_service._journey_times).
const JOURNEY_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;
export const isJourneyTime = (value) => JOURNEY_TIME.test(value || '');

/** '2026-12-23T19:00' → 'Wed, 23/12/2026, 7:00 pm' ('' unless it's a full date and time). */
export const journeyTimeText = (value) => (isJourneyTime(value) ? `${formatWeekdayDate(value)}, ${formatTime(value)}` : '');

/**
 * When a train or bus leg should run, as lines to show: ['Leave after Wed, 23/12/2026, 7:00 pm',
 * 'Reach by Thu, 24/12/2026, 7:30 am']; for a pick made before 08/12/2026, its time windows
 * ['Wanted to leave 6 PM–12 AM']; [] when there's neither.
 */
export function journeyLines(pick) {
  const leave = journeyTimeText(pick?.leave_after);
  const reach = journeyTimeText(pick?.reach_by);
  if (leave || reach) return [leave && `Leave after ${leave}`, reach && `Reach by ${reach}`].filter(Boolean);
  const when = leaveWindowsText(pick?.time_windows);
  return when ? [`Wanted to leave ${when}`] : [];
}

/** A leg's choice of travel in one line: "IndiGo 6E 6207, 09:30 (and 2 more)", "Leave after Wed,
 * 23/12/2026, 7:00 pm · Reach by …", "Own choice: …". */
export function pickSummary(pick) {
  if (!pick) return 'No choice made';
  const options = pickedOptions(pick);
  if (pick.choice === 'option' && options.length) {
    const first = options[0];
    const name = [first.name || first.operator, first.number].filter(Boolean).join(' ');
    const more = options.length > 1 ? ` (and ${options.length - 1} more)` : '';
    return `${name}${first.depart_time ? `, ${first.depart_time}` : ''}${more}`;
  }
  if (pick.choice === 'own') return `Own choice: ${pick.note || ''}`;
  const times = journeyLines(pick).join(' · ');
  if (pick.choice === 'bus') return [times, busTypesText(pick.bus_types)].filter(Boolean).join(' · ');
  return times || 'No choice made';
}

const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

const addDays = (date, days) => {
  const next = new Date(date);
  next.setDate(next.getDate() + days);
  return next;
};

/**
 * The claim window settings from the profile (Approval Matrix): late after, archived after. The
 * CEO has no limits, so a late claim is never an exception for them: on time until archived.
 */
export function claimWindowDays(profile) {
  const archiveDays = profile?.workflow_claim_archive_after_days || 30;
  return {
    lateDays: profile?.role === 'CEO' ? archiveDays : profile?.workflow_claim_late_after_days || 15,
    archiveDays,
  };
}

/**
 * Where a trip that ended on `end` (its to date) stands for claiming, in calendar days — same rule
 * as the server's claim_submission_rules.claim_lateness: an ordinary claim for `lateDays` days, then
 * a late claim (needs a late-claim exception) until `archiveDays`, then archived (can't be claimed).
 */
export function claimWindow(end, { lateDays = 15, archiveDays = 30 } = {}, now = today()) {
  const onTimeUntil = addDays(end, lateDays);
  const lastDay = addDays(end, archiveDays);
  if (now > lastDay) {
    return { state: 'archived', lastDay, text: `Archived ${shortDate(addDays(lastDay, 1))}: too late to claim` };
  }
  if (now > onTimeUntil) {
    return { state: 'late', lastDay, text: `Late claim: needs an exception · archived after ${shortDate(lastDay)}` };
  }
  const left = daysBetween(now, onTimeUntil);
  return {
    state: 'on_time',
    lastDay,
    deadline: onTimeUntil,
    left,
    text: `Claim by ${weekdayDate(onTimeUntil)} · ${left === 0 ? 'today' : left === 1 ? 'tomorrow' : `${left} days left`}`,
  };
}

/** First and last travel dates (multi-city requests keep them on the legs / segments). */
export function requestDates(request) {
  const dates = [request.travel_date, ...(request.legs || []).map((l) => l.travel_date), ...(request.segments || []).map((s) => s.travel_date)]
    .map(dayOf)
    .filter(Boolean)
    .sort((a, b) => a - b);
  const start = dates[0] || null;
  const end = dayOf(request.return_date) || dates[dates.length - 1] || start;
  return { start, end };
}

export function requestRoute(request) {
  const legs = request.legs || [];
  if (request.trip_type === 'MULTI_CITY' && legs.length) return [legs[0].from_city, ...legs.map((l) => l.to_city)].map(cap);
  return [request.from_city, request.to_city].filter(Boolean).map(cap);
}

export function requestModes(request) {
  const segs = request.segments || [];
  return [...new Set(segs.length ? segs.map((s) => s.mode || request.travel_mode) : [request.travel_mode])].filter(Boolean);
}

/**
 * Everything the row and its opened view need. `chain` is the request's approval chain (may be
 * null while loading); `trips` = the employee's booked trips; `unclaimedIds` = ids of those not
 * on a claim yet; `windowDays` = the claim window settings (claimWindowDays).
 */
export function describeRequest(request, chain, { trips = [], unclaimedIds = new Set(), windowDays } = {}) {
  const now = today();
  const { start, end } = requestDates(request);
  const status = request.status;
  const segs = request.segments || [];
  const ticketed = segs.filter((s) => s.ticket);
  const exc = request.exception;
  const excStages = (chain?.exception_stages || []).filter((s) => !exc || s.exception_request_id === exc.id);
  const stages = chain?.stages || [];
  const past = Boolean(end && end < now);
  // A booked trip the Travel Desk cancelled: listed under Past, greyed and struck through, and it
  // doesn't open. (A request cancelled before it was booked stays under Cancelled & rejected.)
  const cancelledBooking = isCancelledBooking(request);
  const selfBooked = request.booked_by === 'SELF';
  // Some legs booked by the employee, the rest by the company (chosen per leg).
  const mixed = isMixed(request);
  // Approved, and it's the employee's turn: they book their legs themselves and upload the tickets.
  const needsTickets = awaitingSelfTickets(request);
  // A trip more than the archive window past its to date is archived: it can no longer be claimed.
  const claimState = past && !cancelledBooking ? claimWindow(end, windowDays, now) : null;
  const bucket = cancelledBooking
    ? 'past'
    : status === 'CANCELLED' || status === 'REJECTED'
      ? 'cancelled'
      : claimState?.state === 'archived'
        ? 'archived'
        : past
          ? 'past'
          : 'upcoming';

  let pill = cap(String(status || '').replace(/_/g, ' ').toLowerCase());
  let tone = 'slate';
  let note = '';
  if (status === 'PENDING_EXCEPTION') {
    pill = 'Exception review';
    tone = 'amber';
    const cur = excStages.find((s) => s.status === 'PENDING');
    const after = excStages.filter((s) => s.status === 'AWAITING').length;
    note = cur
      ? `Waiting on ${(cur.pending_approver_names || []).join(', ') || 'a decision'} (${formatRole(cur.required_role)})${after ? `, then ${after} more` : ''}`
      : chain
        ? 'Waiting on a decision'
        : '';
  } else if (status === 'PENDING') {
    pill = 'Awaiting approval';
    tone = 'amber';
    const cur = stages.find((s) => s.status === 'PENDING');
    if (cur) {
      note = `Waiting on ${(cur.pending_approver_names || []).join(', ') || 'approval'}`;
      const sla = dayOf(cur.sla_deadline_at);
      if (sla && sla < now) note += ` · SLA passed ${shortDate(sla)}`;
    }
  } else if (status === 'APPROVED') {
    pill = 'Approved';
    tone = 'sky';
    note = needsTickets ? (mixed ? 'Upload your tickets · the company books the rest' : 'Upload your tickets') : 'Sent to the travel agent to book';
  } else if (status === 'PARTIALLY_BOOKED') {
    pill = 'Partly booked';
    tone = 'sky';
    note = `${ticketed.length} of ${segs.length} ticket${segs.length === 1 ? '' : 's'}`;
    if (needsTickets) note = `Upload your tickets · ${note} in`;
  } else if (status === 'BOOKED') {
    pill = 'Booked';
    tone = 'ok';
    note = ticketed.length === 1 && ticketed[0].ticket?.pnr_or_booking_ref ? `PNR ${ticketed[0].ticket.pnr_or_booking_ref}` : `${ticketed.length} of ${segs.length} tickets`;
    if (selfBooked) note = `Booked by you · ${note}`;
    else if (mixed) note = `Booked by you and the company · ${note}`;
  } else if (status === 'REJECTED') {
    pill = 'Rejected';
    tone = 'rose';
    const rej = excStages.find((s) => s.status === 'REJECTED') || stages.find((s) => s.status === 'REJECTED');
    note = rej ? `At the ${rej.required_role ? formatRole(rej.required_role) : rej.label} step` : request.rejection_reason || '';
  } else if (status === 'CANCELLED') {
    pill = 'Cancelled';
    if (cancelledBooking) note = 'Cancelled by the travel desk';
  }
  // (Not an approved self-booked trip: its tickets can still be uploaded after the date.)
  const stale = past && !needsTickets && ['PENDING', 'PENDING_EXCEPTION', 'APPROVED', 'PARTIALLY_BOOKED'].includes(status);

  // Booked trips from this request that aren't on a claim yet, with where the claim window stands.
  let claim = null;
  const mine = trips.filter((t) => t.travel_request_id === request.id && !['CANCELLED', 'REFUNDED'].includes(t.status));
  const open = mine.filter((t) => unclaimedIds.has(t.id));
  if (claimState && open.length) {
    claim = {
      ids: open.map((t) => t.id),
      closed: claimState.state === 'archived',
      late: claimState.state === 'late',
      text: claimState.text,
    };
  }

  return {
    bucket,
    start,
    end,
    route: requestRoute(request),
    modes: requestModes(request),
    pill,
    tone,
    note,
    stale,
    claim,
    ticketed,
    onNow: !cancelledBooking && Boolean(start && end && start <= now && end >= now),
    cancellable: status === 'PENDING' || status === 'PENDING_EXCEPTION',
    cancelledBooking,
    selfBooked,
    mixed,
    needsTickets,
    past,
  };
}

/** Whether the Travel Desk can still cancel this booked trip: booked (or partly) and not started. */
export function deskCanCancel(request) {
  // Approved = with the travel agent (or waiting on the desk). A self-booked trip waiting on the
  // employee's tickets isn't the desk's to cancel (the server refuses it too).
  const withAgent = request.status === 'APPROVED' && request.booked_by !== 'SELF';
  if (!withAgent && request.status !== 'BOOKED' && request.status !== 'PARTIALLY_BOOKED') return false;
  const { start } = requestDates(request);
  return !start || start >= today();
}

/**
 * A booked trip the Travel Desk cancelled (its tickets stay on record). A self-booked request the
 * employee withdrew before approval also has tickets, but it was never booked.
 */
export const isCancelledBooking = (request) =>
  request.status === 'CANCELLED' &&
  (Boolean(request.desk_cancelled_at) || (request.booked_by !== 'SELF' && (request.segments || []).some((s) => s.ticket)));

/** The opened request's status banner: tone, title and one line of text. */
export function requestBanner(request, view) {
  if (view.needsTickets) {
    return {
      tone: 'sky',
      title: 'Approved. Upload your tickets',
      text: view.past
        ? 'The trip date has passed. Upload your tickets so the trip is booked and you can claim it.'
        : view.mixed
          ? 'Attach the tickets for the legs you’re booking yourself. We read the details for you to check; the company books the rest.'
          : 'Attach the ticket for each part of the journey. We read the details for you to check, and submitting books the trip.',
    };
  }
  if (view.stale && (request.status === 'PENDING' || request.status === 'PENDING_EXCEPTION')) {
    return {
      tone: 'amber',
      title: `The trip date has passed and it's still ${view.pill.toLowerCase()}`,
      text: `${view.note ? `${view.note}. ` : ''}If you didn't travel, cancel it so it stops waiting in someone's queue.`,
    };
  }
  if (view.stale) return { tone: 'amber', title: 'The trip date has passed', text: `${view.pill}: ${view.note.toLowerCase()}. Check with the travel desk.` };
  if (request.status === 'BOOKED') {
    if (view.claim) {
      const title = view.claim.closed ? 'Booked. Archived: too late to claim' : view.claim.late ? 'Booked. Claim it now (late)' : 'Booked. Now claim it';
      return { tone: view.claim.closed ? 'slate' : view.claim.late ? 'amber' : 'ok', title, text: view.claim.text };
    }
    const by = view.selfBooked ? 'you' : view.mixed ? 'you and the travel desk' : 'the travel desk';
    return { tone: 'ok', title: 'Booked', text: `${view.ticketed.length} ticket${view.ticketed.length === 1 ? '' : 's'} uploaded by ${by}.` };
  }
  if (request.status === 'REJECTED') return { tone: 'rose', title: 'Rejected', text: view.note || request.rejection_reason || '' };
  if (request.status === 'CANCELLED') {
    return view.cancelledBooking
      ? { tone: 'slate', title: 'Cancelled', text: 'The travel desk cancelled this booked trip. It can’t be claimed.' }
      : { tone: 'slate', title: 'Cancelled', text: 'This request was cancelled before it was decided.' };
  }
  if (request.status === 'APPROVED' || request.status === 'PARTIALLY_BOOKED') return { tone: 'sky', title: view.pill, text: view.note };
  return { tone: 'amber', title: view.pill, text: view.note || 'Waiting on a decision' };
}
