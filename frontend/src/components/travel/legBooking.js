/*
 * Who books each leg of a trip (since 14/12/2026): the company (the travel agent, or the Travel
 * Desk for a bus) or the employee, who books it themselves and uploads its ticket once the trip
 * is approved. The traveller chooses per leg; the trip's `booked_by` sums its legs up: COMPANY,
 * SELF or MIXED. Each of the request's `segments` carries its own `booked_by` (COMPANY / SELF).
 */

export const COMPANY = 'COMPANY';
export const SELF = 'SELF';
export const MIXED = 'MIXED';

/** The choices on the request form; "Choose per leg" only when the trip has more than one leg. */
export function bookedByOptions(legCount) {
  return [
    { value: COMPANY, label: 'Corporate booking' },
    { value: SELF, label: 'Self booked' },
    ...(legCount > 1 ? [{ value: MIXED, label: 'Choose per leg' }] : []),
  ];
}

/** Who books leg `index` (0-based, in the form's order) for the trip-level choice `bookedBy`. */
export function whoBooksLeg(bookedBy, legBooking, index) {
  if (bookedBy !== MIXED) return bookedBy === SELF ? SELF : COMPANY;
  return legBooking?.[index] === SELF ? SELF : COMPANY;
}

/** The trip's booked_by from its legs' choices. */
export function summary(values) {
  const chosen = new Set(values.map((v) => (v === SELF ? SELF : COMPANY)));
  if (!chosen.size || (chosen.size === 1 && chosen.has(COMPANY))) return COMPANY;
  if (chosen.size === 1) return SELF;
  return MIXED;
}

/**
 * What the request is sent with: `booked_by`, plus each leg's own choice (`leg_booking`, legs
 * numbered 1..N) when it's chosen per leg. `indexes`: the form's legs that are sent, in order.
 */
export function legBookingPayload(bookedBy, legBooking, indexes) {
  if (bookedBy !== MIXED) return { booked_by: bookedBy === SELF ? SELF : COMPANY, leg_booking: [] };
  const choices = indexes.map((i) => whoBooksLeg(MIXED, legBooking, i));
  return {
    booked_by: summary(choices),
    leg_booking: choices.map((who, n) => ({ seq: n + 1, booked_by: who })),
  };
}

/** One leg's booker: its own, else (an older reply) the trip's. */
export function segmentBooker(segment, request) {
  if (segment?.booked_by === SELF || segment?.booked_by === COMPANY) return segment.booked_by;
  return request?.booked_by === SELF ? SELF : COMPANY;
}

/** The legs the employee books themselves. */
export function selfSegments(request) {
  return (request?.segments || []).filter((s) => segmentBooker(s, request) === SELF);
}

/** The legs the company books (agents / Travel Desk). */
export function companySegments(request) {
  return (request?.segments || []).filter((s) => segmentBooker(s, request) === COMPANY);
}

/** Whether some legs are booked by each. */
export function isMixed(request) {
  return selfSegments(request).length > 0 && companySegments(request).length > 0;
}

/** "Booked by you" / "Booked by the company" for one leg, as the traveller reads it. */
export function bookerLabel(segment, request, { viewer = 'traveller' } = {}) {
  if (segmentBooker(segment, request) === SELF) return viewer === 'traveller' ? 'Booked by you' : 'Booked by the employee';
  return 'Booked by the company';
}
