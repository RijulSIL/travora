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

/** '06:10' / '6:10 pm' / '18:35' → minutes after midnight, or null (as the server reads times). */
export function clockMinutes(clock) {
  const match = /^\s*(\d{1,2})[:.](\d{2})\s*([AaPp][Mm])?\s*$/.exec(String(clock || ''));
  if (!match) return null;
  let hours = Number(match[1]);
  const minutes = Number(match[2]);
  const half = (match[3] || '').toUpperCase();
  if (half === 'PM' && hours < 12) hours += 12;
  if (half === 'AM' && hours === 12) hours = 0;
  if (hours > 23 || minutes > 59) return null;
  return hours * 60 + minutes;
}

const DAY_MS = 24 * 60 * 60 * 1000;
const dayNumber = (iso) => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ''));
  return match ? Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])) / DAY_MS : null;
};

/**
 * "HH:MM" from an option's departure to its arrival, as the server works it out: with both dates
 * the days between count; without them an arrival earlier than the departure is the next day.
 * '' when the times aren't both there, or it comes out at zero, negative or 4 days or more.
 */
export function durationBetween(option) {
  const dep = clockMinutes(option?.depart_time);
  const arr = clockMinutes(option?.arrive_time);
  if (dep === null || arr === null) return '';
  let minutes = arr - dep;
  const from = dayNumber(option?.depart_date);
  const to = dayNumber(option?.arrive_date);
  if (from !== null && to !== null) minutes += (to - from) * 24 * 60;
  else if (minutes < 0) minutes += 24 * 60;
  if (!(minutes > 0 && minutes < 4 * 24 * 60)) return '';
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`;
}

/**
 * What's wrong in one row of options the agent is about to send, by field: {duration: '…'}. The
 * same rules the server applies (agent_conversation_service.clean_options), so the box at fault
 * can be marked before anything is sent.
 */
export function optionRowProblems(row, { train = false } = {}) {
  const problems = {};
  const text = (field) => String(row?.[field] ?? '').trim();
  if (!text('name') && !text('number')) problems.name = `Give the ${train ? 'train' : 'airline'} or its number`;
  ['depart_time', 'arrive_time'].forEach((field) => {
    if (text(field) && clockMinutes(text(field)) === null) problems[field] = 'Give the time as HH:MM, e.g. 06:10';
  });
  if (text('duration') && !/^\d{1,2}:\d{2}$/.test(text('duration'))) {
    problems.duration = 'Give the duration as HH:MM, e.g. 01:15 — or leave it empty and it’s worked out from the times';
  }
  if (text('fare_inr')) {
    const fare = Number(text('fare_inr').replace(/[,₹]/g, ''));
    if (Number.isNaN(fare)) problems.fare_inr = 'The fare must be an amount';
    else if (fare <= 0) problems.fare_inr = 'The fare must be more than zero';
  }
  return problems;
}

/** The box a server refusal like "Option 2: give the duration as HH:MM" is about: {option: 2, field} or null. */
export function problemFromServer(detail) {
  const match = /^Option (\d+): (.*)$/.exec(String(detail || ''));
  if (!match) return null;
  const said = match[2].toLowerCase();
  const field = said.includes('duration')
    ? 'duration'
    : said.includes('time')
      ? 'depart_time'
      : said.includes('date')
        ? 'depart_date'
        : said.includes('fare')
          ? 'fare_inr'
          : said.includes('name') || said.includes('number')
            ? 'name'
            : null;
  return field ? { option: Number(match[1]), field } : null;
}

/**
 * The ids of the newest choice for each leg — the one the agent books ("latest choice wins"); an
 * earlier choice for the same leg shows as replaced. A choice's leg is that of the list it chose from.
 */
export function latestChoiceIds(messages) {
  const byId = new Map((messages || []).map((m) => [m.id, m]));
  const latest = new Map();
  (messages || []).forEach((m) => {
    if (m.kind !== 'CHOICE') return;
    const leg = byId.get(m.reply_to_id)?.leg_sequence ?? m.leg_sequence ?? m.leg_label ?? null;
    latest.set(leg, m.id);
  });
  return new Set(latest.values());
}
