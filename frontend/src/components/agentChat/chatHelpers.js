/**
 * Pure helpers for the booking conversation (Conversation.jsx): how an agent's list of ticket
 * options is ordered, filtered and shortened, and which offers are current.
 */

/** Departure periods the options list can be filtered by (on the 24-hour clock the agents use). */
export const PERIODS = [
  { key: 'morning', label: 'Morning', test: (h) => h < 12 },
  { key: 'afternoon', label: 'Afternoon', test: (h) => h >= 12 && h < 17 },
  { key: 'evening', label: 'Evening', test: (h) => h >= 17 },
];

/** 'morning' | 'afternoon' | 'evening' for a departure time like "07:25" — null when it isn't one. */
export function periodOf(time) {
  const match = /^(\d{1,2})[:.](\d{2})/.exec(String(time || '').trim());
  if (!match) return null;
  const hour = Number(match[1]);
  if (hour > 23 || Number(match[2]) > 59) return null;
  return PERIODS.find((p) => p.test(hour)).key;
}

/** How many options leave in each period: {morning: 4, afternoon: 5, evening: 3}. */
export function periodCounts(options) {
  const counts = Object.fromEntries(PERIODS.map((p) => [p.key, 0]));
  (options || []).forEach((o) => {
    const key = periodOf(o?.depart_time);
    if (key) counts[key] += 1;
  });
  return counts;
}

/** An option's fare as a number; one without a fare sorts last. */
export function fareValue(option) {
  const raw = option?.fare_inr;
  if (raw === null || raw === undefined || raw === '') return Infinity;
  const n = Number(raw);
  return Number.isNaN(n) ? Infinity : n;
}

/**
 * The options as rows {o, index}: `index` is the agent's own numbering (option index + 1 is what
 * everyone calls it), kept whatever the order. Cheapest first when `cheapest` (ties keep the
 * agent's order), else as the agent sent them.
 */
export function orderedOptions(options, cheapest = true) {
  const rows = (options || []).map((o, index) => ({ o, index }));
  if (!cheapest) return rows;
  return [...rows].sort((a, b) => fareValue(a.o) - fareValue(b.o) || a.index - b.index);
}

/**
 * What a shortened list shows: its first `limit` rows, plus any later row whose index is in `keep`
 * (the chosen one, the traveller's preference, the one selected), in list order — so none of
 * those is ever hidden behind "Show more".
 */
export function collapsedRows(rows, limit, keep = []) {
  const wanted = new Set(keep.filter((i) => i !== null && i !== undefined));
  return rows.filter((row, position) => position < limit || wanted.has(row.index));
}

/** The ids of the newest options message for each leg: an older list for the same leg starts folded. */
export function latestOfferIds(messages) {
  const latest = new Map();
  (messages || []).forEach((m) => {
    if (m.kind === 'OPTIONS') latest.set(m.leg_sequence ?? null, m.id);
  });
  return new Set(latest.values());
}

/**
 * Whether the admins still have to choose from this agent: a leg not booked yet whose newest list
 * of options has nothing chosen. `bookedLegs`: a Set of leg numbers.
 */
export function awaitingChoice(messages, bookedLegs) {
  const latest = latestOfferIds(messages);
  return (messages || []).some(
    (m) => m.kind === 'OPTIONS' && latest.has(m.id) && (m.chosen_index === null || m.chosen_index === undefined) && !bookedLegs?.has(m.leg_sequence),
  );
}
