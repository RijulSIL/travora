/*
 * Who books a trip once it's approved, for the approval route's last step. An approved trip goes
 * straight out for booking (backend workflow_service._finalize_travel_request_approval): flight legs
 * to the flight agent, train legs to the train agent, bus legs to the Travel Desk (as do an agent's
 * legs while that agent has no email set); legs the employee books themselves they upload.
 */

const ORDER = ['FLIGHT', 'TRAIN', 'BUS'];
const WHO = {
  FLIGHT: ['flights', 'the flight agent'],
  TRAIN: ['trains', 'the train agent'],
  BUS: ['buses', 'the Travel Desk'],
};

/** The modes of the company's legs, in a fixed order, without repeats. */
export function bookingModes(modes) {
  const given = new Set((modes || []).map((m) => String(m || '').toUpperCase()));
  return ORDER.filter((m) => given.has(m));
}

/** The step's title: "Flight agent booking", "Train agent booking", "Travel desk booking", or "Booking". */
export function bookingTitle(modes) {
  const present = bookingModes(modes);
  if (present.length !== 1) return 'Booking';
  return { FLIGHT: 'Flight agent booking', TRAIN: 'Train agent booking', BUS: 'Travel desk booking' }[present[0]];
}

/** "the flight agent" / "flights to the flight agent and trains to the train agent". */
export function bookingWho(modes) {
  const present = bookingModes(modes);
  if (!present.length) return 'the travel agents';
  if (present.length === 1) return WHO[present[0]][1];
  const parts = present.map((m) => `${WHO[m][0]} to ${WHO[m][1]}`);
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
}

/** "it goes to the flight agent to book" / "flights go to the flight agent and trains to …". */
export function bookingSentence(modes) {
  const present = bookingModes(modes);
  if (present.length < 2) return `it goes to ${bookingWho(present)} to book`;
  const parts = present.map((m, i) => `${WHO[m][0]}${i ? '' : ' go'} to ${WHO[m][1]}`);
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
}

/**
 * A trip's legs split by who books them: the modes of the company's legs, how many legs the
 * company books (`company`) and how many the employee does (`own`). `legs`: [{ travel_mode | mode,
 * booked_by }]; a leg without its own booker takes the trip's (`tripBookedBy`, SELF: all of them).
 */
export function splitBookers(legs, tripBookedBy, fallbackMode) {
  const list = legs?.length ? legs : [{ travel_mode: fallbackMode, booked_by: tripBookedBy }];
  const company = [];
  let own = 0;
  for (const leg of list) {
    const who = leg.booked_by === 'SELF' || leg.booked_by === 'COMPANY' ? leg.booked_by : tripBookedBy === 'SELF' ? 'SELF' : 'COMPANY';
    if (who === 'SELF') own += 1;
    else company.push(leg.travel_mode || leg.mode || fallbackMode);
  }
  return { companyModes: bookingModes(company), company: company.length, own };
}
